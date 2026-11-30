# WE-Extract

Local Wallpaper Engine video extractor with a small web GUI.

WE-Extract scans your installed Wallpaper Engine wallpapers, shows what it can extract, and lets you copy, remux, transcode, or record supported content into normal video files. Everything runs on your machine: the Python backend serves a local page on `127.0.0.1`, reads your local wallpaper folders, and writes output only where you ask it to.

> Status: local developer/power-user tool. The UI and extraction pipeline work for common cases, but packed-scene extraction and browser-based recording are best-effort and have documented limits below.

![WE-Extract preview](web/assets/preview.png)

![WE-Extract UI](web/assets/preview-ui.png)

---

## What It Does

| Wallpaper type | What you get | How |
|---|---|---|
| **Video** | The original video file (`.mp4`, `.webm`, `.mkv`, etc.) | **COPY** mode copies the file as-is. **REMUX** changes container without re-encoding (requires ffmpeg). **TRANSCODE** re-encodes to MP4/H.264 (requires ffmpeg). |
| **Scene / packed** | Extracted media from `.pkg` / `.tex` / `.mpkg` where possible | **PACKED** mode scans packed files for embedded video/media. This is best-effort; many scene wallpapers are sprite-sheet/particle assets, not a single extractable video. |
| **Web / Application** | A video-only `.webm` capture of the rendered wallpaper | **RECORD** mode opens the wallpaper in Chrome, captures the rendered canvas through MediaRecorder, and patches WebM duration/cues for seeking. No ffmpeg required, no audio. |

## Quick Start

### Requirements

- **Python 3.9+** (stdlib only; no `pip install` required).
- **A browser** to open the local GUI (any modern browser works for the UI).
- **Google Chrome / Chromium / Edge** for RECORD mode only. Set `WE_CHROME_PATH` if auto-detection fails.
- **ffmpeg** only for REMUX/TRANSCODE. COPY, PACKED extraction, and RECORD do not need ffmpeg.

### Run

Windows:

```bat
run.bat
```

macOS/Linux:

```bash
./run.sh
```

Or directly:

```bash
python scripts/we_extract.py
```

Optional flags:

```bash
python scripts/we_extract.py --no-browser   # start server without opening a tab
python scripts/we_extract.py --scan          # auto-scan default Steam sources on startup
```

The server binds `127.0.0.1:8751` and retries up to `127.0.0.1:8762` if ports are occupied. The GUI URL is printed in the console.

## How To Use The GUI

1. **Sources** — Confirm detected Steam library paths. Add custom library/project folders with BROWSE or by pasting a path.
2. **Scan** — Press **SCAN WALLPAPERS**. The app reads `project.json`/metadata and classifies wallpapers.
3. **Select** — Filter by type, search, sort, and select rows. **SELECT VISIBLE** selects the current filtered view (it replaces the selection so counts match what will be processed).
4. **Output** — Choose an output directory. Leave empty to write next to the source video when copying.
5. **Extract** — Pick a mode:
   - **COPY**: copy original video files.
   - **REMUX**: ffmpeg container remux, no re-encode.
   - **TRANSCODE**: ffmpeg H.264/AAC MP4.
   - **PACKED**: best-effort extraction from `.pkg`/`.tex`/`.mpkg`.
6. **Record** — For record-capable web/application wallpapers, configure duration/fps/bitrate/start delay, then **RECORD SELECTED**. Output is a video-only `.webm`.

## Project Structure

```text
WE-Extract/
  run.bat                  # Windows launcher
  run.sh                   # macOS/Linux launcher
  README.md
  scripts/
    we_extract.py          # HTTP server, scan/extract/jobs/config/static API
    we_capture.py          # Chrome CDP canvas recorder + WebM duration patch
  web/
    index.html             # Static GUI shell
    app.js                 # Vanilla JS UI logic
    styles.css             # Design system / layout / components
    assets/fonts/          # Self-hosted JetBrains Mono woff2
  binaries/                # Optional local ffmpeg install target (gitignored)
  .we_extract_config.json  # Saved in user home (not in repo)
```

