#!/usr/bin/env python3
"""WE-Extract command line interface (stdlib only, Python 3.9+).

Results go to stdout; progress and diagnostics go to stderr, so ``--json``
output stays machine-parseable. Nothing here is interactive.

Exit codes:

* ``0`` success
* ``1`` failure
* ``2`` bad usage
* ``3`` missing dependency (ffmpeg or a Chromium-family browser)
* ``4`` nothing found / partial failure
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from we_extract_app import config as cfgmod  # noqa: E402
from we_extract_app import extract as extractmod  # noqa: E402
from we_extract_app import scan as scanmod  # noqa: E402
from we_extract_app.jobs import JobCancelled  # noqa: E402
from we_extract_app.shared import PORT, VERSION, is_within, log, setup_logging  # noqa: E402

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2
EXIT_MISSING_DEP = 3
EXIT_NOTHING = 4

# Printed for `--help` and for a bare invocation; never for machine output.
# The full banner comes from the project intro generator: Braille logo, name art,
# project art and url. It needs UTF-8 output, so a plain ASCII variant is used when
# the stream cannot carry it (for example a legacy console or a dumb terminal).
BRAILLE_BANNER = r"""
⣀⣀⣀⣀⣀⣀⣀⣀⣀⣀⣀⣀⣀⣀⣀⣀⣀⣀⣀⣀⣀⣀⣀⣀⣀⣀⣀⣀                _     _     _
⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿      __      _| |__ / |___| | _____ _   _ _   _
⢿⣿⣿⣿⣿⣿⣿⣿⣿⠋⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⡿      \ \ /\ / / '_ \| / __| |/ / _ \ | | | | | |
⢸⣿⣿⣿⣿⣿⣿⣿⠃ ⠹⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⡇       \ V  V /| | | | \__ \   <  __/ |_| | |_| |
⢸⣿⣿⣿⣿⣿⣿⣿⡀   ⠙⢿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⡇        \_/\_/ |_| |_|_|___/_|\_\___|\__, |\__, |
⠈⣿⣿⣿⣿⣿⣿⣿⣧    ⠈⡿⠛⠛⠛⠛⠛⠛⠛⢹⣿⣿⣿⣿⠁                                     |___/ |___/
 ⣿⣿⣿⣿⣿⣿⣿⣿⣷⡄          ⣠⣾⣿⣿⣿⣿
 ⢻⣿⣿⣿⣿⣿⣿⣿⣿⣿⡄   ⢀⣀⣤⣤⣶⣾⣿⣿⣿⣿⣿⡟       __      __    _ _                            ___           _            ___     _               _
 ⢸⣿⣿⣿⣿⣿⣿⣿⣿⣿⡇  ⣼⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⡇       \ \    / /_ _| | |_ __  __ _ _ __  ___ _ _  | __|_ _  __ _(_)_ _  ___  | __|_ _| |_ _ _ __ _ __| |_
 ⢸⣿⣿⣿⣿⣿⣿⣿⣿⣿⠇ ⢸⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⡇        \ \/\/ / _` | | | '_ \/ _` | '_ \/ -_) '_| | _|| ' \/ _` | | ' \/ -_) | _|\ \ /  _| '_/ _` / _|  _|
  ⣿⡏⠉⠉⠉⠉⠉⠉⠉   ⠉⠉⠉⠉⠉⠉⠉⠉⠉⠉⢹⣿⠁         \_/\_/\__,_|_|_| .__/\__,_| .__/\___|_|   |___|_||_\__, |_|_||_\___| |___/_\_\\__|_| \__,_\__|\__|
  ⣿⣧                    ⣼⣿                         |_|        |_|                      |___/
  ⢹⣿⡀                  ⢀⣿⡏
  ⢸⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⡇
  ⠸⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⠇        wh1skeyy.github.io
   ⠈⠉⠉⠉⠉⠉⠉⠉⠉⠉⠉⠉⠉⠉⠉⠉⠉⠉⠉⠉⠉⠁
