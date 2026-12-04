---
name: we-extract
description: Extract, convert or record videos from Wallpaper Engine wallpapers installed on this machine, using the local WE-Extract CLI (stdlib Python, offline).
---

# WE-Extract

## When to use

Use this skill when the user wants to save, convert or record a video from a Wallpaper Engine
wallpaper that is already installed on their own machine: a video wallpaper to MP4, a packed scene
to a playable file, or a web wallpaper to a WebM.

Do not use it to download Workshop items, to work on wallpapers that are not installed locally, or
to redistribute content the user has no rights to.

## Preconditions

- Run on the same machine as Wallpaper Engine, with the Steam library visible.
- Shell access to the WE-Extract checkout; all commands go through `python scripts/we_cli.py`
  (or the `we-extract` / `we-extract.bat` wrappers).
- Python 3.9+ with no extra packages.
- `doctor` first: confirm Steam libraries were detected and that ffmpeg (remux/transcode) and a
  Chromium-family browser (record) are available.
- Never prompt the user from inside the tool: pass every value as a flag.
- Do not start `interactive` (alias `repl` / `menu`): it is a human prompt that blocks on stdin.
  Use the subcommands below, which are the machine interface (stdout results, `--json` for parsing,
  exit codes for status).

## Workflow

1. `python scripts/we_cli.py doctor --json` - check `steamPaths`, `ffmpeg.available`,
   `chrome.available`.
2. `python scripts/we_cli.py scan --json` - refresh the local scan cache. Read `scanned` and
   `counts`.
3. `python scripts/we_cli.py list --json` - optionally narrow with `--type` or `--search`; collect
   the `id` values to work on.
4. Pick a mode from the mode guide below.
5. Run `extract <id> --mode <mode> -o <outdir>` or `record <id> -o <outdir>`. Add `--json` when
   you need to parse the result.
6. Verify the run: exit code 0, every path printed on stdout exists and is non-empty, and in JSON
   output `missing` is `[]`.
7. Report the written file paths (absolute) to the user.

## Mode guide

| Situation | Mode |
| --- | --- |
| Video wallpaper, fastest and lossless | `--mode copy` |
| Only the container needs to change (e.g. MKV to MP4) | `--mode remux` |
| Target must be MP4/H.264 for players or editing | `--mode transcode` |
| Scene wallpaper with `.pkg`/`.tex`/`.mpkg` assets | `--mode packed` (best effort) |
| Web wallpaper that must become a video | `record` (video-only `.webm`, no audio, not bit-exact) |

`copy` keeps the original bytes. `remux` and `transcode` need ffmpeg; `packed` is best-effort and
may extract nothing. `record` works only for web wallpapers with an HTML entry - application
wallpapers run an `.exe` and cannot be captured.

## Exit codes

| Code | Meaning | What to do |
| --- | --- | --- |
| 0 | Success | Report the paths; done. |
| 1 | Failure | Read stderr, report the error, do not retry blindly. |
| 2 | Bad usage | Fix the command (flags, ids, paths); nothing was written. |
| 3 | Missing dependency | ffmpeg needed for remux/transcode, or a browser for record. Tell the user what to install and offer `copy`/`packed` instead when possible. |
| 4 | Nothing found / partial failure | Scan first, check the id/type filter, or report which items failed. |

## Known limitations

- Packed (`.pkg`/`.tex`/`.mpkg`) extraction is best-effort; unusual layouts may not produce a
  playable video.
- Sprite-sheet scenes cannot be turned into one video automatically.
- Record output is video-only WebM (no audio) and not bit-exact; a duration warning means seeking
  may be imprecise.
- Copy uses the source file as-is; there is no quality improvement in any mode.
- Disconnected or network drives are skipped during Steam detection.

## Safety

- Never delete or modify the original wallpaper folders. Extraction reads sources and writes only
  under the `-o` directory.
- Ask before `--overwrite`: it replaces files in the output directory.
- The CLI itself refuses `..` in output paths and refuses output directories inside a wallpaper.
- Wallpapers belong to their creators. Extracted or recorded files are for the user's personal use
  unless the wallpaper's license says otherwise; do not redistribute them.

Longer command reference, JSON shapes and config keys: see `reference.md` next to this file.
