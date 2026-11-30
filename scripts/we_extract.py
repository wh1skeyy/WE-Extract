#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Wallpaper Engine Video Extractor - local backend + HTTP API.

Scans installed Wallpaper Engine wallpapers (Steam Workshop and local projects),
previews them, and extracts their videos (plain copies, packed-file extraction,
or ffmpeg remux/transcode) through a small local web GUI.

Standard library only. No pip install required.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote, urlparse

try:  # Capture support is optional: the rest of the app works without Chrome.
    import we_capture
except Exception:  # pragma: no cover - missing module is reported at record time
    we_capture = None  # type: ignore[assignment]

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

APP_NAME = "Wallpaper Engine Video Extractor"
VERSION = "1.0.0"
PORT = 8751
APP_ID = "431960"

VIDEO_EXTS = {".mp4", ".webm", ".mkv", ".avi", ".mov", ".m4v", ".ogv", ".flv",
              ".mpg", ".mpeg", ".ts", ".m2ts", ".3gp", ".wmv", ".asf"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tga", ".dds"}
AUDIO_EXTS = {".mp3", ".wav", ".ogg", ".flac", ".aac", ".m4a", ".wma"}

DEFAULT_CONFIG_FILE = Path.home() / ".we_extract_config.json"
SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent
WEB_DIR = ROOT_DIR / "web"
BIN_DIR = ROOT_DIR / "binaries"

INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

# ---------------------------------------------------------------------------
# Globals (protected by STATE_LOCK where mutated from worker threads)
# ---------------------------------------------------------------------------

STATE_LOCK = threading.RLock()
WALLPAPERS: Dict[str, Dict[str, Any]] = {}   # id -> wallpaper dict
JOBS: Dict[str, Dict[str, Any]] = {}
CONFIG: Dict[str, Any] = {
    "steamPaths": [],
    "outputDir": str(Path.home() / "Desktop" / "Wallpaper Engine Videos"),
    "ffmpeg": {"available": False, "path": None, "version": None},
    "record": {
        "durationSec": 15,
        "fps": 30,
        "bitrateMbps": 8,
        "startDelaySec": 2,
        "chromePath": None,
        "chrome": {"available": False, "path": None},
    },
    "version": VERSION,
}

# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def safe_name(name: str, max_len: int = 100) -> str:
    name = INVALID_FILENAME_CHARS.sub("_", str(name)).strip(" .")
    name = re.sub(r"\s+", " ", name)
    return (name[:max_len] or "video").strip()


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} GB"


def path_id(path: Path) -> str:
    return hashlib.sha1(str(path.resolve()).encode("utf-8", "surrogatepass")).hexdigest()[:14]


def file_kind(name: str) -> str:
    ext = Path(name).suffix.lower()
    if ext in VIDEO_EXTS:
        return "video"
    if ext in IMAGE_EXTS:
        return "image"
    if ext in AUDIO_EXTS:
        return "audio"
    if ext == ".pkg":
        return "pkg"
    if ext == ".tex":
        return "tex"
    if ext == ".mpkg":
        return "mpkg"
    if ext == ".json":
        return "json"
    return "other"


def file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def is_within(child: Path, parent: Path) -> bool:
    """True when ``child`` resolves inside ``parent`` (Python 3.8 compatible)."""
    try:
        child_r = child.resolve()
        parent_r = parent.resolve()
    except OSError:
        return False
    try:
        child_r.relative_to(parent_r)
        return True
    except ValueError:
        return False


def decode_range(header: str, size: int) -> Optional[Tuple[int, int]]:
    """Decode a single ``Range: bytes=...`` header into inclusive offsets.

    Supports open-ended starts (``bytes=N-``) and suffix ranges
    (``bytes=-N``, the final N bytes). Returns ``None`` for missing, malformed
    or unsatisfiable ranges.
    """
    match = re.match(r"\s*bytes\s*=\s*(\d*)-(\d*)\s*", header or "", re.I)
    if not match or size <= 0:
        return None
    first, last = match.group(1), match.group(2)
    if not first and not last:
        return None
    if not first:
        count = int(last)
        if count <= 0:
            return None
        return (max(0, size - count), size - 1)
    start = int(first)
    end = int(last) if last else size - 1
    if start >= size or end < start:
        return None
    return (start, min(end, size - 1))


