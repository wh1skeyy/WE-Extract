# WE-Extract

Local Wallpaper Engine video extractor with a small web GUI.

WE-Extract scans your installed Wallpaper Engine wallpapers, shows what it can extract, and lets you copy, remux, transcode, or record supported content into normal video files. Everything runs on your machine: the Python backend serves a local page on `127.0.0.1`, reads your local wallpaper folders, and writes output only where you ask it to.

> Status: local developer/power-user tool. The UI and extraction pipeline work for common cases, but packed-scene extraction and browser-based recording are best-effort and have documented limits below.

![WE-Extract preview](docs/images/preview.png)

![WE-Extract UI](docs/images/preview-ui.png)

---

## What It Does

| Wallpaper type | What you get | How |
|---|---|---|
| **Video** | The original video file (`.mp4`, `.webm`, `.mkv`, etc.) | **COPY** mode copies the file as-is. **REMUX** changes container without re-encoding (requires ffmpeg). **TRANSCODE** re-encodes to MP4/H.264 (requires ffmpeg). |
| **Scene / packed** | Extracted media from `.pkg` / `.tex` / `.mpkg` where possible | **PACKED** mode scans packed files for embedded video/media. This is best-effort; many scene wallpapers are sprite-sheet/particle assets, not a single extractable video. |
| **Web / Application** | A video-only `.webm` capture of the rendered wallpaper | **RECORD** mode opens the wallpaper in Chrome, captures the rendered canvas through MediaRecorder, and patches WebM duration/cues for seeking. No ffmpeg required, no audio. |

## Quick Start

### Requirements

