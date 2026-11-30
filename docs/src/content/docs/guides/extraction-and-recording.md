---
title: Extraction & Recording
description: How copy, packed, convert, and record modes behave.
---

## Scan and classification

Scanning looks for Wallpaper Engine `project.json` files in configured source folders. Each detected wallpaper gets an internal hashed id (from its path) and is classified by available files/type.

Common types in the UI/API include:

- `video` - direct video files detected.
- `scene` / `application` / other types - may be record-capable depending on project files.
- `unknown` - detected but not confidently extractable by copy/packed heuristics.

## Extract modes

### Copy

Copies detected source video files to the output directory. This is the safest path when a wallpaper already contains normal video files.

### Packed

Attempts best-effort extraction from packed Wallpaper Engine assets (`.pkg`, `.tex`, `.mpkg`). This can work for some wallpapers, but it is not guaranteed for every packed format/layout.

### Convert

Uses ffmpeg when configured/available:

- **Remux** - changes container without re-encoding when possible.
- **Transcode** - re-encodes video (useful for compatibility, slower).

ffmpeg auto-install is Windows-only and currently has no checksum/signature verification in the app flow.

## Record mode

Record mode is for wallpapers that need browser capture rather than direct file copy.

- Requires Chrome/Chromium.
- Runs headed Chrome with an isolated temporary profile.
- Hooks canvas context creation to force `preserveDrawingBuffer: true` where needed.
- Captures canvas/video output through a MediaRecorder pipeline.
- Writes **video-only WebM** (no audio).
- Patches WebM duration/Cues/SeekHead metadata after recording.

Defaults (from config/UI): 15s duration, 30fps, 8 Mbps, 2s start delay.

## Job behavior

Extract/scan/record/install operations run as jobs. The frontend polls job status and displays logs/progress. Jobs use the `state` field in API responses.

## Safety notes

- The backend is intended for local use on `127.0.0.1`.
- Preview/file routes include path containment checks.
- API POST routes validate JSON content type, reject cross-origin `Origin`, and cap body size.
- Do not expose the server publicly without reviewing security assumptions.