## Runtime Pipeline

### 1. Server startup

`we_extract.py` loads config from `~/.we_extract_config.json`, detects Steam libraries, probes ffmpeg and Chrome, starts a `ThreadingHTTPServer` on localhost, and optionally opens the browser.

### 2. Scan

`POST /api/scan` starts a background job. The scanner:

- resolves Workshop and/or local project containers under selected Steam paths;
- reads each wallpaper folder's `project.json`/metadata;
- classifies type (`video`, `scene`, `web`, `application`, `unknown`);
- indexes files with kind/size;
- marks `recordCapable` for web/app entries with an HTML entry file;
- stores normalized items in memory (`WALLPAPERS`) and returns counts/progress through `GET /api/jobs/<id>`.

### 3. Extract

`POST /api/extract` starts a background job. For each selected wallpaper it:

- resolves selected video files or packed candidates;
- applies dedupe/overwrite/rename rules;
- copies bytes directly, or calls ffmpeg for remux/transcode;
- writes outputs under the chosen output directory;
- reports copied/skipped/failed counts and output files.

### 4. Record

`POST /api/record` starts a background job. `we_capture.py`:

- serves the wallpaper folder over a local static HTTP server with Range support;
- launches Chrome with a remote debugging port and an isolated temp profile;
- installs a hook that forces `preserveDrawingBuffer: true` on canvas contexts;
- navigates to the wallpaper entry HTML;
- auto-engages common intro overlays when possible;
- relays the rendered canvas into a 2D capture canvas, records `captureStream()` via `MediaRecorder` as `video/webm;codecs=vp9`;
- patches the resulting WebM with Duration, Cues, and a leading SeekHead for seekability.

The recorded WebM is **video-only** and is a **render capture** of the running wallpaper, not a bit-exact asset export.

## HTTP API

