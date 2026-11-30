---
title: API Reference
description: Local HTTP API endpoints exposed by scripts/we_extract.py.
---

The backend serves the UI and API from the same local origin (`127.0.0.1`, default port `8751`, retries through `8762`).

## GET

| Endpoint | Purpose |
| --- | --- |
| `/api/config` | Returns current config. |
| `/api/wallpapers` | Returns scanned wallpapers (`{items: [...]}`). |
| `/api/jobs/<id>` | Returns job state/log/progress. Field is `state`, not `status`. |
| `/api/preview/<wallpaperId>/<fileIndex>` | Serves preview files with path checks and Range support. |

## POST

All POST endpoints expect `Content-Type: application/json`, reject cross-origin `Origin`, and cap request body size at 2 MiB.

| Endpoint | Body (key fields) | Purpose |
| --- | --- | --- |
| `/api/config` | `steamPaths`, `outputDir`, `ffmpegPath`, `record` | Updates saved config. |
| `/api/scan` | `paths`, `includeWorkshop`, `includeMyProjects`, `includePacked` | Starts scan job. |
| `/api/extract` | `ids`, `outputDir`, `mode`, `convert`, `overwrite`, `rename`, `dedupe` | Starts extract job. `mode`: `copy`, `packed`, `convert`. |
| `/api/record` | `ids`, `outputDir`, `durationSec`, `fps`, `bitrateMbps`, `startDelaySec`, `overwrite`, `rename`, `chromePath` | Starts record job. |
| `/api/ffmpeg/install` | none | Windows-only ffmpeg install job. |
| `/api/open` | `path` | Opens an allowed local path. |
| `/api/browse` | `mode` | Native folder picker; may block while dialog is open. |

## Job response shape

Jobs are returned by id from `/api/jobs/<id>` and include a `state` field. The frontend polls jobs after starting scan/extract/record/install operations.