def iter_files(folder: Path, max_depth: int = 4) -> Iterable[Path]:
    """Yield files below folder without following directory junctions."""
    base_depth = len(folder.parts)

    def walk(d: Path, depth: int):
        if depth > max_depth:
            return
        try:
            entries = sorted(d.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return
        for entry in entries:
            try:
                if entry.is_dir():
                    if entry.is_symlink():
                        continue
                    yield from walk(entry, depth + 1)
                elif entry.is_file():
                    yield entry
            except OSError:
                continue

    yield from walk(folder, 0)


# ---------------------------------------------------------------------------
# Configuration / Steam detection
# ---------------------------------------------------------------------------


def read_vdf_paths(vdf: Path) -> List[str]:
    """Extract library folder paths from a Steam libraryfolders.vdf file."""
    found: List[str] = []
    try:
        text = vdf.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return found
    for match in re.finditer(r'"path"\s*"([^"]+)"', text):
        p = match.group(1).replace("\\\\", "\\").strip()
        if p and Path(p).is_dir() and p not in found:
            found.append(p)
    return found


def detect_steam_roots() -> List[str]:
    """Find Steam installs / libraries that may hold Wallpaper Engine data."""
    candidates: List[str] = []

    # 1. Windows registry (most reliable).
    if sys.platform == "win32":
        try:
            import winreg  # type: ignore
            for hive, flags in ((winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
                                (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
                                (winreg.HKEY_CURRENT_USER, 0)):
                for sub in (r"SOFTWARE\Valve\Steam", r"SOFTWARE\WOW6432Node\Valve\Steam"):
                    try:
                        key = winreg.OpenKey(hive, sub, 0, winreg.KEY_READ | flags)
                        for value in ("InstallPath", "SteamPath"):
                            try:
                                v, _ = winreg.QueryValueEx(key, value)
                                if v and Path(v).is_dir():
                                    candidates.append(str(Path(v)))
                            except OSError:
                                pass
                        winreg.CloseKey(key)
                    except OSError:
                        pass
        except Exception:
            pass

    # 2. Common install locations (all fixed drives on Windows).
    if sys.platform == "win32":
        for drive in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            root = Path(f"{drive}:\\")
            if not root.exists():
                continue
            for rel in ("Steam", "Program Files (x86)/Steam", "Program Files/Steam",
                        "SteamLibrary", "Games/Steam", "Steam Games"):
                p = root / rel
                if p.is_dir():
                    candidates.append(str(p))
    else:
        candidates.extend(str(p) for p in (
            Path.home() / ".steam/steam",
            Path.home() / ".local/share/Steam",
            Path.home() / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
            Path.home() / "Library/Application Support/Steam",
        ) if p.is_dir())

    # 3. Expand every candidate through libraryfolders.vdf (2 levels).
    expanded: List[str] = []
    for root in candidates:
        if root not in expanded:
            expanded.append(root)
        for rel in ("steamapps/libraryfolders.vdf", "config/libraryfolders.vdf"):
            vdf = Path(root) / rel
            for lib in read_vdf_paths(vdf):
                if lib not in expanded:
                    expanded.append(lib)

    # 4. Keep only roots that actually contain Wallpaper Engine data.
    result: List[str] = []
    for root in expanded:
        rp = Path(root)
        has_ws = (rp / "steamapps" / "workshop" / "content" / APP_ID).is_dir()
        has_we = (rp / "steamapps" / "common" / "wallpaper_engine").is_dir()
        if has_ws or has_we:
            result.append(str(rp))
    if not result:
        # Fall back to registry/common candidates so the user can still add paths.
        result = expanded[:4]
    return result


def detect_chrome(custom_path: Optional[str] = None) -> Dict[str, Any]:
    """Report whether Chrome is available for web-wallpaper recording."""
    if we_capture is None:
        return {"available": False, "path": None, "error": "Capture module not found"}
    try:
        found = we_capture.find_chrome(custom_path)
    except Exception as exc:
        return {"available": False, "path": None, "error": str(exc)}
    return {"available": bool(found), "path": found, "error": None}


def _normalize_record_settings(record: Dict[str, Any]) -> Dict[str, Any]:
    """Coerce persisted/POSTed record settings to safe, finite values."""
    out: Dict[str, Any] = dict(record)
    defaults = {"durationSec": 15.0, "fps": 30, "bitrateMbps": 8.0, "startDelaySec": 2.0}
    ranges = {"durationSec": (1, 3600), "fps": (1, 120),
              "bitrateMbps": (0.1, 200), "startDelaySec": (0, 60)}
    for key, default in defaults.items():
        try:
            value = float(out.get(key, default))
            if not math.isfinite(value):
                raise ValueError("not finite")
        except (TypeError, ValueError):
            value = float(default)
        low, high = ranges[key]
        out[key] = min(high, max(low, value))
    return out


def load_config() -> Dict[str, Any]:
    cfg = json.loads(json.dumps(CONFIG))  # deep copy
    try:
        if DEFAULT_CONFIG_FILE.is_file():
            saved = json.loads(DEFAULT_CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                if isinstance(saved.get("steamPaths"), list):
                    cfg["steamPaths"] = [str(p) for p in saved["steamPaths"]]
                if saved.get("outputDir"):
                    cfg["outputDir"] = str(saved["outputDir"])
                if saved.get("ffmpegPath"):
                    cfg.setdefault("ffmpegPath", str(saved["ffmpegPath"]))
                if isinstance(saved.get("record"), dict):
                    for key, value in saved["record"].items():
                        if key in cfg["record"]:
                            cfg["record"][key] = value
    except Exception:
        pass
    if not cfg["steamPaths"]:
        cfg["steamPaths"] = detect_steam_roots()
    cfg["record"] = _normalize_record_settings(cfg["record"])
    cfg["ffmpeg"] = detect_ffmpeg(cfg.get("ffmpegPath"))
    cfg["record"]["chrome"] = detect_chrome(cfg["record"].get("chromePath"))
    return cfg


def save_config(cfg: Dict[str, Any]) -> None:
    try:
        payload = {k: cfg[k] for k in ("steamPaths", "outputDir", "ffmpegPath", "record") if k in cfg}
        DEFAULT_CONFIG_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except Exception as exc:
        log(f"Could not save config: {exc}")


# ---------------------------------------------------------------------------
# ffmpeg detection / installation
# ---------------------------------------------------------------------------


def probe_ffmpeg(path: str) -> Optional[str]:
    if not path or not Path(path).is_file():
        return None
    try:
        out = subprocess.run([path, "-version"], capture_output=True, text=True,
                             timeout=10, errors="replace")
        if out.returncode == 0 and out.stdout:
            return out.stdout.splitlines()[0].strip()
    except Exception:
        pass
    return None


def detect_ffmpeg(custom_path: Optional[str] = None) -> Dict[str, Any]:
    paths: List[str] = []
    if custom_path:
        paths.append(custom_path)
    found = shutil.which("ffmpeg")
    if found:
        paths.append(found)
    paths.extend((str(BIN_DIR / "ffmpeg.exe"), str(BIN_DIR / "ffmpeg"),
                  str(SCRIPT_DIR / "ffmpeg.exe")))
    if sys.platform == "win32":
        for base in (Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
                     Path(os.environ.get("ProgramFiles", ""))):
            paths.append(str(base / "ffmpeg" / "bin" / "ffmpeg.exe"))
    seen = set()
    for p in paths:
        if p in seen:
            continue
        seen.add(p)
        version = probe_ffmpeg(p)
        if version:
            return {"available": True, "path": p, "version": version}
    return {"available": False, "path": None, "version": None}


# ---------------------------------------------------------------------------
# Job infrastructure
# ---------------------------------------------------------------------------


MAX_FINISHED_JOBS = 25


def prune_jobs() -> None:
    """Keep only the most recent finished jobs so memory cannot grow forever."""
    with STATE_LOCK:
        finished = [(jid, job) for jid, job in JOBS.items()
                    if job.get("state") in ("done", "error")]
        if len(finished) <= MAX_FINISHED_JOBS:
            return
        # Dicts preserve insertion order, so the first entries are the oldest.
        for jid, _job in finished[:len(finished) - MAX_FINISHED_JOBS]:
            JOBS.pop(jid, None)


def new_job(kind: str, worker, args: Tuple[Any, ...] = ()) -> str:
    job_id = hashlib.sha1(f"{time.time_ns()}{kind}".encode()).hexdigest()[:12]
    with STATE_LOCK:
        JOBS[job_id] = {"id": job_id, "kind": kind, "state": "running", "progress": 0.0,
                        "message": "Starting…", "log": [], "result": None, "error": None}
    prune_jobs()

    def run():
        job = JOBS[job_id]

        def progress(value: float, message: str = "", line: str = "") -> None:
            with STATE_LOCK:
                job["progress"] = max(0.0, min(1.0, value))
                if message:
                    job["message"] = message
                if line:
                    job["log"].append(line)
                    if len(job["log"]) > 800:
                        del job["log"][:len(job["log"]) - 800]

        try:
            result = worker(progress, *args)
            with STATE_LOCK:
                job["state"] = "done"
                job["progress"] = 1.0
                job["message"] = "Finished"
                job["result"] = result
        except Exception as exc:
            tb = traceback.format_exc()
            log(f"Job {job_id} failed: {exc}\n{tb}")
            with STATE_LOCK:
                job["state"] = "error"
                job["error"] = str(exc)
                job["message"] = f"Error: {exc}"
                job["log"].append(tb)

    threading.Thread(target=run, name=f"job-{kind}-{job_id}", daemon=True).start()
    return job_id


# ---------------------------------------------------------------------------
# Scanning
# ---------------------------------------------------------------------------


def wallpaper_roots_for(path_str: str, include_workshop: bool,
                        include_local: bool) -> List[Path]:
    """Resolve a configured root into wallpaper container folders."""
    root = Path(path_str)
    if not root.is_dir():
        return []
    out: List[Path] = []
    ws = root / "steamapps" / "workshop" / "content" / APP_ID
    local = root / "steamapps" / "common" / "wallpaper_engine" / "projects"

    if include_workshop and ws.is_dir():
        out.append(ws)
    if include_local:
        for rel in ("myprojects", "defaultprojects", "templates"):
            p = local / rel
            if p.is_dir():
                out.append(p)
    # Direct selection of a wallpaper folder or a container.
    project_json = root / "project.json"
    if project_json.is_file():
        out.append(root)
    if root.name == APP_ID and include_workshop:
        out.append(root)
    if root.name in ("myprojects", "defaultprojects") and include_local:
        out.append(root)
    return list(dict.fromkeys(out))


def read_project_json(folder: Path) -> Dict[str, Any]:
    pj = folder / "project.json"
    if not pj.is_file():
        return {}
    try:
        data = json.loads(pj.read_text(encoding="utf-8", errors="ignore"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


LEGACY_TYPE_EXTS: Dict[str, Tuple[str, ...]] = {
    "application": (".exe", ".msi", ".bat", ".cmd"),
    "scene": (".json", ".scene", ".pkg", ".tex", ".mpkg"),
    "web": (".html", ".htm"),
}


def infer_legacy_type(declared: str) -> str:
    """Guess a type for legacy projects whose project.json has no usable type."""
    ext = Path(declared.replace("\\", "/")).suffix.lower()
    for legacy_type, exts in LEGACY_TYPE_EXTS.items():
        if ext in exts:
            return legacy_type
    # Conservative default: legacy projects are overwhelmingly scenes.
    return "scene"


def scan_wallpaper_folder(folder: Path) -> Dict[str, Any]:
    data = read_project_json(folder)
    declared = str(data.get("file", "") or "")
    declared_norm = declared.replace("\\", "/").lower()
    raw_type = str(data.get("type", "") or "").strip().lower()
    # Projects with a recognized type keep their declared classification.
    inferred = raw_type not in ("video", "scene", "web", "application")
    wtype = infer_legacy_type(declared) if inferred else raw_type
    files: List[Dict[str, Any]] = []
    for f in iter_files(folder):
        files.append({"name": str(f.relative_to(folder)).replace("\\", "/"),
                      "size": file_size(f),
                      "kind": file_kind(f.name)})
    files.sort(key=lambda x: (-x["size"], x["name"].lower()))

    video_idx = None
    if not inferred:
        # Only declared video projects get a video slot; inferred legacy
        # projects are never treated as video and never video-extracted.
        for i, f in enumerate(files):
            if f["kind"] == "video" and f["name"].lower() == declared_norm:
                video_idx = i
                break
        if video_idx is None:
            for i, f in enumerate(files):
                if f["kind"] == "video":
                    video_idx = i
                    break
    preview_idx = None
    for i, f in enumerate(files):
        if f["kind"] == "image" and "preview" in f["name"].lower():
            preview_idx = i
            break
    if preview_idx is None:
        for i, f in enumerate(files):
            if f["kind"] == "image":
                preview_idx = i
                break

    notes: List[str] = []
    status = "ready"
    if inferred:
        src = declared or "its file list"
        notes.append(f"Legacy project (no type declared); classified as {wtype} from {src}")
    if wtype == "video" and video_idx is None:
        notes.append("Video file declared in project.json was not found")
        status = "missing video"
    packed = [f for f in files if f["kind"] in ("pkg", "tex", "mpkg")]
    if packed and wtype != "video":
        notes.append(f"{len(packed)} packed file(s) available for extraction")

    workshop_id = str(data.get("workshopid", "") or folder.name)
    entry_file = ""
    if declared:
        candidate = folder / declared.replace("\\", "/")
        if candidate.is_file():
            entry_file = str(declared).replace("\\", "/")
    if not entry_file:
        for guess in ("index.html", "index.htm"):
            if (folder / guess).is_file():
                entry_file = guess
                break
    record_capable = wtype == "web" and bool(entry_file)
    if wtype == "web" and not entry_file:
        notes.append("No HTML entry file found; cannot record this web wallpaper")
    return {
        "id": path_id(folder),
        "title": str(data.get("title", "") or folder.name),
        "type": wtype,
        "workshopId": workshop_id,
        "path": str(folder),
        "sizeBytes": sum(f["size"] for f in files),
        "files": files,
        "previewIndex": preview_idx,
        "videoIndex": video_idx,
        "entryFile": entry_file,
        "recordCapable": record_capable,
        "status": status,
        "notes": notes,
    }


def job_scan(progress, paths: List[str], include_workshop: bool,
             include_local: bool, include_packed: bool) -> Dict[str, Any]:
    containers: List[Path] = []
    for p in paths:
        containers.extend(wallpaper_roots_for(p, include_workshop, include_local))
    containers = list(dict.fromkeys(containers))
    if not containers:
        raise ValueError("No wallpaper folders found in the selected sources. "
                         "Add the path to your Steam library or Wallpaper Engine projects.")

    found: Dict[str, Dict[str, Any]] = {}
    # Enumerate each container once, inside a guard, so one unreadable folder
    # cannot abort the whole scan and directories are not walked twice.
    grouped: List[List[Path]] = []
    for container in containers:
        try:
            grouped.append(sorted((p for p in container.iterdir() if p.is_dir()),
                                  key=lambda p: p.name.lower()))
        except OSError as exc:
            log(f"Could not read container {container}: {exc}")
            grouped.append([])
    total = sum(len(children) for children in grouped)
    done = 0
    for ci, (container, children) in enumerate(zip(containers, grouped)):
        for folder in children:
            done += 1
            try:
                item = scan_wallpaper_folder(folder)
            except Exception as exc:
                item = {"id": path_id(folder), "title": folder.name, "type": "unknown",
                        "workshopId": folder.name, "path": str(folder), "sizeBytes": 0,
                        "files": [], "previewIndex": None, "videoIndex": None,
                        "status": "scan error", "notes": [str(exc)]}
            if not include_packed:
                item["files"] = [f for f in item["files"] if f["kind"] not in ("pkg", "tex", "mpkg")]
                item["notes"] = [n for n in item["notes"] if "packed" not in n]
            if item.get("recordCapable"):
                item["status"] = "recordable"
            found[item["id"]] = item
            if done % 5 == 0 or done == total:
                progress(0.05 + 0.9 * done / max(1, total),
                         f"Scanning {done}/{total} folders…", f"{folder.name}: {item['type']}")
        progress(0.05 + 0.9 * (ci + 1) / len(containers), f"Scanned {container.name}")

    with STATE_LOCK:
        WALLPAPERS.clear()
        WALLPAPERS.update(found)
    counts: Dict[str, int] = {}
    for item in found.values():
        counts[item["type"]] = counts.get(item["type"], 0) + 1
    summary = ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "none"
    log(f"Scan complete: {len(found)} wallpapers ({summary})")
    return {"scanned": len(found), "counts": counts,
            "log": [f"Scanned {len(found)} wallpapers", f"Types: {summary}"]}


# ---------------------------------------------------------------------------
# Binary parsers: PKG, MPKG, TEX
# ---------------------------------------------------------------------------


def u32(data: bytes, pos: int) -> int:
    if pos + 4 > len(data):
        raise ValueError("unexpected end of data")
    return struct.unpack_from("<I", data, pos)[0]


def i32(data: bytes, pos: int) -> int:
    if pos + 4 > len(data):
        raise ValueError("unexpected end of data")
    return struct.unpack_from("<i", data, pos)[0]


def read_i32_string(data: bytes, pos: int, max_len: int = 4096) -> Tuple[str, int]:
    n = u32(data, pos)
    pos += 4
    if n > max_len or n > len(data) - pos:
        raise ValueError(f"invalid string length {n}")
    return data[pos:pos + n].decode("utf-8", "replace"), pos + n


def read_nstring(data: bytes, pos: int, max_len: int = 32) -> Tuple[str, int]:
    limit = len(data) if max_len <= 0 else min(len(data), pos + max_len)
    end = data.find(b"\x00", pos, limit)
    if end < 0:
        end = limit
    return data[pos:end].decode("ascii", "replace"), min(end + 1, len(data))


def lz4_decompress_block(src: bytes, expected: int) -> bytes:
    """Pure-Python LZ4 block decoder (used by compressed .tex mipmaps)."""
    out = bytearray()
    i = 0
    n = len(src)
    while i < n:
        token = src[i]
        i += 1
        lit_len = token >> 4
        if lit_len == 15:
            while i < n:
                b = src[i]
                i += 1
                lit_len += b
                if b != 255:
                    break
        if i + lit_len > n:
            raise ValueError("invalid LZ4 literal length")
        out.extend(src[i:i + lit_len])
        i += lit_len
        if i >= n:
            break
        if i + 2 > n:
            raise ValueError("invalid LZ4 match offset")
        offset = src[i] | (src[i + 1] << 8)
        i += 2
        match_len = token & 0x0F
        if match_len == 15:
            while i < n:
                b = src[i]
                i += 1
                match_len += b
                if b != 255:
                    break
        match_len += 4
        if offset <= 0 or offset > len(out):
            raise ValueError("invalid LZ4 match offset")
        start = len(out) - offset
        for _ in range(match_len):
            out.append(out[start])
            start += 1
        if len(out) > expected * 2 and expected > 0:
            break
    return bytes(out[:expected]) if expected > 0 else bytes(out)


def parse_pkg(data: bytes, container_name: str = "") -> List[Tuple[str, bytes]]:
    """Parse Wallpaper Engine PKGV*/PKGM* archives into (name, bytes) pairs."""
    if len(data) < 12:
        raise ValueError("file too small to be a package")
    pos = 0
    magic = ""
    # Scene packages (scene.pkg): length-prefixed "PKGV0005" etc.
    if u32(data, 0) <= 64:
        candidate, after = read_i32_string(data, 0, 64)
        if candidate.startswith("PKGV"):
            magic, pos = candidate, after
    # Mobile packages (*.mpkg): raw "PKGM0014" at offset 4, count at offset 12.
    if not magic and len(data) >= 16 and data[4:12].startswith(b"PKGM") and u32(data, 12) < 100000:
        magic, pos = data[4:12].decode("ascii", "replace"), 16
    if not magic.startswith(("PKGV", "PKGM")):
        raise ValueError(f"not a Wallpaper Engine package (magic {magic!r})")
    count = u32(data, pos)
    pos += 4
    if count > 100000:
        raise ValueError(f"unreasonable entry count {count}")
    entries: List[Tuple[str, int, int]] = []
    for _ in range(count):
        name, pos = read_i32_string(data, pos, 2048)
        offset = u32(data, pos)
        size = u32(data, pos + 4)
        pos += 8
        entries.append((name, offset, size))
    data_start = pos
    out: List[Tuple[str, bytes]] = []
    for name, offset, size in entries:
        start = data_start + offset
        if start < 0 or start + size > len(data):
            continue
        out.append((name, data[start:start + size]))
    return out


def parse_tex_videos(data: bytes, name: str = "") -> List[bytes]:
    """Extract embedded MP4 mipmaps from a Wallpaper Engine TEXV0005 texture."""
    magic1, pos = read_nstring(data, 0, 16)
    if magic1 != "TEXV0005":
        raise ValueError(f"not a TEXV0005 texture ({magic1!r})")
    magic2, pos = read_nstring(data, pos, 16)
    if magic2 != "TEXI0001":
        raise ValueError(f"unexpected texture header ({magic2!r})")
    pos += 7 * 4  # format, flags, texture w/h, image w/h, unknown
    cmagic, pos = read_nstring(data, pos, 16)
    if not cmagic.startswith("TEXB"):
        raise ValueError(f"unexpected image container ({cmagic!r})")
    version = int(cmagic[4:]) if cmagic[4:].isdigit() else 1
    image_count = u32(data, pos)
    pos += 4
    if image_count > 100:
        raise ValueError(f"unreasonable image count {image_count}")
    image_format = -1
    if version == 3:
        image_format = i32(data, pos)
        pos += 4
    elif version == 4:
        image_format = i32(data, pos)
        is_video_mp4 = i32(data, pos + 4)
        pos += 8
        if image_format == -1 and is_video_mp4 == 1:
            image_format = 35  # FIF_MP4
        if image_format != 35:
            version = 3
    is_video = image_format == 35
    videos: List[bytes] = []
    for _ in range(image_count):
        mip_count = u32(data, pos)
        pos += 4
        if mip_count > 32:
            raise ValueError(f"unreasonable mipmap count {mip_count}")
        for _mip in range(mip_count):
            if version == 4:
                if i32(data, pos) != 1:
                    raise ValueError("unexpected TEXB0004 mipmap header")
                pos += 4
                if i32(data, pos) != 2:
                    raise ValueError("unexpected TEXB0004 mipmap header 2")
                pos += 4
                _, pos = read_nstring(data, pos, 0)  # condition JSON, can be long
                pos += 4  # trailing constant 1
            pos += 8  # width, height
            if version >= 2:
                compressed = i32(data, pos) == 1
                decompressed_size = u32(data, pos + 4)
                pos += 8
            else:
                compressed = False
                decompressed_size = 0
            byte_count = u32(data, pos)
            pos += 4
            if byte_count > len(data) - pos or byte_count > 500_000_000:
                raise ValueError("invalid mipmap byte count")
            chunk = data[pos:pos + byte_count]
            pos += byte_count
            if compressed:
                try:
                    chunk = lz4_decompress_block(chunk, decompressed_size)
                except Exception:
                    continue
            if is_video and chunk[4:8] == b"ftyp":
                videos.append(chunk)
            elif chunk[4:8] == b"ftyp" and len(chunk) > 100000:
                videos.append(chunk)
    return videos


def find_embedded_mp4(data: bytes, max_hits: int = 12) -> List[bytes]:
    """Fallback: locate complete ISO-BMFF movies inside arbitrary binary data."""
    out: List[bytes] = []
    start = 0
    while len(out) < max_hits:
        idx = data.find(b"ftyp", start)
        if idx < 0 or idx < 4:
            break
        box_start = idx - 4
        size = u32(data, box_start) if box_start + 4 <= len(data) else 0
        if size < 16 or size > len(data) - box_start:
            start = idx + 4
            continue
        pos = box_start
        saw_moov = saw_mdat = False
        while pos + 8 <= len(data):
            bsize = u32(data, pos)
            btype = data[pos + 4:pos + 8]
            header = 8
            if bsize == 1:
                if pos + 16 > len(data):
                    break
                bsize = struct.unpack_from("<Q", data, pos + 8)[0]
                header = 16
            elif bsize == 0:
                bsize = len(data) - pos
            if bsize < header or pos + bsize > len(data):
                break
            if btype == b"moov":
                saw_moov = True
            elif btype == b"mdat":
                saw_mdat = True
            pos += bsize
            if saw_moov and saw_mdat:
                break
        if saw_moov and saw_mdat and pos > box_start:
            out.append(data[box_start:pos])
            start = pos
        else:
            start = idx + 4
    return out


def videos_from_packed_file(path: Path, progress) -> List[Tuple[str, bytes]]:
    """Return (suggested name, bytes) for every video found in a packed file."""
    data = path.read_bytes()
    videos: List[Tuple[str, bytes]] = []
    ext = path.suffix.lower()
    try:
        entries = parse_pkg(data, path.name)
        for name, content in entries:
            low = name.lower()
            if low.endswith((".mp4", ".m4v", ".mov", ".webm", ".mkv", ".avi")):
                if content[4:8] == b"ftyp":
                    videos.append((Path(name).name, content))
            elif low.endswith(".tex"):
                for i, blob in enumerate(parse_tex_videos(content, name)):
                    videos.append((f"{Path(name).stem}_{i}.mp4", blob))
        if not videos:
            # Some packages do not use the documented entry table.
            for i, blob in enumerate(find_embedded_mp4(data)):
                videos.append((f"{path.stem}_{i}.mp4", blob))
    except Exception as exc:
        progress(0, "", f"  {path.name}: package parse failed ({exc}); scanning raw data")
        for i, blob in enumerate(find_embedded_mp4(data)):
            videos.append((f"{path.stem}_{i}.mp4", blob))
    if not videos and ext == ".tex":
        for i, blob in enumerate(parse_tex_videos(data, path.name)):
            videos.append((f"{path.stem}_{i}.mp4", blob))
    if not videos:
        for i, blob in enumerate(find_embedded_mp4(data)):
            videos.append((f"{path.stem}_{i}.mp4", blob))
    return videos


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def ffmpeg_convert(source: Path, target: Path, convert: str,
                   ffmpeg_path: str, progress) -> None:
    cmd = [ffmpeg_path, "-hide_banner", "-loglevel", "error", "-y", "-i", str(source)]
    if convert == "remux":
        cmd += ["-map", "0:v:0?", "-map", "0:a?"]  # type: ignore[list-item]
        cmd += ["-c", "copy", "-movflags", "+faststart", str(target)]
    else:
        cmd += ["-map", "0:v:0?", "-map", "0:a?", "-c:v", "libx264", "-crf", "18",
                "-preset", "medium", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart", str(target)]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                                timeout=1800)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("ffmpeg timed out after 30 minutes") from exc
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {result.stderr.strip()[:400] or result.returncode}")


def job_extract(progress, ids: List[str], output_dir: str, mode: str,
                convert: str, overwrite: bool, rename: bool, dedupe: bool) -> Dict[str, Any]:
    with STATE_LOCK:
        selected = [WALLPAPERS[i] for i in ids if i in WALLPAPERS]
    if not selected:
        raise ValueError("No wallpapers selected (run a scan first).")

    out_root = Path(output_dir).expanduser()
    out_root.mkdir(parents=True, exist_ok=True)
    ffmpeg_path = CONFIG.get("ffmpegPath") or CONFIG["ffmpeg"].get("path")
    if mode == "convert" and not (ffmpeg_path and Path(ffmpeg_path).is_file()):
        raise ValueError("ffmpeg is required for convert/remux mode but was not found.")

    seen_hashes: set[str] = set()
    copied = skipped = failed = 0
    outputs: List[str] = []
    total = len(selected)

    for idx, item in enumerate(selected):
        folder = Path(item["path"])
        progress(idx / total, f"Extracting {idx + 1}/{total}: {item['title']}",
                 f"→ {item['title']}")
        label = safe_name(item["title"] if rename else folder.name)
        items_to_write: List[Tuple[Path, Optional[bytes], str]] = []

        if mode in ("copy", "convert"):
            candidates = [folder / f["name"] for f in item["files"]
                          if f["kind"] == "video"]
            if not candidates and item.get("type") == "video":
                candidates = [folder / str(json.loads((folder / "project.json").read_text(
                    encoding="utf-8", errors="ignore")).get("file", ""))]
            for src in candidates:
                if not src.is_file():
                    continue
                if mode == "convert":
                    target = out_root / f"{label}{src.suffix if convert == 'remux' and src.suffix.lower() != '.mp4' else '.mp4'}"
                elif rename:
                    target = out_root / f"{label}_{src.name}"
                else:
                    target = out_root / src.name
                items_to_write.append((src, None, str(target)))
        else:  # packed mode
            packed_files = [folder / f["name"] for f in item["files"]
                            if f["kind"] in ("pkg", "tex", "mpkg")]
            if not packed_files:
                progress(idx / total, "", f"  no packed files in {item['title']}")
            for packed in packed_files:
                try:
                    for name, blob in videos_from_packed_file(packed, progress):
                        target = out_root / (f"{label}_{name}" if rename else name)
                        items_to_write.append((packed, blob, str(target)))
                except Exception as exc:
                    progress(idx / total, "", f"  {packed.name}: {exc}")

        for src, blob, target_str in items_to_write:
            target = Path(target_str)
            try:
                if dedupe:
                    digest = sha256_bytes(blob) if blob is not None else sha256_file(src)
                    if digest in seen_hashes:
                        skipped += 1
                        progress(idx / total, "", f"  skipped duplicate: {src.name}")
                        continue
                    seen_hashes.add(digest)
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() and not overwrite:
                    skipped += 1
                    progress(idx / total, "", f"  exists, skipped: {target.name}")
                    continue
                if blob is not None:
                    target.write_bytes(blob)
                elif mode == "convert":
                    ffmpeg_convert(src, target, convert, ffmpeg_path, progress)
                else:
                    shutil.copy2(src, target)
                copied += 1
                outputs.append(str(target))
                progress(idx / total, "", f"  saved: {target.name} ({human_size(file_size(target))})")
            except Exception as exc:
                failed += 1
                progress(idx / total, "", f"  FAILED {src.name}: {exc}")

    progress(1.0, "Extraction complete")
    return {"copied": copied, "skipped": skipped, "failed": failed,
            "outputDir": str(out_root), "files": outputs[:200]}


def job_install_ffmpeg(progress) -> Dict[str, Any]:
    if sys.platform != "win32":
        raise RuntimeError("Automatic ffmpeg install is Windows-only. Install ffmpeg "
                           "with your package manager or set a custom ffmpeg path.")
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    target = BIN_DIR / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
    if target.is_file() and probe_ffmpeg(str(target)):
        with STATE_LOCK:
            CONFIG["ffmpegPath"] = str(target)
            CONFIG["ffmpeg"] = detect_ffmpeg(str(target))
        save_config(CONFIG)
        return {"path": str(target), "version": CONFIG["ffmpeg"]["version"]}

    url = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
    archive = BIN_DIR / "ffmpeg-download.zip"
    progress(0.05, "Downloading ffmpeg (~100 MB)…", url)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "WE-Video-Extractor/1.0"})
        with urllib.request.urlopen(req, timeout=120) as response, archive.open("wb") as fh:
            total = int(response.headers.get("Content-Length", 0))
            read = 0
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                fh.write(chunk)
                read += len(chunk)
                progress(0.05 + 0.65 * (read / total) if total else 0.4,
                         f"Downloading ffmpeg: {human_size(read)}")
        progress(0.75, "Extracting ffmpeg…")
        with zipfile.ZipFile(archive) as zf:
            members = [m for m in zf.namelist()
                       if m.endswith("/bin/ffmpeg.exe") or m.endswith("/bin/ffmpeg")]
            if not members:
                raise RuntimeError("ffmpeg.exe not found in downloaded archive")
            with zf.open(members[0]) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)
        archive.unlink(missing_ok=True)
    except Exception as exc:
        archive.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg download failed: {exc}") from exc
    version = probe_ffmpeg(str(target))
    if not version:
        raise RuntimeError("downloaded ffmpeg could not be executed")
    with STATE_LOCK:
        CONFIG["ffmpegPath"] = str(target)
        CONFIG["ffmpeg"] = {"available": True, "path": str(target), "version": version}
    save_config(CONFIG)
    progress(1.0, "ffmpeg installed")
    return {"path": str(target), "version": version}


# ---------------------------------------------------------------------------
# Web wallpaper recording
# ---------------------------------------------------------------------------


def job_record(progress, ids: List[str], output_dir: str, options: Dict[str, Any]) -> Dict[str, Any]:
    """Record web wallpapers by rendering them in Chrome and capturing canvas frames.

    Output is always a video-only WebM file produced by Chrome's MediaRecorder.
    No ffmpeg and no audio track are involved, so this works without the
    optional ffmpeg download.
    """
    if we_capture is None:
        raise ValueError("Capture module (we_capture.py) is missing next to this script.")

    with STATE_LOCK:
        selected = [WALLPAPERS[i] for i in ids if i in WALLPAPERS]
    if not selected:
        raise ValueError("No wallpapers selected (run a scan first).")

    targets = [item for item in selected if item.get("recordCapable")]
    skipped = [item for item in selected if not item.get("recordCapable")]
    if not targets:
        raise ValueError("None of the selected wallpapers can be recorded. "
                         "Recording works for web wallpapers that have an HTML entry file.")

    chrome_path = str(options.get("chromePath") or CONFIG["record"].get("chromePath") or "") or None
    duration = float(options.get("durationSec") or CONFIG["record"]["durationSec"])
    fps = int(options.get("fps") or CONFIG["record"]["fps"])
    bitrate = float(options.get("bitrateMbps") or CONFIG["record"]["bitrateMbps"])
    delay = float(options.get("startDelaySec", CONFIG["record"]["startDelaySec"]))
    properties = options.get("properties") if isinstance(options.get("properties"), dict) else None
    overwrite = bool(options.get("overwrite", False))
    rename = bool(options.get("rename", True))

    out_root = Path(output_dir).expanduser()
    out_root.mkdir(parents=True, exist_ok=True)

    written: List[str] = []
    failed: List[Dict[str, str]] = []
    total = len(targets)

    for idx, item in enumerate(targets):
        folder = Path(item["path"])
        base = idx / total

        def sub(frac: float, message: str, line: str = "") -> None:
            progress(base + frac / total, message, line)

        label = safe_name(item["title"] if rename else folder.name)
        target = out_root / f"{label}.webm"
        if target.exists() and not overwrite:
            stem, n = label, 2
            while target.exists():
                target = out_root / f"{stem} ({n}).webm"
                n += 1

        sub(0.0, f"Recording {idx + 1}/{total}: {item['title']}", f"→ {item['title']}")
        try:
            result = we_capture.record_wallpaper(
                folder, target, sub,
                duration_sec=duration, fps=fps, bitrate_mbps=bitrate,
                start_delay_sec=delay, properties=properties,
                chrome_path=chrome_path, entry_file=item.get("entryFile") or None,
            )
            written.append(str(target))
            sub(1.0, "", f"  saved {target.name} "
                         f"({result.get('width')}x{result.get('height')}, "
                         f"{human_size(result.get('bytes', 0))})")
        except Exception as exc:
            failed.append({"title": item["title"], "error": str(exc)})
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
        "format": "webm",
        "videoOnly": True,
    }


# ---------------------------------------------------------------------------
# Native folder picker (server-side)
# ---------------------------------------------------------------------------


def pick_folder(body: Dict[str, Any]) -> Dict[str, Any]:
    """Open a native folder-selection dialog on the machine running the server.

    Uses tkinter's filedialog, which is part of the Python standard library on
    Windows. The dialog blocks this HTTP handler thread until the user chooses
    a folder or cancels, so the frontend gives this request a longer timeout.
    """
    mode = str(body.get("mode", "folder"))
    if mode != "folder":
        return {"ok": False, "error": "unsupported browse mode"}, 400

    start = str(body.get("start") or "").strip()
    initial = start if start and Path(start).is_dir() else ""

    try:
        import tkinter as tk
        from tkinter import filedialog
    except Exception as exc:
        return {"ok": False, "error": f"folder picker unavailable: {exc}"}, 500

    root = None
    try:
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        kwargs: Dict[str, Any] = {"title": "Select a folder"}
        if initial:
            kwargs["initialdir"] = initial
        selected = filedialog.askdirectory(**kwargs)
    except Exception as exc:
        return {"ok": False, "error": f"could not open folder picker: {exc}"}, 500
    finally:
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass

    if not selected:
        return {"ok": True, "cancelled": True, "path": None}
    return {"ok": True, "cancelled": False, "path": str(Path(selected))}


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    server_version = "WEExtractor/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        if os.environ.get("WE_EXTRACT_VERBOSE"):
            super().log_message(fmt, *args)

    # -- response helpers ----------------------------------------------------

    def _send(self, status: int, body: bytes, content_type: str,
              headers: Optional[Dict[str, str]] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _send_file(self, target: Path, content_type: str) -> None:
        size = target.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            with target.open("rb") as fh:
                while True:
                    chunk = fh.read(64 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def read_json(self) -> Dict[str, Any]:
        # Only accept same-origin JSON POSTs. Rejecting a foreign Origin here
        # stops other web pages from driving this localhost API; a simple
        # text/plain POST needs no preflight, so checking Content-Type alone is
        # not sufficient.
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise ValueError("Content-Type must be application/json")
        origin = self.headers.get("Origin")
        if origin:
            expected = f"http://127.0.0.1:{self.server.server_port}"
            if origin.rstrip("/") != expected:
                raise ValueError("cross-origin request rejected")
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length < 0 or length > 2 * 1024 * 1024:
                raise ValueError("request body too large")
            raw = self.rfile.read(length) if length else b"{}"
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"invalid JSON body: {exc}") from exc

    # -- routing -------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: C901
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        try:
            if path == "/api/config":
                with STATE_LOCK:
                    return self.json(json.loads(json.dumps(CONFIG)))
            if path == "/api/wallpapers":
                with STATE_LOCK:
                    return self.json({"items": list(WALLPAPERS.values())})
            if path.startswith("/api/jobs/"):
                job_id = path.split("/")[3]
                with STATE_LOCK:
                    job = JOBS.get(job_id)
                return self.json(job) if job else self.json({"error": "unknown job"}, 404)
            if path.startswith("/api/preview/"):
                return self.serve_preview(path)
            if path == "/" or path == "/index.html":
                target = WEB_DIR / "index.html"
            else:
                target = WEB_DIR / path.lstrip("/")
                if not is_within(target, WEB_DIR):
                    return self.json({"error": "forbidden"}, 403)
            if target.is_file():
                ctype = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                         ".js": "application/javascript; charset=utf-8",
                         ".svg": "image/svg+xml", ".ico": "image/x-icon",
                         ".png": "image/png", ".jpg": "image/jpeg",
                         ".woff": "font/woff", ".woff2": "font/woff2",
                         ".ttf": "font/ttf"}.get(target.suffix.lower(),
                                                                         "application/octet-stream")
                return self._send_file(target, ctype)
            return self.json({"error": "not found"}, 404)
        except Exception as exc:
            log(f"GET {path} failed: {exc}\n{traceback.format_exc()}")
            return self.json({"error": "Internal server error"}, 500)

    def serve_preview(self, path: str) -> None:
        parts = path.split("/")
        if len(parts) < 5:
            return self.json({"error": "bad preview path"}, 400)
        wallpaper_id, file_index = parts[3], parts[4]
        with STATE_LOCK:
            item = WALLPAPERS.get(wallpaper_id)
        if not item:
            return self.json({"error": "unknown wallpaper"}, 404)
        try:
            file_info = item["files"][int(file_index)]
        except (ValueError, IndexError, KeyError):
            return self.json({"error": "bad file index"}, 404)
        source = Path(item["path"]) / file_info["name"]
        # Scanned names are relative paths; reject anything that escapes the
        # wallpaper folder before serving it.
        if not is_within(source, Path(item["path"])):
            return self.json({"error": "forbidden"}, 403)
        if not source.is_file():
            return self.json({"error": "file missing"}, 404)
        size = source.stat().st_size
        ctype = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                 ".gif": "image/gif", ".webp": "image/webp", ".mp4": "video/mp4",
                 ".webm": "video/webm", ".mkv": "video/x-matroska"}.get(
                     source.suffix.lower(), "application/octet-stream")
        headers: Dict[str, str] = {"Accept-Ranges": "bytes"}
        start, end = 0, size - 1
        status = 200
        parsed = decode_range(self.headers.get("Range", ""), size)
        if parsed is not None:
            start, end = parsed
            status = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        else:
            # A plain GET of a large video must not allocate the whole file.
            # Serve a bounded head; the browser's Range requests fetch the rest.
            PREVIEW_CHUNK = 2 * 1024 * 1024
            end = min(end, start + PREVIEW_CHUNK - 1)
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        headers["Content-Length"] = str(length)
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                with source.open("rb") as fh:
                    fh.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = fh.read(min(64 * 1024, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_POST(self) -> None:  # noqa: C901
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        try:
            body = self.read_json()
            if path == "/api/scan":
                job_id = new_job("scan", job_scan, (
                    [str(p) for p in body.get("paths", [])],
                    bool(body.get("includeWorkshop", True)),
                    bool(body.get("includeMyProjects", True)),
                    bool(body.get("includePacked", True))))
                return self.json({"jobId": job_id})
            if path == "/api/extract":
                mode = body.get("mode", "copy")
                if mode not in ("copy", "packed", "convert"):
                    return self.json({"error": "invalid mode"}, 400)
                job_id = new_job("extract", job_extract, (
                    [str(i) for i in body.get("ids", [])],
                    str(body.get("outputDir") or CONFIG["outputDir"]),
                    mode, str(body.get("convert", "none")),
                    bool(body.get("overwrite", False)),
                    bool(body.get("rename", False)),
                    bool(body.get("dedupe", False))))
                return self.json({"jobId": job_id})
            if path == "/api/record":
                job_id = new_job("record", job_record, (
                    [str(i) for i in body.get("ids", [])],
                    str(body.get("outputDir") or CONFIG["outputDir"]),
                    {
                        "durationSec": body.get("durationSec"),
                        "fps": body.get("fps"),
                        "bitrateMbps": body.get("bitrateMbps"),
                        "startDelaySec": body.get("startDelaySec"),
                        "properties": body.get("properties"),
                        "overwrite": bool(body.get("overwrite", False)),
                        "rename": bool(body.get("rename", True)),
                        "chromePath": body.get("chromePath"),
                    }))
                return self.json({"jobId": job_id})
            if path == "/api/ffmpeg/install":
                job_id = new_job("ffmpeg", job_install_ffmpeg)
                return self.json({"jobId": job_id})
            if path == "/api/config":
                with STATE_LOCK:
                    if "outputDir" in body:
                        CONFIG["outputDir"] = str(body["outputDir"])
                    if "ffmpegPath" in body:
                        CONFIG["ffmpegPath"] = str(body["ffmpegPath"])
                        CONFIG["ffmpeg"] = detect_ffmpeg(CONFIG["ffmpegPath"])
                    if "steamPaths" in body and isinstance(body["steamPaths"], list):
                        CONFIG["steamPaths"] = [str(p) for p in body["steamPaths"]]
                    if isinstance(body.get("record"), dict):
                        for key in ("durationSec", "fps", "bitrateMbps", "startDelaySec", "chromePath"):
                            if key in body["record"]:
                                CONFIG["record"][key] = body["record"][key]
                        CONFIG["record"] = _normalize_record_settings(CONFIG["record"])
                        CONFIG["record"]["chrome"] = detect_chrome(CONFIG["record"].get("chromePath"))
                    save_config(CONFIG)
                    return self.json({"ok": True, "config": json.loads(json.dumps(CONFIG))})
            if path == "/api/browse":
                picked = pick_folder(body)
                if isinstance(picked, tuple):
                    payload, status = picked
                    return self.json(payload, status)
                return self.json(picked)
            if path == "/api/open":
                target = Path(str(body.get("path", ""))).expanduser()
                try:
                    target = target.resolve()
                except OSError:
                    return self.json({"ok": False, "error": "invalid path"}, 400)
                if not target.exists():
                    return self.json({"ok": False, "error": "path does not exist"}, 404)
                # Only open directories, or the parent of a file, and only when the
                # path is inside a configured source, a scanned wallpaper, or the
                # configured output directory.
                allowed_roots: List[Path] = []
                with STATE_LOCK:
                    for p in CONFIG.get("steamPaths", []):
                        try:
                            allowed_roots.append(Path(p).resolve())
                        except OSError:
                            pass
                    try:
                        allowed_roots.append(Path(CONFIG.get("outputDir", "")).resolve())
                    except OSError:
                        pass
                    for item in WALLPAPERS.values():
                        try:
                            allowed_roots.append(Path(item.get("path", "")).resolve())
                        except OSError:
                            pass
                if not any(is_within(target, root) or is_within(target.parent, root) for root in allowed_roots):
                    return self.json({"ok": False, "error": "path is outside allowed roots"}, 403)
                open_target = target if target.is_dir() else target.parent
                if sys.platform == "win32":
                    subprocess.Popen(["explorer", str(open_target)])
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", str(open_target)])
                else:
                    subprocess.Popen(["xdg-open", str(open_target)])
                return self.json({"ok": True})
            return self.json({"error": "not found"}, 404)
        except ValueError as exc:
            return self.json({"error": str(exc)}, 400)
        except Exception as exc:
            log(f"POST {path} failed: {exc}\n{traceback.format_exc()}")
            return self.json({"error": "Internal server error"}, 500)

    def do_OPTIONS(self) -> None:
        self._send(204, b"", "text/plain")


class Server(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    global CONFIG
    CONFIG = load_config()
    log(f"{APP_NAME} v{VERSION}")
    log(f"Steam sources detected: {len(CONFIG['steamPaths'])}")
    for p in CONFIG["steamPaths"]:
        log(f"  • {p}")
    log(f"ffmpeg: {CONFIG['ffmpeg']['version'] or 'not found'}")
    chrome = CONFIG["record"].get("chrome") or {}
    log(f"Chrome (record mode): {chrome.get('path') or chrome.get('error') or 'not found'}")
    log(f"Output: {CONFIG['outputDir']}")

    server = None
    for port in range(PORT, PORT + 12):
        try:
            server = Server(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if server is None:
        log("Could not bind a local port")
        sys.exit(1)
    url = f"http://127.0.0.1:{server.server_port}"
    log(f"GUI: {url}")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    if "--scan" in sys.argv:
        job_id = new_job("scan", job_scan, (CONFIG["steamPaths"], True, True, True))
        log(f"Auto-scan started: {job_id}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("Shutting down")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
