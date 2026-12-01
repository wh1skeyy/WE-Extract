"""Shared helpers for WE-Extract."""

from __future__ import annotations

import logging
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Optional, Tuple

VERSION = "1.1.0"
APP_NAME = "Wallpaper Engine Video Extractor"
PORT = 8751
APP_ID = "431960"

# Paths: this file lives in scripts/we_extract_app/shared.py
if getattr(sys, "frozen", False):
    # PyInstaller bundle: assets live in the extraction dir, binaries beside the exe.
    SCRIPT_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    ROOT_DIR = SCRIPT_DIR
    WEB_DIR = ROOT_DIR / "web"
    BIN_DIR = Path(sys.executable).resolve().parent / "binaries"
else:
    SCRIPT_DIR = Path(__file__).resolve().parent.parent
    ROOT_DIR = SCRIPT_DIR.parent
    WEB_DIR = ROOT_DIR / "web"
    BIN_DIR = ROOT_DIR / "binaries"

VIDEO_EXTS = {
    ".mp4", ".webm", ".mkv", ".avi", ".mov", ".m4v", ".ogv", ".flv",
    ".mpg", ".mpeg", ".ts", ".m2ts", ".3gp", ".wmv", ".asf",
}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tga", ".dds"}
AUDIO_EXTS = {".mp3", ".wav", ".ogg", ".flac", ".aac", ".m4a", ".wma"}

INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

LOGGER_NAME = "we_extract"
logger = logging.getLogger(LOGGER_NAME)


def setup_logging(verbose: bool = False) -> logging.Logger:
    """Configure the package logger once."""
    if logger.handlers:
        logger.setLevel(logging.DEBUG if verbose else logging.INFO)
        return logger
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("[%(asctime)s] %(message)s", "%H:%M:%S"))
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.propagate = False
    return logger


def log(msg: str, *args: object) -> None:
    """Backward-compatible log helper routing through stdlib logging."""
    if not logger.handlers:
        setup_logging()
    logger.info(msg, *args)


def safe_name(name: str, max_len: int = 100) -> str:
    """Sanitize a string for use as a file/folder name."""
    cleaned = INVALID_FILENAME_CHARS.sub("_", str(name)).strip(" .")
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = cleaned[:max_len].strip(" .")
    if not cleaned:
        cleaned = "video"
    # Windows reserved device names are invalid even with extensions.
    stem = cleaned.split(".", 1)[0].upper()
    if stem in _WINDOWS_RESERVED:
        cleaned = f"_{cleaned}"
    return cleaned or "video"


def is_within(child: Path, parent: Path) -> bool:
    """True when ``child`` resolves inside ``parent``."""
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


def atomic_write_bytes(target: Path, data: bytes) -> None:
    """Write bytes atomically via a sibling .part file + os.replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent), prefix=f".{target.name}.", suffix=".part"
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_write_text(target: Path, text: str, encoding: str = "utf-8") -> None:
    """Write text atomically via a sibling .part file + os.replace."""
    atomic_write_bytes(target, text.encode(encoding))


def atomic_copy2(src: Path, target: Path) -> None:
    """Copy file contents atomically to target; preserves metadata best-effort."""
    import shutil

    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent), prefix=f".{target.name}.", suffix=".part"
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out_fh:
            with src.open("rb") as in_fh:
                shutil.copyfileobj(in_fh, out_fh, 1024 * 1024)
            out_fh.flush()
            os.fsync(out_fh.fileno())
        try:
            shutil.copystat(src, tmp, follow_symlinks=True)
        except OSError:
            pass
        os.replace(tmp, target)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def unique_path(target: Path) -> Path:
    """Return a non-existing path by appending " (n)" before suffix."""
    if not target.exists():
        return target
    stem = target.stem
    suffix = target.suffix
    parent = target.parent
    n = 2
    while True:
        candidate = parent / f"{stem} ({n}){suffix}"
        if not candidate.exists():
            return candidate
        n += 1
