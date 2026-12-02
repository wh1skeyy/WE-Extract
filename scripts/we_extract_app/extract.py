"""Extraction and recording job implementations."""

from __future__ import annotations

import hashlib
import json
import mmap
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import config as cfgmod
from . import pkgformat
from . import scan as scanmod
from .jobs import JobCancelled
from .shared import log, safe_name, unique_path


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _open_read_mmap(path: Path):
    """Memory-map a file for read-only parsing to avoid whole-file copies (D4)."""
    fh = path.open("rb")
    try:
        size = fh.seek(0, os.SEEK_END)
        if size <= 0:
            fh.close()
            return fh, b""
        fh.seek(0)
        mm = mmap.mmap(fh.fileno(), length=0, access=mmap.ACCESS_READ)
        return fh, mm
    except Exception:
        fh.close()
        raise


def iter_videos_from_packed_file(path: Path, progress=None):
    """Yield ``(name, blob)`` for videos inside a packed file, one entry at a time (D4).

    Parses only the entry table up front, then slices each needed entry and yields
    it for immediate writing by the caller, so a multi-GB package is never fully
    materialised in memory.
    """
    fh = None
    data: Any = b""
    try:
        fh, data = _open_read_mmap(path)
    except Exception:
        try:
            if fh is not None:
                fh.close()
        except Exception:
            pass
        fh = None
        data = path.read_bytes()
    ext = path.suffix.lower()
    found_any = False
    try:
        try:
            entries = pkgformat.parse_pkg_entries(data)
        except Exception as exc:
            if progress:
                try:
                    progress(0, "", f"  {path.name}: package parse failed ({exc}); scanning raw data")
                except Exception:
                    pass
            entries = []
        video_exts = (".mp4", ".m4v", ".mov", ".webm", ".mkv", ".avi")
        for name, start, size, _data_start in entries:
            if start < 0 or size < 0 or start + size > len(data):
                continue
            low = name.lower()
            if low.endswith(video_exts):
                blob = bytes(data[start:start + size])
                if len(blob) >= 8 and blob[4:8] == b"ftyp":
                    found_any = True
                    yield Path(name).name, blob
            elif low.endswith(".tex"):
                blob = bytes(data[start:start + size])
                for i, vid in enumerate(pkgformat.parse_tex_videos(blob, name)):
                    found_any = True
                    yield f"{Path(name).stem}_{i}.mp4", vid
        if not found_any and ext == ".tex":
            try:
                for i, blob in enumerate(pkgformat.parse_tex_videos(data, path.name)):
                    found_any = True
                    yield f"{path.stem}_{i}.mp4", blob
            except Exception:
                pass
        if not found_any:
            for i, blob in enumerate(pkgformat.find_embedded_mp4(data)):
                yield f"{path.stem}_{i}.mp4", blob
    finally:
        try:
            if isinstance(data, mmap.mmap):
                data.close()
        except Exception:
            pass
        try:
            if fh is not None:
                fh.close()
        except Exception:
            pass


def _ffmpeg_cmd(source: Path, target: Path, convert: str, ffmpeg_path: str) -> List[str]:
    cmd = [ffmpeg_path, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(source)]
    if convert == "remux":
        cmd += ["-map", "0:v:0?", "-map", "0:a?", "-c", "copy", "-movflags", "+faststart", str(target)]
    else:
        cmd += [
            "-map", "0:v:0?", "-map", "0:a?",
            "-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
            str(target),
        ]
    return cmd


def _ffmpeg_cmd_remux_audio_retry(source: Path, target: Path, ffmpeg_path: str) -> List[str]:
    return [
        ffmpeg_path, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(source),
        "-map", "0:v:0?", "-map", "0:a?", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart", str(target),
    ]