"""

ASCII_BANNER = r"""
          _     _     _
__      _| |__ / |___| | _____ _   _ _   _
\ \ /\ / / '_ \| / __| |/ / _ \ | | | | | |
 \ V  V /| | | | \__ \   <  __/ |_| | |_| |
  \_/\_/ |_| |_|_|___/_|\_\___|\__, |\__, |
                               |___/ |___/

__      __    _ _                            ___           _            ___     _               _
\ \    / /_ _| | |_ __  __ _ _ __  ___ _ _  | __|_ _  __ _(_)_ _  ___  | __|_ _| |_ _ _ __ _ __| |_
 \ \/\/ / _` | | | '_ \/ _` | '_ \/ -_) '_| | _|| ' \/ _` | | ' \/ -_) | _|\ \ /  _| '_/ _` / _|  _|
  \_/\_/\__,_|_|_| .__/\__,_| .__/\___|_|   |___|_||_\__, |_|_||_\___| |___/_\_\\__|_| \__,_\__|\__|
                 |_|        |_|                      |___/

wh1skeyy.github.io
"""


def _braille_banner_ok(stream) -> bool:
    encoding = (getattr(stream, "encoding", "") or "").lower().replace("-", "")
    return encoding == "utf8" and os.environ.get("TERM", "") not in ("linux", "dumb")


def _print_banner(stream=None) -> None:
    """ASCII intro for humans; keep it away from stdout when the caller wants data."""
    out = stream if stream is not None else sys.stdout
    banner = BRAILLE_BANNER if _braille_banner_ok(out) else ASCII_BANNER
    for line in banner.strip("\n").splitlines():
        out.write(line.rstrip() + "\n")
    out.write("\n")
    out.flush()


# CLI --mode -> (job mode, convert mode)
EXTRACT_MODES = {
    "copy": ("copy", "none"),
    "remux": ("convert", "remux"),
    "transcode": ("convert", "transcode"),
    "packed": ("packed", "none"),
}

# CLI --type -> scan type
TYPE_ALIASES = {
    "video": "video",
    "scene": "scene",
    "web": "web",
    "app": "application",
    "unknown": "unknown",
}

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class UsageError(Exception):
    """Bad command-line input (exit code 2)."""


class StderrProgress:
    """Progress callback for the core job functions: everything goes to stderr."""

    def __init__(self) -> None:
        self._last_message = ""

    def __call__(self, frac: float = 0.0, message: str = "", line: str = "") -> None:
        if line:
            sys.stderr.write(str(line).rstrip() + "\n")
        elif message and message != self._last_message:
            pct = int(max(0.0, min(1.0, float(frac))) * 100)
            sys.stderr.write("[{:3d}%] {}\n".format(pct, message))
        self._last_message = str(message)
        sys.stderr.flush()


def _configure_stdio() -> None:
    """Force UTF-8 output so titles with non-ASCII characters never crash the CLI."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


