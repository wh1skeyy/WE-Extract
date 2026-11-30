---
title: Getting Started
description: Install prerequisites and run WE-Extract locally.
---

## Prerequisites

- **Python 3.9+** (the project currently runs on stdlib-only Python; README states 3.9+ conservatively).
- **Steam + Wallpaper Engine** installed locally, with wallpapers available in your Steam library.
- **Chrome/Chromium** only if you plan to use Record mode.
- **ffmpeg** only if you plan to remux or transcode.

## Download

Clone the repository:

```bash
git clone https://github.com/wh1skeyy/WE-Extract.git
cd WE-Extract
```

There is no package install step. The backend and UI use Python stdlib and static files in `web/`.

## Run

Windows:

```bat
run.bat
```

macOS/Linux:

```bash
./run.sh
```

Or run directly:

```bash
python scripts/we_extract.py
```

By default the server binds to `127.0.0.1` and tries ports `8751`-`8762`. Use `--no-browser` to avoid opening a browser automatically.

## First scan

1. Open the local GUI.
2. Confirm or add Steam/workshop/custom source paths.
3. Click **Scan**.
4. Select wallpapers and choose Extract or Record.

![WE-Extract UI](../../../assets/preview-ui.png)

## Configuration

WE-Extract stores local config at `~/.we_extract_config.json` by default. The config includes Steam paths, output directory, ffmpeg path, and record defaults.

Environment variables:

- `WE_EXTRACT_CONFIG` - override config file path.
- `WE_CHROME_PATH` - override Chrome/Chromium path for Record mode.
