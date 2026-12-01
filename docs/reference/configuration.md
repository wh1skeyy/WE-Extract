---
title: Configuration
description: Config file, keys, scan cache, and generated paths.
order: 3
---

## Runtime config

Default config file: `~/.we_extract_config.json` (in the user home directory).

| Key | Default | Purpose |
| --- | --- | --- |
| `steamPaths` | detected Steam libraries | Steam/library paths to scan. |
| `outputDir` | - | Default extraction/record output directory. Empty means "next to each source" where supported. |
| `ffmpegPath` | detected | ffmpeg executable path or command name. |
| `record.durationSec` | `15` | Record duration, clamped to 1-3600. |
| `record.fps` | `30` | Record FPS, clamped to 1-120. |
| `record.bitrateMbps` | `8` | MediaRecorder bitrate in Mbps, clamped to 0.1-200. |
| `record.startDelaySec` | `2` | Delay before capture starts, clamped to 0-60. |
| `record.offlineMode` | `false` | Blocks remote hostnames in the capture browser. |
| `record.chromePath` | detected | Chrome/Chromium/Edge/Brave path. |
| `record.chrome` | - | Detected browser info (read-only, filled at runtime). |

Environment variable: `WE_CHROME_PATH` overrides browser detection; a path chosen in the UI or saved
as `record.chromePath` takes priority.

Config writes are atomic, the previous file is kept as `.bak`, and an unparsable file is preserved
as `.bad` before defaults are used.

## Scan cache

Scan results are cached in `~/.we_extract_scan_cache.json`, keyed by wallpaper folder path plus its
mtime/size signature. Unchanged folders are reused between scans; changing a wallpaper invalidates
only that entry.

## Generated/local files

Ignored or local-only paths include:

- `__pycache__/`, `*.pyc`, `.ruff_cache/`
- `binaries/`, logs, `_rec_out/`
- `*.part` (atomic-write temp files), `build/`, `dist/`, `*.spec`
- `.we_extract_config.json` (+ `.bak` / `.bad`)
- `*.webm` generated recordings
- `AUDIT.md` (local audit notes; never commit)
