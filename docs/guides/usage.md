---
title: Usage
description: How copy, packed, convert, and record modes behave.
order: 2
---

## Scan and classification

The modes below apply to the GUI and the CLI alike. For subcommands, flags, the `--json` contract,
exit codes and the interactive prompt, see [Command line](cli.md).

Scanning looks for Wallpaper Engine `project.json` files in configured source folders. Each detected wallpaper gets an internal hashed id (from its path) and is classified by available files/type.

Common types in the UI/API include:

- `video` - direct video files detected (the declared video file is used).
- `scene` / `application` / other types - may be record-capable depending on project files.
- `unknown` - detected but not confidently extractable by copy/packed heuristics.

Scan results are cached in `~/.we_extract_scan_cache.json`; folders whose mtime/size did not change are
reused, so repeat scans are much faster. Disconnected/remote drives are skipped during detection instead
of blocking startup.

## Extract modes

### Copy

Copies detected source video files to the output directory. This is the safest path when a wallpaper already contains normal video files.

### Packed

Attempts best-effort extraction from packed Wallpaper Engine assets (`.pkg`, `.tex`, `.mpkg`). This can work for some wallpapers, but it is not guaranteed for every packed format/layout. Packages are memory-mapped and entries are streamed one at a time, so large scenes do not require loading the whole file into memory.

### Convert

Uses ffmpeg when configured/available:

- **Remux** - changes container without re-encoding when possible (falls back to AAC audio if a stream cannot be copied).
- **Transcode** - re-encodes video (useful for compatibility, slower).

Every output is written to a `.part` file and atomically renamed, and ffmpeg runs are cancelable with no
fixed timeout. ffmpeg auto-install is best-effort (winget/PATH) and has no checksum verification.

## Record mode

Record mode is for wallpapers that need browser capture rather than direct file copy.

- Requires Chrome/Chromium/Edge/Brave.
- Runs headless Chrome with an isolated temporary profile, retrying with `--disable-gpu-sandbox` if the first launch fails.
- Optionally blocks remote hostnames when **offline mode** is enabled.
- Hooks canvas context creation to force `preserveDrawingBuffer: true` where needed.
- Checks for a blank canvas / failed navigation before recording.
- Captures canvas output through a MediaRecorder pipeline.
- Writes **video-only WebM** (no audio).
- Patches WebM duration/cues structurally after recording (ffmpeg remux when available,
  pure-Python EBML otherwise), including normalizing MediaRecorder's unknown-size Segment.

Defaults (from config/UI): 15s duration, 30fps, 8 Mbps, 2s start delay.
Limits are clamped to 1-3600s, 1-120fps, 0.1-200 Mbps and 0-60s; clamping is reported in the job log.

If the recorder returns no data at all, the capture is retried once with `--disable-gpu`
(software compositing); some Windows/headless GPU stacks never deliver canvas frames.

If the layout still cannot be repaired safely, the recording is kept and the job summary lists it
under a duration warning; playback still works but seeking may be imprecise.

## Job behavior

Extract/scan/record/install operations run as jobs. The frontend polls job status, streams logs, and
can cancel a job from the progress dialog. Only one job of each kind can run at a time (`409` otherwise),
and finished jobs are pruned after 25 entries. Polling uses `?since=N` so only new log lines are sent.

## Safety notes

- The backend is intended for local use on `127.0.0.1`.
- Every POST and `/api/*` request requires the per-launch token; `Host`/`Origin` are validated.
- Preview/file routes include path containment checks and serve byte ranges with ETag/304.
- API POST routes require JSON objects, cap bodies at 2 MiB and set security headers/CSP.
- Do not expose the server publicly without reviewing security assumptions.