def _ffmpeg_run(cmd: List[str], *, cancel_event: Optional[threading.Event] = None,
                progress=None, base: float = 0.0, span: float = 0.0, label: str = "") -> Tuple[int, str]:
    """Run ffmpeg with cancel support and coarse progress parsing (D6)."""
    kwargs: Dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.PIPE,
        "stdin": subprocess.DEVNULL,
        "text": True,
        "errors": "replace",
        "bufsize": 1,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(cmd, **kwargs)
    stderr_lines: List[str] = []

    def _drain():
        try:
            assert proc.stderr is not None
            for line in proc.stderr:
                stderr_lines.append(line)
                if len(stderr_lines) > 400:
                    del stderr_lines[:len(stderr_lines) - 400]
        except Exception:
            pass

    drainer = threading.Thread(target=_drain, daemon=True)
    drainer.start()
    last_emit = 0.0
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
                raise JobCancelled("cancelled")
            rc = proc.poll()
            if rc is not None:
                break
            now = time.monotonic()
            if progress and span > 0 and (now - last_emit) >= 0.5:
                tsec = None
                for line in reversed(stderr_lines[-20:]):
                    m = re.search(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", line)
                    if m:
                        h, mm, ss = m.group(1), m.group(2), m.group(3)
                        try:
                            tsec = int(h) * 3600 + int(mm) * 60 + float(ss)
                        except Exception:
                            tsec = None
                        break
                if tsec is not None:
                    frac = 1.0 - (1.0 / (1.0 + (tsec / 30.0)))
                    progress(base + span * min(0.95, frac), label or "Converting…")
                last_emit = now
            time.sleep(0.1)
    finally:
        try:
            drainer.join(timeout=2)
        except Exception:
            pass
    err = "".join(stderr_lines).strip()[-800:]
    return int(proc.returncode or 0), err


def _part_path(target: Path) -> Path:
    """Sibling temp path for ffmpeg that keeps the container extension.

    ffmpeg infers the output muxer from the file name, so ``Clip.mp4.part`` is
    rejected with "Unable to choose an output format"; ``Clip.part.mp4`` works.
    """
    if target.suffix:
        return target.with_name(target.stem + ".part" + target.suffix)
    return target.with_name(target.name + ".part")


def ffmpeg_convert(source: Path, target: Path, convert: str, ffmpeg_path: str,
                   *, cancel_event: Optional[threading.Event] = None, progress=None,
                   base: float = 0.0, span: float = 0.0, label: str = "") -> None:
    """Run ffmpeg into a sibling ``.part`` file and replace the target atomically (A4)."""
    part = _part_path(target)
    try:
        part.unlink(missing_ok=True)
    except OSError:
        pass
    try:
        cmd = _ffmpeg_cmd(source, part, convert, ffmpeg_path)
        rc, err = _ffmpeg_run(cmd, cancel_event=cancel_event, progress=progress, base=base, span=span, label=label)
        if rc != 0:
            if cancel_event is not None and cancel_event.is_set():
                raise JobCancelled("cancelled")
            err_short = err[:400]
            if convert == "remux":
                rc2, err2 = _ffmpeg_run(_ffmpeg_cmd_remux_audio_retry(source, part, ffmpeg_path),
                                        cancel_event=cancel_event, progress=progress, base=base, span=span, label=label)
                if rc2 == 0:
                    rc = 0
                else:
                    if cancel_event is not None and cancel_event.is_set():
                        raise JobCancelled("cancelled")
                    err_short = (err + "\n" + err2).strip()[:400]
            if rc != 0:
                raise RuntimeError(f"ffmpeg failed: {err_short or rc}")
        if not part.is_file() or part.stat().st_size <= 0:
            raise RuntimeError("ffmpeg produced no output")
        os.replace(part, target)
    except BaseException:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    from .shared import atomic_write_bytes as awb
    awb(target, data)


def _atomic_copy2(src: Path, target: Path) -> None:
    from .shared import atomic_copy2 as ac2
    ac2(src, target)


def job_extract(progress, cancel_event, ids: List[str], output_dir: str, mode: str,
                convert: str, overwrite: bool, rename: bool, dedupe: bool,
                wallpapers_snapshot: Dict[str, Any],
                ffmpeg_path: Optional[str] = None) -> Dict[str, Any]:
    """Extract/copy/convert videos. wallpapers_snapshot is a copy of WALLPAPERS values."""
    selected = [wallpapers_snapshot[i] for i in ids if i in wallpapers_snapshot]
    if not selected:
        raise ValueError("No wallpapers selected (run a scan first).")

    out_root = Path(output_dir).expanduser()
    out_root.mkdir(parents=True, exist_ok=True)
    # Explicit path wins (CLI); fall back to shared config (GUI jobs).
    ffmpeg_path = ffmpeg_path or cfgmod.CONFIG.get("ffmpegPath") or cfgmod.CONFIG.get("ffmpeg", {}).get("path")
    if mode == "convert" and not (ffmpeg_path and Path(str(ffmpeg_path)).is_file()):
        raise ValueError("ffmpeg is required for convert/remux mode but was not found.")

    # D5: only hash candidates whose size matches another candidate. Files are
    # hashed lazily: the first occurrence of a size is remembered (cheap: a path),
    # and the moment a second candidate with the same size appears, both are
    # hashed once and every later candidate of that size is hashed directly.
    seen_hashes: set[str] = set()
    size_first_path: Dict[int, Path] = {}
    dupe_sizes: set[int] = set()
    copied = 0
    skipped = 0
    failed = 0
    outputs: List[str] = []
    total = max(1, len(selected))

    for idx, item in enumerate(selected):
        if cancel_event.is_set():
            raise JobCancelled("cancelled")
        folder = Path(item["path"])
        label_base = safe_name(item["title"] if rename else folder.name)
        progress(idx / total, f"Extracting {idx + 1}/{total}: {item['title']}", f"→ {item['title']}")
        items_to_write: List[Tuple[Path, Optional[bytes], Path, str]] = []  # (src, blob_or_none, target, reason)

        def emit(src: Path, blob: Optional[bytes], target: Path) -> None:
            """Dedupe + write one candidate (shared by copy/convert and packed modes)."""
            nonlocal copied, skipped, failed
            if cancel_event.is_set():
                raise JobCancelled("cancelled")
            try:
                digest: Optional[str] = None
                if dedupe:
                    if blob is not None:
                        # Already in memory: hashing costs CPU only, no extra I/O.
                        digest = sha256_bytes(blob)
                    else:
                        try:
                            size_val: Optional[int] = src.stat().st_size
                        except OSError:
                            size_val = None
                        if size_val is not None:
                            if size_val in dupe_sizes:
                                digest = sha256_file(src)
                            elif size_val in size_first_path:
                                # First size collision: hash the remembered file
                                # and this one, then treat the size as duplicated.
                                dupe_sizes.add(size_val)
                                prior = size_first_path.pop(size_val, None)
                                if prior is not None:
                                    try:
                                        seen_hashes.add(sha256_file(prior))
                                    except OSError:
                                        pass
                                digest = sha256_file(src)
                            else:
                                size_first_path[size_val] = src
                if digest is not None:
                    if digest in seen_hashes:
                        skipped += 1
                        progress(idx / total, "", f"  skipped duplicate: {src.name if blob is None else target.name}")
                        return
                    seen_hashes.add(digest)
                target = unique_path(target) if not overwrite else target
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() and not overwrite:
                    skipped += 1
                    progress(idx / total, "", f"  exists, skipped: {target.name}")
                    return
                if blob is not None:
                    _atomic_write_bytes(target, blob)
                elif mode == "convert":
                    ffmpeg_convert(src, target, convert, ffmpeg_path,  # type: ignore[arg-type]
                                   cancel_event=cancel_event, progress=progress)
                else:
                    _atomic_copy2(src, target)
                copied += 1
                outputs.append(str(target))
                progress(idx / total, "", f"  saved: {target.name} ({scanmod.human_size(scanmod.file_size(target) if target.exists() else 0)})")
            except JobCancelled:
                raise
            except Exception as exc:
                failed += 1
                log("Extract failed for %s: %s", src, exc)
                progress(idx / total, "", f"  FAILED {src.name if hasattr(src, 'name') else src}: {exc}")

        try:
            if mode in ("copy", "convert"):
                # A5: only declared videoIndex for declared video wallpapers; else first video candidate.
                candidates: List[Path] = []
                if item.get("type") == "video":
                    vid_idx = item.get("videoIndex")
                    files_list = item.get("files", [])
                    if isinstance(vid_idx, int) and 0 <= vid_idx < len(files_list):
                        name = files_list[vid_idx].get("name")
                        if name:
                            p = folder / str(name).replace("\\", "/")
                            if p.is_file():
                                candidates = [p]
                    if not candidates:
                        for f in files_list:
                            if f.get("kind") == "video":
                                p = folder / str(f.get("name", "")).replace("\\", "/")
                                if p.is_file():
                                    candidates = [p]
                                    break
                if not candidates:
                    # Fallback: try project.json declared file if present and video (guarded).
                    try:
                        pj = json.loads((folder / "project.json").read_text(encoding="utf-8", errors="ignore"))
                        dec = str(pj.get("file", "")).replace("\\", "/")
                        if dec:
                            p = folder / dec
                            if p.is_file():
                                candidates = [p]
                    except Exception:
                        pass
                for src in candidates:
                    if not src.is_file():
                        continue
                    if mode == "convert":
                        if convert == "remux" and src.suffix.lower() != ".mp4":
                            target = out_root / f"{label_base}{src.suffix}"
                        else:
                            target = out_root / f"{label_base}.mp4"
                    else:
                        if rename:
                            target = out_root / f"{label_base}_{src.name}"
                        else:
                            target = out_root / src.name
                    items_to_write.append((src, None, target, "copy/convert"))
            else:  # packed
                packed_files = [
                    folder / str(f.get("name", "")).replace("\\", "/")
                    for f in item.get("files", [])
                    if f.get("kind") in ("pkg", "tex", "mpkg")
                ]
                if not packed_files:
                    progress(idx / total, "", f"  no packed files in {item['title']}")
                for packed in packed_files:
                    if cancel_event.is_set():
                        raise JobCancelled("cancelled")
                    try:
                        # D4: stream entries and write each blob immediately.
                        for name, blob in iter_videos_from_packed_file(packed, progress):
                            base_name = Path(name).name
                            if rename:
                                target = out_root / f"{label_base}_{base_name}"
                            else:
                                target = out_root / base_name
                            emit(packed, blob, target)
                    except JobCancelled:
                        raise
                    except Exception as exc:
                        progress(idx / total, "", f"  {packed.name}: {exc}")

            for src, blob, target, _reason in items_to_write:
                emit(src, blob, target)
        except JobCancelled:
            raise
        except Exception as exc:
            failed += 1
            log("Extract item failed for %s: %s", item.get("path"), exc)
            progress(idx / total, "", f"  FAILED item {item.get('title')}: {exc}")

    progress(1.0, "Extraction complete")
    return {"copied": copied, "skipped": skipped, "failed": failed, "outputDir": str(out_root), "files": outputs[:200]}


def job_record(progress, cancel_event, ids: List[str], output_dir: str, options: Dict[str, Any],
               wallpapers_snapshot: Dict[str, Any], we_capture_module) -> Dict[str, Any]:
    if we_capture_module is None:
        raise ValueError("Capture module (we_capture.py) is missing next to this script.")

    selected = [wallpapers_snapshot[i] for i in ids if i in wallpapers_snapshot]
    if not selected:
        raise ValueError("No wallpapers selected (run a scan first).")

    targets = [item for item in selected if item.get("recordCapable")]
    skipped = [item for item in selected if not item.get("recordCapable")]
    if not targets:
        raise ValueError("None of the selected wallpapers can be recorded. Recording works for web wallpapers with an HTML entry file.")

    chrome_path = str(options.get("chromePath") or cfgmod.CONFIG.get("record", {}).get("chromePath") or "") or None
    duration = float(options.get("durationSec") or cfgmod.CONFIG.get("record", {}).get("durationSec", 15))
    fps = int(options.get("fps") or cfgmod.CONFIG.get("record", {}).get("fps", 30))
    bitrate = float(options.get("bitrateMbps") or cfgmod.CONFIG.get("record", {}).get("bitrateMbps", 8))
    delay = float(options.get("startDelaySec", cfgmod.CONFIG.get("record", {}).get("startDelaySec", 2)))
    properties = options.get("properties") if isinstance(options.get("properties"), dict) else None
    overwrite = bool(options.get("overwrite", False))
    rename = bool(options.get("rename", True))
    offline_mode = bool(options.get("offlineMode", cfgmod.CONFIG.get("record", {}).get("offlineMode", False)))

    out_root = Path(output_dir).expanduser()
    out_root.mkdir(parents=True, exist_ok=True)

    written: List[str] = []
    duration_warnings: List[str] = []
    failed: List[Dict[str, str]] = []
    total = len(targets)

    for idx, item in enumerate(targets):
        if cancel_event.is_set():
            raise JobCancelled("cancelled")
        folder = Path(item["path"])
        base = idx / max(1, total)

        def sub(frac: float, message: str, line: str = "") -> None:
            progress(base + frac / max(1, total), message, line)

        label = safe_name(item["title"] if rename else folder.name)
        target = out_root / f"{label}.webm"
        if target.exists() and not overwrite:
            target = unique_path(target)

        sub(0.0, f"Recording {idx + 1}/{total}: {item['title']}", f"→ {item['title']}")
        try:
            result = we_capture_module.record_wallpaper(
                folder, target, sub,
                duration_sec=duration, fps=fps, bitrate_mbps=bitrate,
                start_delay_sec=delay, properties=properties,
                chrome_path=chrome_path, entry_file=item.get("entryFile") or None,
                offline_mode=offline_mode,
            )
            written.append(str(target))
            warn = "" if result.get("durationPatched", True) else " (duration patch warning)"
            sub(1.0, "", f"  saved {target.name} ({result.get('width')}x{result.get('height')}, "
                         f"{scanmod.human_size(result.get('bytes', 0))}){warn}")
            if not result.get("durationPatched", True):
                duration_warnings.append(target.name)
                log("Recording saved but WebM duration patch reported failure for %s", target)
        except Exception as exc:
            failed.append({"title": item["title"], "error": str(exc)})
            log("Recording failed for %s: %s", item.get("title"), exc)
            sub(1.0, "", f"  failed: {item['title']}: {exc}")

    for item in skipped:
        progress(1.0, "", f"  skipped (not a web wallpaper): {item['title']}")

    if not written:
        detail = failed[0]["error"] if failed else "no output produced"
        raise ValueError(f"Recording failed for every selected wallpaper: {detail}")

    progress(1.0, "Recording complete")
    return {
        "recorded": len(written),
        "failed": failed,
        "skipped": len(skipped),
        "outputs": written,
        "durationWarnings": duration_warnings,
        "format": "webm",
        "videoOnly": True,
    }

def job_install_ffmpeg(progress, cancel_event) -> Dict[str, Any]:
    """Best-effort ffmpeg install helper. CI/runtime must not require it."""
    progress(0.05, "Checking ffmpeg…")
    ffmpeg_path = cfgmod.CONFIG.get("ffmpegPath") or cfgmod.CONFIG.get("ffmpeg", {}).get("path")
    if ffmpeg_path and Path(str(ffmpeg_path)).is_file():
        progress(1.0, "ffmpeg already available")
        return {"ok": True, "path": str(ffmpeg_path), "message": "ffmpeg already available"}

    if sys.platform == "win32":
        winget = shutil.which("winget")
        if winget:
            progress(0.2, "Installing ffmpeg via winget…")
            rc, err = _ffmpeg_run([winget, "install", "--id", "Gyan.FFmpeg", "-e", "--accept-source-agreements", "--accept-package-agreements"],
                                  cancel_event=cancel_event, progress=progress, base=0.2, span=0.7, label="Installing ffmpeg…")
            if rc == 0:
                info = cfgmod.detect_ffmpeg(None)
                if info.get("available"):
                    cfgmod.update_ffmpeg_config(info.get("path"))
                    progress(1.0, "ffmpeg installed")
                    return {"ok": True, "path": info.get("path"), "message": "Installed via winget"}
            raise RuntimeError(f"winget install failed: {err[:300]}")

    raise RuntimeError("Automatic ffmpeg install is unavailable on this system. Install ffmpeg manually and set ffmpegPath.")
