---
title: Config & Files
description: Key paths, config fields, and repository layout.
---

## Runtime config

Default config file: `~/.we_extract_config.json` (in the user home directory).

Important keys:

- `steamPaths` - Steam/library paths to scan.
- `outputDir` - default extraction/record output directory.
- `ffmpegPath` - ffmpeg executable path or command name.
- `record.durationSec` - record duration (default 15, clamped 1-3600).
- `record.fps` - record FPS (default 30, clamped 1-120).
- `record.bitrateMbps` - MediaRecorder bitrate in Mbps (default 8, clamped 0.1-200).
- `record.startDelaySec` - delay before capture starts (default 2, clamped 0-60).
- `record.offlineMode` - block remote hostnames in the capture browser (default false).
- `record.chromePath` / `record.chrome` - Chrome/Chromium/Edge/Brave path.

Config writes are atomic, the previous file is kept as `.bak`, and an unparsable file is preserved
as `.bad` before defaults are used.

## Scan cache

Scan results are cached in `~/.we_extract_scan_cache.json`, keyed by wallpaper folder path plus its
mtime/size signature. Unchanged folders are reused between scans; changing a wallpaper invalidates
only that entry.

## Repository layout

```text
.
|-- docs/                 # Astro Starlight docs site (source) + images/
|-- scripts/
|   |-- we_extract.py     # thin CLI entrypoint
|   |-- we_capture.py     # Chrome CDP record/capture implementation
|   `-- we_extract_app/   # server, API, scan, extract, jobs, config, packing
|-- web/                  # static frontend served by the Python backend
|   |-- app.js
|   |-- index.html
|   |-- styles.css
|   `-- assets/fonts/
|-- tests/                # stdlib unittest suite
|-- .github/workflows/    # CI matrix + tagged release build
|-- README.md
|-- CHANGELOG.md
|-- ROADMAP.md
|-- LICENSE
|-- run.bat
`-- run.sh
```

## Generated/local files

Ignored or local-only paths include:

- `__pycache__/`, `*.pyc`, `.ruff_cache/`
- `binaries/`, logs, `_rec_out/`
- `*.part` (atomic-write temp files), `build/`, `dist/`, `*.spec`
- `.we_extract_config.json` (+ `.bak` / `.bad`)
- `*.webm` generated recordings
- `docs/node_modules/`, `docs/.astro/`, `docs/dist/`
- `AUDIT.md` (local audit notes; never commit)