def _print_json(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    sys.stdout.flush()


def _fail(code: int, message: str) -> int:
    sys.stderr.write("we-extract: {}\n".format(message))
    sys.stderr.flush()
    return code


def _emit_lines(lines: List[str]) -> None:
    for line in lines:
        sys.stdout.write(str(line) + "\n")
    sys.stdout.flush()


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _summary(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": item.get("id"),
        "title": item.get("title"),
        "type": item.get("type"),
        "workshopId": item.get("workshopId"),
        "path": item.get("path"),
        "recordCapable": bool(item.get("recordCapable")),
        "status": item.get("status"),
    }


def _cached_items() -> Dict[str, Dict[str, Any]]:
    """Wallpapers from the persistent scan cache, keyed by id."""
    items: Dict[str, Dict[str, Any]] = {}
    for entry in scanmod.load_scan_cache().values():
        if not isinstance(entry, dict):
            continue
        item = entry.get("item")
        if isinstance(item, dict) and item.get("id"):
            items[str(item["id"])] = item
    return items


def _validate_ids(raw_ids: List[str]) -> List[str]:
    ids: List[str] = []
    for raw in raw_ids:
        value = str(raw).strip()
        if not value:
            continue
        if value in (".", "..") or not ID_RE.match(value):
            raise UsageError("invalid wallpaper id: {!r} (expected letters, digits, '-' or '_')".format(raw))
        if value not in ids:
            ids.append(value)
    if not ids:
        raise UsageError("at least one wallpaper id is required")
    return ids


def _safe_output_dir(raw: str, items: List[Dict[str, Any]]) -> Path:
    """Resolve and validate the output directory (no '..', not inside a wallpaper)."""
    value = str(raw).strip()
    if not value:
        raise UsageError("output directory must not be empty")
    path = Path(value).expanduser()
    if any(part == ".." for part in path.parts):
        raise UsageError("output path must not contain '..'")
    try:
        resolved = path.resolve()
    except OSError:
        raise UsageError("invalid output path: {}".format(raw))
    if resolved.exists() and not resolved.is_dir():
        raise UsageError("output path is not a directory: {}".format(resolved))
    for item in items:
        try:
            source = Path(str(item.get("path", ""))).resolve()
        except OSError:
            continue
        if source == resolved or is_within(resolved, source):
            raise UsageError("output directory must not be inside a wallpaper folder")
    return resolved


def _verify_outputs(paths: List[str]) -> List[str]:
    missing: List[str] = []
    for raw in paths:
        target = Path(str(raw))
        try:
            if not target.is_file() or target.stat().st_size <= 0:
                missing.append(str(raw))
        except OSError:
            missing.append(str(raw))
    return missing


def _result_exit(produced: int, failed: int, missing: int = 0) -> int:
    if failed or missing:
        return EXIT_FAIL if produced == 0 else EXIT_NOTHING
    if produced == 0:
        return EXIT_NOTHING
    return EXIT_OK


def _load_config() -> Dict[str, Any]:
    """Load the shared config and bind it where the core job functions expect it."""
    cfg = cfgmod.load_config()
    cfgmod.CONFIG = cfg  # type: ignore[attr-defined]
    return cfg


# ---------------------------------------------------------------------------
# scan / list
# ---------------------------------------------------------------------------


def _cmd_scan(args: argparse.Namespace) -> int:
    cfg = _load_config()
    roots = [str(p) for p in (args.steam_path or cfg.get("steamPaths") or []) if str(p).strip()]
    if not roots:
        return _fail(EXIT_NOTHING, "no Steam sources configured; pass --steam-path PATH")
    progress = StderrProgress()
    try:
        found = scanmod.collect_wallpapers(roots, progress=progress)
    except JobCancelled:
        return _fail(EXIT_FAIL, "scan cancelled")

    counts: Dict[str, int] = {}
    for item in found.values():
        kind = str(item.get("type", "unknown"))
        counts[kind] = counts.get(kind, 0) + 1
    ordered = [found[k] for k in sorted(found, key=lambda k: (str(found[k].get("title", "")).lower(), k))]

    if args.json:
        _print_json({
            "scanned": len(found),
            "counts": counts,
            "wallpapers": [_summary(item) for item in ordered],
        })
    else:
        summary = ", ".join("{}: {}".format(k, v) for k, v in sorted(counts.items())) or "none"
        _emit_lines(["Scanned {} wallpapers ({})".format(len(found), summary)])
        _emit_lines(["{}  {:<11}  {}".format(item.get("id"), str(item.get("type")), item.get("title")) for item in ordered])

    if not found:
        return _fail(EXIT_NOTHING, "scan found no wallpapers under the given sources")
    return EXIT_OK


def _cmd_list(args: argparse.Namespace) -> int:
    items = _cached_items()
    if not items:
        return _fail(EXIT_NOTHING, "no scanned wallpapers; run 'we-extract scan' first")

    selected = list(items.values())
    if args.type:
        wanted = TYPE_ALIASES[args.type]
        selected = [item for item in selected if str(item.get("type")) == wanted]
    if args.search:
        needle = str(args.search).lower()
        selected = [
            item for item in selected
            if needle in " ".join(
                str(item.get(field, "")) for field in ("id", "title", "workshopId", "path")
            ).lower()
        ]
    selected.sort(key=lambda item: (str(item.get("title", "")).lower(), str(item.get("id", ""))))

    if args.json:
        _print_json({"items": [_summary(item) for item in selected]})
    else:
        _emit_lines([
            "{}  {:<11}  {}".format(item.get("id"), str(item.get("type")), item.get("title"))
            for item in selected
        ])
    if not selected:
        return _fail(EXIT_NOTHING, "no wallpapers matched the filter")
    return EXIT_OK


# ---------------------------------------------------------------------------
# extract / record
# ---------------------------------------------------------------------------


def _cmd_extract(args: argparse.Namespace) -> int:
    if args.all and args.ids:
        raise UsageError("pass either wallpaper ids or --all, not both")
    if not args.all and not args.ids:
        raise UsageError("pass one or more wallpaper ids, or --all")

    cfg = _load_config()
    items = _cached_items()
    if not items:
        return _fail(EXIT_NOTHING, "no scanned wallpapers; run 'we-extract scan' first")

    if args.all:
        ids = sorted(items)
    else:
        requested = _validate_ids(args.ids)
        unknown = [wid for wid in requested if wid not in items]
        if unknown:
            sys.stderr.write("we-extract: unknown wallpaper id(s): {}\n".format(", ".join(unknown)))
        ids = [wid for wid in requested if wid in items]
        if not ids:
            return _fail(EXIT_NOTHING, "none of the given ids are in the scan cache; run 'we-extract scan' first")

    selected = [items[wid] for wid in ids]
    output_dir = _safe_output_dir(args.output, selected)

    mode, convert = EXTRACT_MODES[args.mode]
    ffmpeg_path: Optional[str] = None
    if mode == "convert":
        info = cfgmod.detect_ffmpeg(cfg.get("ffmpegPath"))
        if not info.get("available"):
            return _fail(EXIT_MISSING_DEP, "ffmpeg is required for --mode {}; install ffmpeg or set ffmpegPath".format(args.mode))
        ffmpeg_path = str(info.get("path"))

    progress = StderrProgress()
    snapshot = {wid: items[wid] for wid in ids}
    try:
        result = extractmod.job_extract(
            progress,
            threading.Event(),
            ids,
            str(output_dir),
            mode,
            convert,
            bool(args.overwrite),
            bool(args.rename),
            bool(args.dedupe),
            snapshot,
            ffmpeg_path=ffmpeg_path,
        )
    except ValueError as exc:
        message = str(exc)
        if "ffmpeg is required" in message:
            return _fail(EXIT_MISSING_DEP, message)
        return _fail(EXIT_NOTHING, message)

    files = [str(p) for p in (result.get("files") or [])]
    missing = _verify_outputs(files)
    for path in missing:
        sys.stderr.write("we-extract: output missing or empty: {}\n".format(path))
    code = _result_exit(int(result.get("copied") or 0), int(result.get("failed") or 0), len(missing))

    if args.json:
        _print_json({
            "copied": int(result.get("copied") or 0),
            "skipped": int(result.get("skipped") or 0),
            "failed": int(result.get("failed") or 0),
            "outputDir": str(result.get("outputDir") or output_dir),
            "files": files,
            "missing": missing,
        })
    else:
        _emit_lines(files)
    return code


def _cmd_record(args: argparse.Namespace) -> int:
    cfg = _load_config()
    items = _cached_items()
    if not items:
        return _fail(EXIT_NOTHING, "no scanned wallpapers; run 'we-extract scan' first")

    requested = _validate_ids(args.ids)
    unknown = [wid for wid in requested if wid not in items]
    if unknown:
        sys.stderr.write("we-extract: unknown wallpaper id(s): {}\n".format(", ".join(unknown)))
    ids = [wid for wid in requested if wid in items]
    if not ids:
        return _fail(EXIT_NOTHING, "none of the given ids are in the scan cache; run 'we-extract scan' first")

    selected = [items[wid] for wid in ids]
    output_dir = _safe_output_dir(args.output, selected)

    chrome_path = args.chrome_path or (cfg.get("record") or {}).get("chromePath")
    chrome = cfgmod.detect_chrome(str(chrome_path) if chrome_path else None)
    if not chrome.get("available"):
        return _fail(EXIT_MISSING_DEP, "no Chromium-family browser found: {}".format(chrome.get("error") or "not found"))

    try:
        import we_capture  # type: ignore
    except Exception as exc:  # pragma: no cover - broken checkout
        return _fail(EXIT_FAIL, "we_capture module is unavailable: {}".format(exc))

    options = {
        "durationSec": args.duration,
        "fps": args.fps,
        "bitrateMbps": args.bitrate,
        "startDelaySec": args.start_delay,
        "chromePath": str(chrome.get("path")),
        "properties": None,
        "overwrite": False,
        "rename": True,
        "offlineMode": False,
    }
    snapshot = {wid: items[wid] for wid in ids}
    progress = StderrProgress()
    try:
        result = extractmod.job_record(
            progress, threading.Event(), ids, str(output_dir), options, snapshot, we_capture
        )
    except ValueError as exc:
        message = str(exc)
        # "None of the selected wallpapers can be recorded" = nothing to do (4);
        # "Recording failed for every selected wallpaper" = real failure (1).
        if "can be recorded" in message or "No wallpapers selected" in message:
            return _fail(EXIT_NOTHING, message)
        return _fail(EXIT_FAIL, message)

    outputs = [str(p) for p in (result.get("outputs") or [])]
    missing = _verify_outputs(outputs)
    for path in missing:
        sys.stderr.write("we-extract: output missing or empty: {}\n".format(path))
    failures = list(result.get("failed") or [])
    code = _result_exit(int(result.get("recorded") or 0), len(failures), len(missing))

    if args.json:
        _print_json({
            "recorded": int(result.get("recorded") or 0),
            "skipped": int(result.get("skipped") or 0),
            "failed": failures,
            "outputs": outputs,
            "missing": missing,
            "durationWarnings": list(result.get("durationWarnings") or []),
            "format": result.get("format", "webm"),
        })
    else:
        _emit_lines(outputs)
    return code


# ---------------------------------------------------------------------------
# config / doctor / serve
# ---------------------------------------------------------------------------


def _cfg_lookup(cfg: Dict[str, Any], key: str) -> Any:
    current: Any = cfg
    for part in key.split("."):
        if not isinstance(current, dict) or part not in current:
            return _MISSING
        current = current[part]
    return current


_MISSING = object()


def _parse_bool(raw: str) -> bool:
    value = str(raw).strip().lower()
    if value in ("true", "1", "yes", "on"):
        return True
    if value in ("false", "0", "no", "off"):
        return False
    raise UsageError("expected true/false, got {!r}".format(raw))


def _set_config_value(cfg: Dict[str, Any], key: str, raw: str) -> Any:
    if key == "outputDir":
        value = str(raw).strip()
        if not value:
            raise UsageError("outputDir must not be empty")
        path = Path(value).expanduser()
        if any(part == ".." for part in path.parts):
            raise UsageError("outputDir must not contain '..'")
        cfg["outputDir"] = str(path)
        return cfg["outputDir"]

    if key == "ffmpegPath":
        value = str(raw).strip()
        cfg["ffmpegPath"] = cfgmod.validate_tool_path("ffmpegPath", value) if value else None
        return cfg["ffmpegPath"]

    if key == "steamPaths":
        value = str(raw).strip()
        if value.startswith("["):
            try:
                paths = json.loads(value)
            except ValueError:
                raise UsageError("steamPaths must be a JSON array or a comma-separated list")
            if not isinstance(paths, list):
                raise UsageError("steamPaths must be a JSON array or a comma-separated list")
        else:
            paths = [part.strip() for part in value.split(",") if part.strip()]
        cleaned: List[str] = []
        for entry in paths:
            path = Path(str(entry)).expanduser()
            if not path.is_dir():
                raise UsageError("steam path is not a directory: {}".format(entry))
            cleaned.append(str(path))
        cfg["steamPaths"] = cleaned
        return cleaned

    if key.startswith("record."):
        field = key.split(".", 1)[1]
        record = dict(cfg.get("record") or {})
        if field in ("durationSec", "bitrateMbps", "startDelaySec"):
            try:
                record[field] = float(raw)
            except ValueError:
                raise UsageError("{} must be a number".format(key))
        elif field == "fps":
            try:
                record[field] = int(float(raw))
            except ValueError:
                raise UsageError("{} must be a whole number".format(key))
        elif field == "offlineMode":
            record[field] = _parse_bool(raw)
        elif field == "chromePath":
            value = str(raw).strip()
            record[field] = cfgmod.validate_tool_path("chromePath", value) if value else None
        else:
            raise UsageError("unknown config key: {}".format(key))
        cfg["record"] = cfgmod._normalize_record_settings(record)
        return cfg["record"].get(field)

    raise UsageError("unknown config key: {}".format(key))


def _cmd_config(args: argparse.Namespace) -> int:
    cfg = _load_config()
    if args.config_action == "get":
        key = args.key
        if not key:
            sys.stdout.write(json.dumps(cfg, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
            sys.stdout.flush()
            return EXIT_OK
        value = _cfg_lookup(cfg, key)
        if value is _MISSING:
            return _fail(EXIT_USAGE, "unknown config key: {}".format(key))
        sys.stdout.write(json.dumps(value, ensure_ascii=False) + "\n")
        sys.stdout.flush()
        return EXIT_OK
    if args.config_action == "set":
        try:
            value = _set_config_value(cfg, args.key, args.value)
        except ValueError as exc:
            raise UsageError(str(exc))
        cfgmod.save_config(cfg)
        sys.stdout.write(json.dumps(value, ensure_ascii=False) + "\n")
        sys.stdout.flush()
        return EXIT_OK
    raise UsageError("config expects 'get' or 'set'")


def _cmd_doctor(args: argparse.Namespace) -> int:
    cfg = _load_config()
    items = _cached_items()
    ffmpeg = cfg.get("ffmpeg") or {}
    chrome = (cfg.get("record") or {}).get("chrome") or {}
    report = {
        "version": VERSION,
        "python": platform.python_version(),
        "platform": sys.platform,
        "configPath": str(cfgmod.DEFAULT_CONFIG_FILE),
        "configExists": cfgmod.DEFAULT_CONFIG_FILE.is_file(),
        "outputDir": cfg.get("outputDir"),
        "steamPaths": list(cfg.get("steamPaths") or []),
        "ffmpeg": {
            "available": bool(ffmpeg.get("available")),
            "path": ffmpeg.get("path"),
            "version": ffmpeg.get("version"),
        },
        "chrome": {
            "available": bool(chrome.get("available")),
            "path": chrome.get("path"),
            "error": chrome.get("error"),
        },
        "scanCachePath": str(scanmod.cache_file_path()),
        "scanCacheWallpapers": len(items),
    }
    if args.json:
        _print_json(report)
        return EXIT_OK

    lines = [
        "WE-Extract {}".format(report["version"]),
        "Python {} ({})".format(report["python"], report["platform"]),
        "Config: {}{}".format(report["configPath"], "" if report["configExists"] else " (not created yet)"),
        "Output: {}".format(report["outputDir"]),
        "ffmpeg: {}".format(
            "{} ({})".format(report["ffmpeg"]["version"], report["ffmpeg"]["path"])
            if report["ffmpeg"]["available"] else "not found (copy and packed modes still work)"
        ),
        "Chrome/Edge/Brave: {}".format(
            report["chrome"]["path"] if report["chrome"]["available"] else report["chrome"]["error"] or "not found"
        ),
        "Steam libraries: {}{}".format(
            len(report["steamPaths"]),
            "" if not report["steamPaths"] else " -> " + "; ".join(report["steamPaths"]),
        ),
        "Scan cache: {} ({} wallpapers)".format(report["scanCachePath"], report["scanCacheWallpapers"]),
    ]
    _emit_lines(lines)
    return EXIT_OK


def _cmd_serve(args: argparse.Namespace) -> int:
    from we_extract_app.server import run_server

    log("Starting GUI server on port {} (browser: {})".format(args.port, "off" if args.no_browser else "on"))
    try:
        run_server(port=args.port, no_browser=args.no_browser, scan_on_startup=args.scan)
    except OSError as exc:
        return _fail(EXIT_FAIL, "could not start the server: {}".format(exc))
    return EXIT_OK


def _cmd_interactive(args: argparse.Namespace) -> int:
    """Human-facing prompt; kept apart from the scriptable subcommands (and --json)."""
    from we_cli_interactive import run_interactive

    return run_interactive()


def _can_run_interactive() -> bool:
    try:
        return sys.stdin is not None and sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, OSError, ValueError):
        return False


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="we-extract",
        description="Extract, convert and record videos from local Wallpaper Engine wallpapers.",
    )
    parser.add_argument("--version", action="version", version="we-extract {}".format(VERSION))
    parser.add_argument("-v", "--verbose", action="store_true", help="verbose logging on stderr")
    sub = parser.add_subparsers(dest="command", metavar="command")

    scan_parser = sub.add_parser("scan", help="scan Steam libraries and refresh the local cache")
    scan_parser.add_argument("--steam-path", action="append", metavar="PATH", default=None,
                             help="Steam library root (repeatable; defaults to configured paths)")
    scan_parser.add_argument("--json", action="store_true", help="print JSON on stdout")
    scan_parser.set_defaults(func=_cmd_scan)

    list_parser = sub.add_parser("list", help="list wallpapers from the last scan")
    list_parser.add_argument("--type", choices=sorted(TYPE_ALIASES), default=None,
                             help="filter by wallpaper type")
    list_parser.add_argument("--search", metavar="TEXT", default=None,
                             help="filter by title, id, workshop id or path")
    list_parser.add_argument("--json", action="store_true", help="print JSON on stdout")
    list_parser.set_defaults(func=_cmd_list)

    extract_parser = sub.add_parser("extract", help="extract videos from wallpapers")
    extract_parser.add_argument("ids", nargs="*", metavar="id", help="wallpaper id(s) from 'list'")
    extract_parser.add_argument("--all", action="store_true", help="extract every scanned wallpaper")
    extract_parser.add_argument("--mode", required=True, choices=sorted(EXTRACT_MODES),
                                help="copy (fastest/lossless), remux, transcode or packed")
    extract_parser.add_argument("-o", "--output", required=True, metavar="OUTDIR",
                                help="directory to write the videos into")
    file_group = extract_parser.add_mutually_exclusive_group()
    file_group.add_argument("--overwrite", action="store_true", help="replace existing files")
    file_group.add_argument("--dedupe", action="store_true", help="skip files with identical content")
    file_group.add_argument("--rename", action="store_true", help="prefix file names with the wallpaper title")
    extract_parser.add_argument("--json", action="store_true", help="print JSON on stdout")
    extract_parser.set_defaults(func=_cmd_extract)

    record_parser = sub.add_parser("record", help="record web wallpapers to WebM")
    record_parser.add_argument("ids", nargs="+", metavar="id", help="wallpaper id(s) from 'list'")
    record_parser.add_argument("-o", "--output", required=True, metavar="OUTDIR",
                               help="directory to write the WebM files into")
    record_parser.add_argument("--duration", type=float, default=15.0, metavar="S",
                               help="recording length in seconds (default: 15)")
    record_parser.add_argument("--fps", type=int, default=30, metavar="N",
                               help="frames per second (default: 30)")
    record_parser.add_argument("--bitrate", type=float, default=8.0, metavar="B",
                               help="video bitrate in Mbps (default: 8)")
    record_parser.add_argument("--start-delay", type=float, default=2.0, metavar="S",
                               help="seconds to wait after load before recording (default: 2)")
    record_parser.add_argument("--chrome-path", default=None, metavar="PATH",
                               help="Chrome/Chromium/Edge/Brave executable to use")
    record_parser.add_argument("--json", action="store_true", help="print JSON on stdout")
    record_parser.set_defaults(func=_cmd_record)

    config_parser = sub.add_parser("config", help="read or change the shared config file")
    config_sub = config_parser.add_subparsers(dest="config_action", metavar="action")
    config_get = config_sub.add_parser("get", help="print the whole config or one key")
    config_get.add_argument("key", nargs="?", default=None, metavar="key",
                            help="dotted key, e.g. outputDir or record.fps")
    config_get.set_defaults(func=_cmd_config)
    config_set = config_sub.add_parser("set", help="change one config key and save it")
    config_set.add_argument("key", metavar="key", help="dotted key, e.g. record.fps")
    config_set.add_argument("value", metavar="value", help="new value")
    config_set.set_defaults(func=_cmd_config)

    doctor_parser = sub.add_parser("doctor", help="report Python, ffmpeg, browser and Steam status")
    doctor_parser.add_argument("--json", action="store_true", help="print JSON on stdout")
    doctor_parser.set_defaults(func=_cmd_doctor)

    serve_parser = sub.add_parser("serve", help="start the local web GUI (same behaviour as we_extract.py)")
    serve_parser.add_argument("--port", type=int, default=PORT, metavar="N",
                              help="port to listen on (default: {})".format(PORT))
    serve_parser.add_argument("--no-browser", action="store_true", help="do not open a browser window")
    serve_parser.add_argument("--scan", action="store_true", help="start a scan job right after boot")
    serve_parser.add_argument("--debug", action="store_true", help="alias for --verbose")
    serve_parser.set_defaults(func=_cmd_serve)

    interactive_parser = sub.add_parser(
        "interactive",
        aliases=["repl", "menu"],
        help="interactive prompt for humans (numbers instead of ids, nothing to memorize)",
    )
    interactive_parser.set_defaults(func=_cmd_interactive)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    _configure_stdio()
    if argv is None:
        argv = sys.argv[1:]
    if any(arg in ("-h", "--help") for arg in argv):
        _print_banner(sys.stdout)
    parser = build_parser()
    args = parser.parse_args(argv)
    setup_logging(verbose=bool(getattr(args, "verbose", False) or getattr(args, "debug", False)))
    func = getattr(args, "func", None)
    if func is None:
        if _can_run_interactive():
            return _cmd_interactive(argparse.Namespace())
        _print_banner(sys.stderr)
        parser.print_help(sys.stderr)
        return EXIT_USAGE
    try:
        return int(func(args))
    except UsageError as exc:
        return _fail(EXIT_USAGE, str(exc))
    except KeyboardInterrupt:
        return EXIT_FAIL
    except BrokenPipeError:
        return EXIT_OK
    except Exception as exc:  # pragma: no cover - unexpected runtime failure
        if getattr(args, "verbose", False):
            import traceback

            traceback.print_exc()
        return _fail(EXIT_FAIL, str(exc) or exc.__class__.__name__)


if __name__ == "__main__":
    sys.exit(main())
