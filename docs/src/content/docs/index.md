---
title: WE-Extract
description: Local Wallpaper Engine video extractor with a small web GUI.
---

WE-Extract scans local Wallpaper Engine sources, extracts or converts video wallpapers, and can record browser-based scene wallpapers into video-only WebM files.

![WE-Extract preview](../../assets/preview.png)

## What it does

- **Local scan** - Finds Wallpaper Engine projects from configured Steam library, workshop, and custom folders. Repeat scans reuse a per-folder cache.
- **Copy and convert** - Copies direct video files, extracts supported packed assets, and optionally remuxes or transcodes with ffmpeg.
- **Record mode** - Records browser-based scene wallpapers through a local Chrome capture flow, with optional offline mode.
- **Local-only security** - Loopback binding, per-launch token, host/origin checks, CSP and security headers.
- **No build-step UI** - The app UI is plain static files served by the local Python server.

## Quick links

- [Getting started](./guides/getting-started/)
- [Extraction and recording](./guides/extraction-and-recording/)
- [API reference](./reference/api/)
- [Config and files](./reference/config-and-files/)
- [GitHub repository](https://github.com/wh1skeyy/WE-Extract)

## Current limits

- Record output is **video-only WebM** (no audio) and is not bit-exact source capture.
- Packed extraction is best-effort; unsupported or unusual package layouts may not extract cleanly.
- Sprite-sheet scenes cannot be turned into a single video automatically.
- Chrome/Chromium/Edge/Brave is required for Record mode (`WE_CHROME_PATH` can override detection).
- ffmpeg is only required for remux/transcode.
- Recordings with an unknown-size Segment keep their video but may report a duration-index warning.