All endpoints are localhost-only. POST bodies must be `application/json` and same-origin.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/config` | Current config, ffmpeg/chrome detection. |
| `POST` | `/api/config` | Persist selected config fields. |
| `POST` | `/api/scan` | Start scan job. Body: `{paths, includeWorkshop, includeMyProjects, includePacked}`. |
| `POST` | `/api/extract` | Start extraction job. Body: `{ids, outputDir, mode, convert, overwrite, rename, dedupe}`. |
| `POST` | `/api/record` | Start record job. Body: `{ids, outputDir, durationSec, fps, bitrateMbps, startDelaySec, overwrite, rename, chromePath}`. |
| `GET` | `/api/jobs/<id>` | Poll job state (`state`, `progress`, `message`, `log`, `result`, `error`). |
| `GET` | `/api/wallpapers` | Current scanned wallpaper items. |
| `GET` | `/api/preview/<wallpaperId>/<fileIndex>` | Serve preview image/video with Range support. |
| `POST` | `/api/browse` | Native folder picker (tkinter). |
| `POST` | `/api/ffmpeg/install` | Windows-only ffmpeg download/install job. |
| `POST` | `/api/open` | Open an allowed local folder in the OS file manager. |

## Configuration

Saved at `~/.we_extract_config.json`:

```json
{
  "steamPaths": ["E:/SteamLibrary"],
  "outputDir": "C:/Users/you/Desktop/Wallpaper Engine Videos",
  "ffmpegPath": "C:/path/to/ffmpeg.exe",
  "record": {
    "durationSec": 15,
    "fps": 30,
    "bitrateMbps": 8,
    "startDelaySec": 2,
    "chromePath": "C:/Path/To/chrome.exe"
  }
}
```

Environment variables:

- `WE_CHROME_PATH` — explicit Chrome/Chromium/Edge executable for record mode.

## If You Download This From GitHub

1. **Clone/download** the repository.
2. Make sure **Python 3.9+** is installed and available as `python`.
3. Run `python scripts/we_extract.py` (or `run.bat` on Windows, `./run.sh` on macOS/Linux).
4. Open the printed local URL if the browser does not open automatically.
5. Point the app at your Steam library / Wallpaper Engine folders and scan.
6. Optional: install ffmpeg and set its path if you want REMUX/TRANSCODE.
7. Optional: install Chrome/Edge/Chromium if you want RECORD mode.

You do **not** need Node, npm, pnpm, a bundler, or Python packages. The frontend is static vanilla JS/CSS; the backend is stdlib Python.

## Known Limitations

- **Packed extraction is best-effort.** `.pkg`/`.tex`/scene assets often do not contain a single extractable video; sprite-sheet/particle scenes cannot be automatically turned into a normal video file.
- **Record mode is a capture, not an export.** It records the rendered canvas through Chrome. Visual fidelity depends on the wallpaper, GPU/browser behavior, and timing. Output is video-only WebM (no audio).
- **Record mode needs Chrome-family browser.** Auto-detection covers common install locations; use `WE_CHROME_PATH` when needed.
- **ffmpeg auto-install is Windows-only.** On macOS/Linux, install ffmpeg through your package manager and configure the path.
- **No authentication/multi-user model.** This is a local single-user tool intended for `127.0.0.1`.
- **Large libraries can take time to scan.** Scans run in a background job and report progress, but very large Workshop libraries still involve many filesystem reads.
- **Preview serving is local and intentionally simple.** It supports Range requests, but it is not a hardened media server.

## Review Findings / Recommended Next Fixes

The following issues were identified during a full review. Some core safety/UX fixes have been applied in this pass; items below are the remaining recommended work.

### High priority

- **Streaming/static preview memory**: `serve_preview` now bounds no-Range reads and streams Range responses, but static assets are still read fully into memory. For large local assets, switch static serving to chunked file streaming.
- **CSRF/origin hardening depth**: POSTs now require `application/json` and same-origin `Origin` when present. For defense-in-depth, add an explicit CSRF token and reject missing-Origin browser requests where appropriate.
- **Job lifecycle**: finished jobs are pruned, but active job cancellation and richer job ownership/expiry policies would improve long-running sessions.
- **Capture hardening**: `we_capture.py` should add a no-Segment guard in `patch_webm_duration`, structural EBML parsing (instead of byte-pattern assumptions), CDP receive fragmentation handling, and stronger Chrome process cleanup.
- **Record verification**: fail recording when content is blank or `drawnFrames < 2` after warmup, and surface that clearly in the UI.

### Medium priority

- **Frontend accessibility**: add full keyboard focus styling audit across all controls, ensure modal focus traps cover dynamic content changes, and improve live-region announcements for job state transitions.
- **Grid rendering performance**: `renderResults()` rebuilds the whole grid; for large libraries, use incremental rendering/windowing.
- **Selection model clarity**: "Select visible" now replaces selection; consider adding "Add visible" / "Invert visible" explicitly.
- **Output overwrite UX**: add a clear confirmation/summary before overwriting existing files.
- **Config validation/UI**: expose validation errors inline and add a visible "Save output path" affordance.

### Low priority / cleanup

- Remove generated artifacts from source distributions (`__pycache__`, logs, sample recordings, screenshots).
- Add automated tests for scan classification, range parsing, config normalization, and WebM patching.
- Consider packaging (PyInstaller/zipapp) for non-technical users.

## Development Notes

- Keep dependencies stdlib-only unless there is a strong reason not to.
- The frontend has no build step; edit `web/*` and refresh.
- The backend is plain Python; restart `scripts/we_extract.py` after changes.
- Before committing, at minimum run:

```bash
python -m py_compile scripts/we_extract.py scripts/we_capture.py
```

## License

[MIT](LICENSE) © 2026 wh1skeyy.
