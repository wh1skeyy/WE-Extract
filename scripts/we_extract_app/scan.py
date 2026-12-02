"""Wallpaper scanning and classification."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .jobs import JobCancelled
from .shared import APP_ID, AUDIO_EXTS, IMAGE_EXTS, VIDEO_EXTS, atomic_write_text, is_within, log

Progress = Callable[[float, str, str], None]


def cache_file_path() -> Path:
    """Location of the persistent scan cache (resolved at call time)."""
    return Path.home() / ".we_extract_scan_cache.json"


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


def iter_files_scandir(folder: Path, max_depth: int = 4) -> List[Dict[str, Any]]:
    """Return file metadata using os.scandir/DirEntry.stat for performance."""
    import os

    out: List[Dict[str, Any]] = []

    def walk(d: Path, depth: int) -> None:
        if depth > max_depth:
            return
        try:
            with os.scandir(d) as it:
                entries = sorted(list(it), key=lambda e: e.name.lower())
        except OSError:
            return
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    walk(Path(entry.path), depth + 1)
                elif entry.is_file(follow_symlinks=False):
                    st = entry.stat(follow_symlinks=False)
                    rel = str(Path(entry.path).relative_to(folder)).replace("\\", "/")
                    out.append({
                        "name": rel,
                        "size": int(st.st_size),
                        "kind": file_kind(entry.name),
                        "mtimeNs": int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))),
                    })
            except OSError:
                continue

    walk(folder, 0)
    out.sort(key=lambda x: (-int(x.get("size", 0)), str(x.get("name", "")).lower()))
    return out


def read_project_json(folder: Path) -> Dict[str, Any]:
    pj = folder / "project.json"
    if not pj.is_file():
        return {}
    try:
        data = json.loads(pj.read_text(encoding="utf-8", errors="ignore"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


LEGACY_TYPE_EXTS: Dict[str, tuple[str, ...]] = {
    "application": (".exe", ".msi", ".bat", ".cmd"),
    "scene": (".json", ".scene", ".pkg", ".tex", ".mpkg"),
    "web": (".html", ".htm"),
}


def infer_legacy_type(declared: str) -> str:
    ext = Path(declared.replace("\\", "/")).suffix.lower()
    for legacy_type, exts in LEGACY_TYPE_EXTS.items():
        if ext in exts:
            return legacy_type
    return "scene"


def _pick_preview_index(files: List[Dict[str, Any]]) -> Optional[int]:
    # A2: prefer smallest static preview.* (jpg/png/webp) for grid; GIF kept in files for hover/player.
    static_exts = {".jpg", ".jpeg", ".png", ".webp"}
    best: Optional[tuple[int, int, str]] = None
    for i, f in enumerate(files):
        if f.get("kind") != "image":
            continue
        name = str(f.get("name", "")).lower()
        if "preview" not in name:
            continue
        ext = Path(name).suffix.lower()
        if ext in static_exts:
            key = (int(f.get("size", 0)), i, name)
            if best is None or key < best:
                best = key
    if best is not None:
        return best[1]
    # Fallback: smallest preview image of any type, then smallest image.
    best_any: Optional[tuple[int, int]] = None
    for i, f in enumerate(files):
        if f.get("kind") != "image":
            continue
        name = str(f.get("name", "")).lower()
        if "preview" in name:
            key = (int(f.get("size", 0)), i)
            if best_any is None or key < best_any:
                best_any = key
    if best_any is not None:
        return best_any[1]
    best_img: Optional[tuple[int, int]] = None
    for i, f in enumerate(files):
        if f.get("kind") == "image":
            key = (int(f.get("size", 0)), i)
            if best_img is None or key < best_img:
                best_img = key
    return best_img[1] if best_img else None


def scan_wallpaper_folder(folder: Path, include_packed: bool = True) -> Dict[str, Any]:
    data = read_project_json(folder)
    declared = str(data.get("file", "") or "")
    declared_norm = declared.replace("\\", "/").lower()
    raw_type = str(data.get("type", "") or "").strip().lower()
    inferred = raw_type not in ("video", "scene", "web", "application")
    wtype = infer_legacy_type(declared) if inferred else raw_type

    files = iter_files_scandir(folder)
    # A3: filter packed files before computing indices when include_packed is False.
    if not include_packed:
        files = [f for f in files if f.get("kind") not in ("pkg", "tex", "mpkg")]

    video_idx: Optional[int] = None
    if not inferred and wtype == "video":
        # A5: declared videoIndex only for declared video wallpapers.
        for i, f in enumerate(files):
            if f.get("kind") == "video" and str(f.get("name", "")).lower() == declared_norm:
                video_idx = i
                break
        if video_idx is None:
            for i, f in enumerate(files):
                if f.get("kind") == "video":
                    video_idx = i
                    break

    preview_idx = _pick_preview_index(files)

    notes: List[str] = []
    status = "ready"
    if inferred:
        src = declared or "its file list"
        notes.append(f"Legacy project (no type declared); classified as {wtype} from {src}")
    if wtype == "video" and video_idx is None:
        notes.append("Video file declared in project.json was not found")
        status = "missing video"
    packed_count = sum(1 for f in files if f.get("kind") in ("pkg", "tex", "mpkg"))
    if packed_count and wtype != "video":
        notes.append(f"{packed_count} packed file(s) available for extraction")
    if not include_packed:
        # We don't know packed count from filtered list; check on disk lightly? No - keep note logic simple.
        pass

    workshop_id = str(data.get("workshopid", "") or folder.name)
    entry_file = ""
    if declared:
        # C5: constrain declared entry path within wallpaper folder.
        candidate = (folder / declared.replace("\\", "/"))
        if candidate.is_file() and is_within(candidate, folder):
            entry_file = str(declared).replace("\\", "/")
    if not entry_file:
        for guess in ("index.html", "index.htm"):
            if (folder / guess).is_file():
                entry_file = guess
                break
    record_capable = wtype == "web" and bool(entry_file)
    if wtype == "web" and not entry_file:
        notes.append("No HTML entry file found; cannot record this web wallpaper")
        status = status if status != "ready" else "missing entry"

    # D3: do not send full files array; send kind counts and indices.
    kind_counts: Dict[str, int] = {}
    for f in files:
        k = str(f.get("kind", "other"))
        kind_counts[k] = kind_counts.get(k, 0) + 1

    # Keep minimal file metadata needed by UI (preview/video paths/sizes/kinds).
    # Also keep names for extraction logic server-side; API layer can trim.
    ui_files = [
        {"name": f["name"], "size": f["size"], "kind": f["kind"]}
        for f in files
    ]

    return {
        "id": path_id(folder),
        "title": str(data.get("title", "") or folder.name),
        "type": wtype,
        "workshopId": workshop_id,
        "path": str(folder),
        "sizeBytes": sum(int(f.get("size", 0)) for f in files),
        "files": ui_files,
        "fileCounts": kind_counts,
        "previewIndex": preview_idx,
        "videoIndex": video_idx,
        "entryFile": entry_file,
        "recordCapable": record_capable,
        "status": status,
        "notes": notes,
    }


def wallpaper_roots_for(path_str: str, include_workshop: bool, include_local: bool) -> List[Path]:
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
    project_json = root / "project.json"
    if project_json.is_file():
        out.append(root)
    if root.name == APP_ID and include_workshop:
        out.append(root)
    if root.name in ("myprojects", "defaultprojects") and include_local:
        out.append(root)
    return list(dict.fromkeys(out))


def load_scan_cache(cache_file: Optional[Path] = None) -> Dict[str, Any]:
    """Read the scan cache; any error yields an empty cache."""
    path = cache_file if cache_file is not None else cache_file_path()
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def save_scan_cache(cache: Dict[str, Any], cache_file: Optional[Path] = None) -> None:
    path = cache_file if cache_file is not None else cache_file_path()
    try:
        atomic_write_text(path, json.dumps(cache))
    except Exception as exc:
        log("Could not write scan cache: %s", exc)


def collect_wallpapers(
    roots: List[str],
    include_workshop: bool = True,
    include_local: bool = True,
    include_packed: bool = True,
    progress: Optional[Progress] = None,
    cancel_event: Any = None,
    cache_file: Optional[Path] = None,
) -> Dict[str, Dict[str, Any]]:
    """Scan Steam roots and return ``{wallpaper_id: item}``.

    Plain function: no shared mutable state beyond the persistent scan cache.
    ``progress(frac, message, line)`` and ``cancel_event`` are optional, so the
    HTTP job system and the CLI can both drive it. Raises ``JobCancelled`` when
    ``cancel_event`` is set.
    """
    def emit(frac: float, message: str, line: str = "") -> None:
        if progress is not None:
            progress(frac, message, line)

    def check_cancel() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise JobCancelled("cancelled")

    path = cache_file if cache_file is not None else cache_file_path()
    cache = load_scan_cache(path)

    containers: List[Path] = []
    for r in roots:
        try:
            containers.extend(wallpaper_roots_for(str(r), include_workshop, include_local))
        except Exception:
            continue
    uniq: List[Path] = []
    seen_c = set()
    for c in containers:
        k = str(c.resolve()).lower()
        if k in seen_c:
            continue
        seen_c.add(k)
        uniq.append(c)
    containers = uniq

    grouped: List[List[Path]] = []
    for container in containers:
        check_cancel()
        emit(0.02, f"Enumerating {container}…")
        try:
            children = [p for p in sorted(container.iterdir(), key=lambda x: x.name.lower()) if p.is_dir()]
        except Exception as exc:
            log("Could not read container %s: %s", container, exc)
            children = []
        grouped.append(children)

    total = sum(len(g) for g in grouped)
    done = 0
    found: Dict[str, Dict[str, Any]] = {}
    for ci, (container, children) in enumerate(zip(containers, grouped)):
        for folder in children:
            check_cancel()
            done += 1
            key = str(folder.resolve()).lower()
            try:
                st = folder.stat()
                sig = f"{int(getattr(st, 'st_mtime_ns', int(st.st_mtime * 1e9)))}:{st.st_size}:{include_packed}"
            except OSError:
                sig = ""
            cached = cache.get(key)
            item = None
            if isinstance(cached, dict) and cached.get("_sig") == sig and isinstance(cached.get("item"), dict):
                item = cached["item"]
            if item is None:
                try:
                    item = scan_wallpaper_folder(folder, include_packed=include_packed)
                except Exception as exc:
                    item = {
                        "id": path_id(folder),
                        "title": folder.name,
                        "type": "unknown",
                        "workshopId": folder.name,
                        "path": str(folder),
                        "sizeBytes": 0,
                        "files": [],
                        "fileCounts": {},
                        "previewIndex": None,
                        "videoIndex": None,
                        "entryFile": "",
                        "recordCapable": False,
                        "status": "scan error",
                        "notes": [str(exc)],
                    }
                cache[key] = {"_sig": sig, "item": item}
            if item.get("recordCapable"):
                item["status"] = "recordable"
            found[item["id"]] = item
            if done % 5 == 0 or done == total:
                emit(0.05 + 0.9 * done / max(1, total), f"Scanning {done}/{total} folders…",
                     f"{folder.name}: {item.get('type')}")
        emit(0.05 + 0.9 * (ci + 1) / max(1, len(containers)), f"Scanned {container.name}")

    save_scan_cache(cache, path)
    return found
