---
title: Architecture
description: Folder layout, main modules, and request flow.
order: 4
---

## Repository layout

```text
.
|-- docs/                 # this documentation (plain markdown) + images/
|-- scripts/
|   |-- we_extract.py     # GUI entrypoint (run.bat / run.sh)
|   |-- we_cli.py         # scriptable command line interface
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

## Backend modules

`scripts/we_extract_app/` holds the runtime:

- `shared.py` - version, paths, range parsing, path containment, atomic writes, logging.
- `pkgformat.py` - Wallpaper Engine package parsing (`.pkg`, `.tex`, `.mpkg`, embedded MP4/LZ4).
- `config.py` - config load/save, ffmpeg and browser detection, record clamping.
- `scan.py` - library discovery, per-wallpaper classification, scan cache.
- `jobs.py` - background job manager with logs, progress, cancellation and pruning.
- `state.py` - shared globals (`CONFIG`, `WALLPAPERS`, `JOBS`).
- `extract.py` - copy/packed/convert/record jobs and the ffmpeg install helper.
- `server.py` - HTTP server, static files, API routes, preview ranges, security headers.
- `capture_webm.py` - WebM EBML reading and duration/cues patching.

`scripts/we_capture.py` drives Chrome over CDP to record a wallpaper page into video-only WebM.
`scripts/we_cli.py` drives the same modules without the server: `scan`, `list`, `extract`,
`record`, `config`, `doctor` and `serve` are thin argparse wrappers over `scan.collect_wallpapers`
and the `extract.job_*` functions. `scripts/we_cli_interactive.py` adds the human-facing prompt
(`interactive`, aliases `repl` / `menu`) which calls those same command functions.

## Request flow

1. `python scripts/we_extract.py` starts `server.run_server`, which loads config and binds a loopback port.
2. The browser loads the static UI from `web/`; the page gets a per-launch token in `<meta name="we-token">`.
3. The UI calls the JSON API with that token; long work starts a background job and the UI polls `/api/jobs/<id>`.
4. Jobs read wallpapers through `scan.py`/`pkgformat.py`, write through `extract.py` (atomic `.part` + rename), and previews are served by `/api/preview/...`.

`web/app.js` is the only frontend script; it has no build step.