- **Python 3.10+** (stdlib only; no `pip install` required).
- **A browser** to open the local GUI (any modern browser works for the UI).
- **Google Chrome / Chromium / Edge / Brave** for RECORD mode only. Set `WE_CHROME_PATH` if auto-detection fails.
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
python scripts/we_extract.py --scan          # also start a scan job for detected Steam sources
python scripts/we_extract.py --port 9000     # override the default port (8751)
python scripts/we_extract.py --verbose       # debug logging
```

The server binds `127.0.0.1:8751` and retries up to `127.0.0.1:8770` if ports are occupied. The GUI URL is printed in the console.

### Security model (1.1)

The local service is intentionally locked down even though it only listens on loopback:

- every `POST` and every `/api/*` request requires the per-launch token injected into the page (`X-WE-Token`); preview URLs may additionally use `?token=` for the `<video>`/`<img>` elements;
- `Host` and (when present) `Origin` must be `127.0.0.1:<port>` or `localhost:<port>`;
- responses carry a strict CSP (`script-src 'self'`), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`;
- API responses are `Cache-Control: no-store`; static/preview responses use private caching plus ETag/304 and byte ranges;
- JSON request bodies are capped at 2 MiB and must be JSON objects.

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
  ROADMAP.md               # known gaps / planned work
  CHANGELOG.md
  pyproject.toml           # metadata + ruff config (CI-only tool)
  .github/workflows/       # CI matrix + tagged release build
  scripts/
    we_extract.py          # thin CLI entrypoint
    we_capture.py          # Chrome CDP canvas recorder
    we_extract_app/
      shared.py            # constants, logging, paths, atomic IO, safe names
      pkgformat.py         # PKG/MPKG/TEX/LZ4 parsers
      config.py            # config load/save, Steam/ffmpeg/Chrome detection
      scan.py              # wallpaper discovery + classification
      jobs.py              # job manager, progress, cancellation
      state.py             # shared mutable runtime state
      extract.py           # extract/record/ffmpeg-install job workers
      capture_webm.py      # structural WebM duration/Cues patcher
      server.py            # HTTP server, API, static/preview serving
  web/
    index.html             # Static GUI shell
    app.js                 # Vanilla JS UI logic
    styles.css             # Design system / layout / components
    assets/fonts/          # Self-hosted JetBrains Mono woff2
  docs/                    # Astro/Starlight docs site (+ docs/images screenshots)
  tests/                   # stdlib unittest suite (no third-party deps)
  binaries/                # Optional local ffmpeg install target (gitignored)
  .we_extract_config.json  # Saved in user home (not in repo)
```

## Runtime Pipeline

### 1. Server startup

`we_extract.py` loads config from `~/.we_extract_config.json`, detects Steam libraries, probes ffmpeg and Chrome, starts a `ThreadingHTTPServer` on localhost, and optionally opens the browser.

### 2. Scan

`POST /api/scan` starts a background job. The scanner:

- resolves Workshop and/or local project containers under selected Steam paths;
- skips probing offline/remote drives so startup and scans cannot stall on disconnected libraries;
- reads each wallpaper folder's `project.json`/metadata via `os.scandir` (no symlink following);
- classifies type (`video`, `scene`, `web`, `application`, `unknown`) and keeps declared entry files inside the wallpaper folder;
- indexes files with kind/size and only keeps the metadata the UI needs (kind counts + preview/video indices);
- marks `recordCapable` for web/app entries with an HTML entry file;
- reuses `~/.we_extract_scan_cache.json` for folders whose path/mtime/size signature is unchanged;
- stores normalized items in memory (`WALLPAPERS`) and returns counts/progress through `GET /api/jobs/<id>`.

### 3. Extract

`POST /api/extract` starts a background job. For each selected wallpaper it:

- resolves the declared video (or packed candidates) and constrains paths to the wallpaper folder;
- applies dedupe (content hash only for size-colliding candidates), overwrite/rename rules;
- copies bytes directly, or calls ffmpeg for remux/transcode (cancelable, no fixed timeout, retries remux with AAC audio when needed);
- writes every output through a `.part` file and `os.replace`, so a cancelled or failed item never leaves a half-written result;
- streams packed entries one at a time and writes each blob immediately instead of loading the whole package;
- reports copied/skipped/failed counts and output files.

### 4. Record

`POST /api/record` starts a background job. `we_capture.py`:

- serves the wallpaper folder over a local static HTTP server with Range/ETag support;
- launches Chrome/Chromium/Edge/Brave with a remote debugging port and an isolated temp profile (retrying once with `--disable-gpu-sandbox` if the first launch fails);
- optionally blocks remote hostnames when offline mode is enabled;
- installs a hook that forces `preserveDrawingBuffer: true` on canvas contexts;
- navigates to the wallpaper entry HTML and checks for blank canvas/failed navigation before recording;
- relays the rendered canvas into a 2D capture canvas, records `captureStream()` via `MediaRecorder` as `video/webm;codecs=vp9`;
- patches the resulting WebM duration/cues structurally (ffmpeg remux when available, pure-Python EBML walk otherwise) and reports `durationPatched=false` without discarding a playable recording;
- always kills the full browser process tree and removes the temporary profile.

The recorded WebM is **video-only** and is a **render capture** of the running wallpaper, not a bit-exact asset export.

## HTTP API

All endpoints are localhost-only and require the per-launch token (`X-WE-Token`). POST bodies must be `application/json` objects (max 2 MiB) and same-origin.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/config` | Current config, ffmpeg/chrome detection. |
| `POST` | `/api/config` | Persist selected config fields. |
| `POST` | `/api/scan` | Start scan job. Body: `{paths, includeWorkshop, includeMyProjects, includePacked}` (1.1 also accepts `roots`/`includeLocal`). |
| `POST` | `/api/extract` | Start extraction job. Body: `{ids, outputDir, mode, convert, overwrite, rename, dedupe}`. |
| `POST` | `/api/record` | Start record job. Body: `{ids, outputDir, durationSec, fps, bitrateMbps, startDelaySec, overwrite, rename, chromePath, offlineMode}`. |
| `GET` | `/api/jobs/<id>` | Poll job state (`state`, `progress`, `message`, `log`, `result`, `error`); `?since=N` returns only newer log lines. |
| `POST` | `/api/jobs/<id>/cancel` | Request cancellation of a running job. |
| `GET` | `/api/wallpapers` | Current scanned wallpaper items (kind counts + indices, no full file list). |
| `GET` | `/api/preview/<wallpaperId>/<fileIndex>` | Serve preview image/video with Range support, ETag/304. |
| `POST` | `/api/browse` | Native folder picker (runs in a subprocess). |
| `POST` | `/api/ffmpeg/install` | ffmpeg install helper job (winget/PATH where available). |
| `POST` | `/api/open` | Open an allowed local folder in the OS file manager. |

Starting a second job of the same kind returns `409` with the active `jobId`.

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
    "offlineMode": false,
    "chromePath": "C:/Path/To/chrome.exe"
  }
}
```

Config writes are atomic and keep a `.bak` of the previous file; a corrupt config is preserved as `.bad` and defaults are used. Record limits are clamped to duration 1–3600 s, fps 1–120, bitrate 0.1–200 Mbps and start delay 0–60 s, with a note in the job log when clamping happens.

Environment variables:

- `WE_CHROME_PATH` — explicit Chrome/Chromium/Edge/Brave executable for record mode (a path chosen in the UI takes priority).

Scan results are cached in `~/.we_extract_scan_cache.json`, keyed by wallpaper folder, mtime, size and the packed-include flag, so unchanged folders are not re-indexed.

## If You Download This From GitHub

1. **Clone/download** the repository.
2. Make sure **Python 3.10+** is installed and available as `python`.
3. Run `python scripts/we_extract.py` (or `run.bat` on Windows, `./run.sh` on macOS/Linux).
4. Open the printed local URL if the browser does not open automatically.
5. Point the app at your Steam library / Wallpaper Engine folders and scan.
6. Optional: install ffmpeg and set its path if you want REMUX/TRANSCODE.
7. Optional: install Chrome/Edge/Chromium/Brave if you want RECORD mode.
8. Optional: tagged GitHub releases include a standalone Windows `.exe` built with PyInstaller (no Python install needed).

You do **not** need Node, npm, pnpm, a bundler, or Python packages. The frontend is static vanilla JS/CSS; the backend is stdlib Python.

## Known Limitations

- **Packed extraction is best-effort.** `.pkg`/`.tex`/scene assets often do not contain a single extractable video; sprite-sheet/particle scenes cannot be automatically turned into a normal video file.
- **Record mode is a capture, not an export.** It records the rendered canvas through Chrome. Visual fidelity depends on the wallpaper, GPU/browser behavior, and timing. Output is video-only WebM (no audio).
- **Record mode needs a Chrome-family browser.** Auto-detection covers Chrome, Chromium, Edge and Brave; use `WE_CHROME_PATH` when needed.
- **Recorded WebM metadata is repaired structurally.** Chrome's MediaRecorder writes an unknown-size Segment; the patcher converts it to a concrete size (in place, same VINT width) and then writes Duration/Cues. If the layout still cannot be repaired safely, the recording is kept, `durationPatched=false` is reported, and the job summary lists a duration warning.
- **Offline mode is opt-in.** It blocks remote hostnames in the capture browser, but wallpapers that need remote assets may render blank.
- **ffmpeg auto-install is best-effort.** Winget on Windows; on macOS/Linux install ffmpeg with your package manager and configure the path.
- **No authentication/multi-user model.** This is a local single-user tool intended for `127.0.0.1`; the per-launch token and host checks protect against other local pages, not against a hostile local user.
- **Large libraries can take time to scan.** Scans run in a background job and cache unchanged folders, but very large Workshop libraries still involve many filesystem reads.

## Legal / Acceptable Use

WE-Extract is an interoperability tool for media you are allowed to access on your own machine. Wallpaper Engine and Workshop content remain subject to their own licenses and the Steam Subscriber Agreement; do not redistribute extracted or recorded content you do not have rights to. Extracted files are for personal/local use. The project is not affiliated with or endorsed by Wallpaper Engine, Steam, Google, or Microsoft.

Remaining planned work and known gaps live in [ROADMAP.md](ROADMAP.md).

## Development Notes

- Keep dependencies stdlib-only unless there is a strong reason not to.
- The frontend has no build step; edit `web/*` and refresh.
- The backend is the `we_extract_app` package behind a thin `scripts/we_extract.py` entrypoint; restart it after changes.
- Run the test suite (stdlib `unittest`, no third-party installs):

```bash
python -m compileall -q scripts tests
python -m unittest discover -s tests -v
```

- Run the linter used by CI (optional locally):

```bash
python -m pip install ruff
python -m ruff check scripts tests
```

- CI (`.github/workflows/ci.yml`) runs the compile check, the unittest suite, ruff and `node --check web/app.js` on Windows/Ubuntu/macOS with Python 3.10 and 3.12. Pushing a `v*` tag triggers `.github/workflows/release.yml`, which builds a PyInstaller Windows executable and attaches a zip to the GitHub release.

## License

[MIT](LICENSE) © 2026 wh1skeyy.
