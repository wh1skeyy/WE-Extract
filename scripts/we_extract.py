#!/usr/bin/env python3
"""WE-Extract — local Wallpaper Engine video extractor and recorder (entrypoint)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Ensure package import works when run as a script.
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from we_extract_app.shared import PORT, VERSION, setup_logging, log  # noqa: E402
from we_extract_app import config as cfgmod  # noqa: E402
from we_extract_app.state import CONFIG, STATE_LOCK  # noqa: E402
from we_extract_app.server import run_server  # noqa: E402


def main() -> None:
    verbose = "--verbose" in sys.argv or "--debug" in sys.argv
    setup_logging(verbose=verbose)
    cfg = cfgmod.load_config()
    with STATE_LOCK:
        CONFIG.clear()
        CONFIG.update(cfg)
        cfgmod.CONFIG = CONFIG  # keep module alias consistent

    log(f"WE-Extract v{VERSION}")
    log(f"Steam sources detected: {len(CONFIG.get('steamPaths', []))}")
    for p in CONFIG.get("steamPaths", []):
        log(f"  • {p}")
    ff = CONFIG.get("ffmpeg") or {}
    log(f"ffmpeg: {ff.get('version') or 'not found'}")
    chrome = (CONFIG.get("record") or {}).get("chrome") or {}
    log(f"Chrome/Edge/Brave (record): {chrome.get('path') or chrome.get('error') or 'not found'}")
    log(f"Output: {CONFIG.get('outputDir')}")

    no_browser = "--no-browser" in sys.argv
    # Kept for backward compatibility with 1.0 launchers/scripts: starts a scan
    # job for the detected Steam sources right after the server boots.
    scan_on_startup = "--scan" in sys.argv
    port = PORT
    # Allow optional --port
    for i, a in enumerate(sys.argv):
        if a == "--port" and i + 1 < len(sys.argv):
            try:
                port = int(sys.argv[i + 1])
            except ValueError:
                pass
    run_server(port=port, no_browser=no_browser, scan_on_startup=scan_on_startup)


if __name__ == "__main__":
    main()
