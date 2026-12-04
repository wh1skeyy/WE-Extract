---
title: Getting started
description: Prerequisites, install, and first local run.
order: 1
---

## Prerequisites

- **Python 3.9+** (stdlib only; no `pip install` step).
- **Steam + Wallpaper Engine** installed locally, with wallpapers available in your Steam library.
- **Chrome/Chromium/Edge/Brave** only if you plan to use Record mode.
- **ffmpeg** only if you plan to remux or transcode.

## Download

Clone the repository:

```bash
git clone https://github.com/wh1skeyy/WE-Extract.git
cd WE-Extract
```

There is no package install step. The backend and UI use Python stdlib and static files in `web/`.
Tagged GitHub releases also ship a standalone Windows `.exe` built with PyInstaller.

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

By default the server binds to `127.0.0.1` and tries ports `8751` onward if the default is busy.
Useful flags: `--no-browser`, `--scan`, `--port <n>`, `--verbose`.

The same actions are available headless through `python scripts/we_cli.py` (or `we-extract` /
`we-extract.bat`): `doctor`, `scan`, `list`, `extract`, `record`, `config` and `serve`. See the
README's command line section for the full list.

For typing commands in a terminal, run `we-extract` with no arguments (or
`python scripts/we_cli.py interactive`). The prompt shows a numbered `list`, so `extract 1 3` works
without ids, and it asks for the mode and output folder with the shared config as the default.

## First scan

1. Open the local GUI.
2. Confirm or add Steam/workshop/custom source paths.
3. Click **Scan**.
4. Select wallpapers and choose Extract or Record.

![WE-Extract UI](../images/preview-ui.png)

## Configuration

WE-Extract stores local config at `~/.we_extract_config.json` in your home directory. See
[Configuration](../reference/configuration.md) for every key, and
[Troubleshooting](../reference/troubleshooting.md) if a run fails.

## Local security

The server is loopback-only and protected by a per-launch token, a `Host`/`Origin` allowlist, a strict
CSP and security headers. Keep the console-printed URL to yourself; it contains the token used by the page.
