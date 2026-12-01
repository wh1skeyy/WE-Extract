# WE-Extract

Local Wallpaper Engine video extractor with a small web GUI.

WE-Extract scans your installed Wallpaper Engine wallpapers, shows what it can extract, and lets you copy, remux, transcode, or record supported content into normal video files. Everything runs on your machine: the Python backend serves a local page on `127.0.0.1`, reads your local wallpaper folders, and writes output only where you ask it to.

> Status: local developer/power-user tool. The UI and extraction pipeline work for common cases, but packed-scene extraction and browser-based recording are best-effort and have documented limits.

![WE-Extract preview](docs/images/preview.png)

## Quick start

Requirements: **Python 3.10+** (stdlib only, no `pip install`), plus Chrome/Chromium/Edge/Brave for Record mode and ffmpeg for remux/transcode.

```bash
git clone https://github.com/wh1skeyy/WE-Extract.git
cd WE-Extract
python scripts/we_extract.py
```

Windows and macOS/Linux also ship launchers: `run.bat` / `./run.sh`. The server binds `127.0.0.1:8751` and tries the next ports if that one is busy; the URL and access token are printed in the console. Optional flags: `--no-browser`, `--scan`, `--port <n>`, `--verbose`.

Then open the GUI, confirm the detected Steam library, click **Scan**, select wallpapers, and choose a mode.

## Docs

| Page | What it covers |
| --- | --- |
| [Getting started](docs/guides/getting-started.md) | Prerequisites, install, first run. |
| [Usage](docs/guides/usage.md) | Copy, packed, convert and record modes; job behavior. |
| [Configuration](docs/reference/configuration.md) | Config file keys, scan cache, generated paths. |
| [Architecture](docs/reference/architecture.md) | Folder layout, backend modules, request flow. |
| [API](docs/reference/api.md) | Local HTTP endpoints and response shapes. |
| [Troubleshooting](docs/reference/troubleshooting.md) | Known limits and common failure modes. |

## What it does

- **Video wallpapers** - copy the source file, or remux/transcode it with ffmpeg.
- **Packed wallpapers** - best-effort extraction from `.pkg`, `.tex` and `.mpkg` assets.
- **Web/application wallpapers** - record the rendered canvas into a video-only WebM through Chrome.

The service is loopback-only with a per-launch token, `Host`/`Origin` checks, a strict CSP and security headers, so other local pages cannot drive it. See [Usage](docs/guides/usage.md) for details.

## Development

Edit `web/*` and refresh (no build step). Backend changes need a server restart.

```bash
python -m compileall -q scripts tests
python -m unittest discover -s tests -v
python -m ruff check scripts tests   # installed by CI; optional locally
node --check web/app.js
```

CI runs these on Windows/Ubuntu/macOS with Python 3.10 and 3.12; a `v*` tag builds a PyInstaller Windows executable via the release workflow.

## Legal

WE-Extract is an interoperability tool for media you are allowed to access on your own machine. Wallpaper Engine and Workshop content remain subject to their own licenses and the Steam Subscriber Agreement; do not redistribute extracted or recorded content you do not have rights to. The project is not affiliated with or endorsed by Wallpaper Engine, Steam, Google, or Microsoft.

Remaining planned work and known gaps live in [ROADMAP.md](ROADMAP.md). [MIT](LICENSE) © 2026 wh1skeyy.
