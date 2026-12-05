---
title: Troubleshooting
description: Known limits and common failure modes.
order: 8
---

These are limits and failure modes that are visible in the code and the README; they are not guesses.

## Record mode

- **Record output is video-only WebM** (no audio) and is not a bit-exact copy of the source.
- **No browser detected**: Record mode needs Chrome/Chromium/Edge/Brave. Install one, or set
  `WE_CHROME_PATH` / `record.chromePath` to an executable path.
- **Recording stays blank**: the capture retries once with `--disable-gpu` when the first attempt
  produces no data. If it still fails, the wallpaper likely never draws into the recorded canvas.
- **Duration warning**: recordings that keep an unknown-size Segment are still written and play, but
  the job result lists them under `durationWarnings`; seeking may be imprecise.

## Extraction

- **ffmpeg missing**: copy and packed extraction still work; remux/transcode and `/api/ffmpeg/install`
  need ffmpeg on PATH or a configured `ffmpegPath`. The install helper is best-effort (winget/PATH).
- **Packed extraction fails**: packed support is best-effort. Unusual `.pkg`/`.tex`/`.mpkg` layouts
  may not yield a playable video.
- **Sprite-sheet scenes**: a scene built from sprite sheets cannot be turned into a single video
  automatically; use Record mode or extract its assets manually.

## Scanning

- **No wallpapers found**: check that the configured path is a Steam library or a Wallpaper Engine
  `myprojects` folder; disconnected or remote drives are skipped during detection.
- **Results are stale**: the scan cache is keyed by folder mtime/size. Touching a wallpaper or
  clearing `~/.we_extract_scan_cache.json` forces a full rescan.

## Server

- **Port busy**: the server tries the next ports from `8751` upward; the console prints the URL and
  token actually used.
- **401/403 in the browser**: the page needs the token from the printed URL (or `<meta name="we-token">`);
  requests from other hosts are rejected.
- **Config reset**: an unparsable `~/.we_extract_config.json` is kept as `.bad` and defaults are used.
