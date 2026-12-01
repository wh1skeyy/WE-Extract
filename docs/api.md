---
title: API
description: Local HTTP endpoints exposed by the Python server.
order: 5
---

The backend serves the UI and API from the same local origin (`127.0.0.1`, default port `8751`, retries forward if occupied).

## Authentication

Every `POST` and every `/api/*` request must send the per-launch token in the `X-WE-Token` header.
The token is injected into the served page as `<meta name="we-token">` and used by `app.js`.

`GET`/`HEAD` requests for preview media may instead pass `?token=<token>` so `<video>` and `<img>` elements work.
The server also validates `Host` (and `Origin` when present) against `127.0.0.1:<port>` / `localhost:<port>`.

## GET

| Endpoint | Purpose |
| --- | --- |
| `/api/config` | Returns current config, ffmpeg and browser detection. Fields are available both at the top level and under a `config` object. |
| `/api/wallpapers` | Returns scanned wallpapers (`{items: [...]}`); items carry `fileCounts` and preview/video indices, not the full file list. |
| `/api/jobs/<id>` | Returns job state/log/progress. Field is `state`, not `status`. Use `?since=N` for only newer log lines. |
| `/api/preview/<wallpaperId>/<fileIndex>` | Serves preview files with path containment, byte ranges, ETag/304 and `Accept-Ranges`. |

## POST

All POST endpoints expect `Content-Type: application/json`, reject disallowed `Origin`, and cap request bodies at 2 MiB.

| Endpoint | Body (key fields) | Purpose |
| --- | --- | --- |
| `/api/config` | `steamPaths`, `outputDir`, `ffmpegPath`, `record` | Updates saved config; tool paths are validated. |
| `/api/scan` | `paths`, `includeWorkshop`, `includeMyProjects`, `includePacked` (also accepts `roots`/`includeLocal`) | Starts scan job. |
| `/api/extract` | `ids`, `outputDir`, `mode`, `convert`, `overwrite`, `rename`, `dedupe` | Starts extract job. `mode`: `copy`, `packed`, `convert`. |
| `/api/record` | `ids`, `outputDir`, `durationSec`, `fps`, `bitrateMbps`, `startDelaySec`, `overwrite`, `rename`, `chromePath`, `offlineMode` | Starts record job. |
| `/api/jobs/<id>/cancel` | none | Requests cancellation of a running job. |
| `/api/ffmpeg/install` | none | ffmpeg install helper job (winget/PATH where available). |
| `/api/open` | `path` | Opens an allowed local path in the file manager. |
| `/api/browse` | `initialDir`/`path` | Native folder picker; runs in a subprocess so the server thread is not blocked. |

## Job response shape

Jobs are returned by id from `/api/jobs/<id>` and include `state` (`running`, `done`, `error`, `cancelled`),
`progress`, `message`, `log`, `logSeq`, `logStart`, `result`, `error` and `cancelRequested`.
Starting a second job of the same kind returns `409` with the active `jobId`.

Record job results include `durationWarnings` (file names whose WebM duration index could not be patched)
in addition to `recorded`, `failed`, `skipped` and `outputs`.
