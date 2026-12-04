# WE-Extract CLI reference

Long-form reference for the `we-extract` skill. The command is
`python scripts/we_cli.py` from the repository root (or `we-extract` /
`we-extract.bat` on PATH). Every command is non-interactive; results go to stdout,
progress and diagnostics to stderr.

## Setup

- Requirements: Python 3.9+, no packages. ffmpeg is only needed for `remux`/`transcode`;
  Chrome/Chromium/Edge/Brave is only needed for `record`.
- Config file: `~/.we_extract_config.json`, shared with the GUI. Scan cache:
  `~/.we_extract_scan_cache.json`.
- The GUI (`python scripts/we_extract.py`, `run.bat`, `run.sh`) is unchanged and keeps working.

## doctor

```bash
python scripts/we_cli.py doctor
python scripts/we_cli.py doctor --json
```

Reports Python version and platform, the config path and whether it exists, the output directory,
detected Steam libraries, ffmpeg (path and version), the Chromium-family browser, and how many
wallpapers are in the scan cache. Exit code is always 0; this command exists to diagnose, not to
gate.

JSON shape:

```json
{
  "version": "1.1.0",
  "python": "3.12.4",
  "platform": "win32",
  "configPath": "C:\\Users\\me\\.we_extract_config.json",
  "configExists": true,
  "outputDir": "C:\\Users\\me\\Desktop\\Wallpaper Engine Videos",
  "steamPaths": ["E:\\SteamLibrary"],
  "ffmpeg": {"available": true, "path": "...", "version": "..."},
  "chrome": {"available": true, "path": "...", "error": null},
  "scanCachePath": "C:\\Users\\me\\.we_extract_scan_cache.json",
  "scanCacheWallpapers": 95
}
```

## scan

```bash
python scripts/we_cli.py scan
python scripts/we_cli.py scan --steam-path "E:\\SteamLibrary" --json
```

Scans the configured Steam libraries (or the given `--steam-path` roots) and refreshes the scan
cache. `--steam-path` is repeatable. Text output is one line per wallpaper; `--json` prints:

```json
{
  "scanned": 95,
  "counts": {"scene": 51, "video": 40, "web": 4},
  "wallpapers": [{"id": "6015504d54061c", "title": "...", "type": "scene", "workshopId": "123",
                  "path": "E:\\...", "recordCapable": false, "status": "ready"}]
}
```

Exit code 0 when something was found, 4 when the scan found nothing.

## list

```bash
python scripts/we_cli.py list
python scripts/we_cli.py list --type video
python scripts/we_cli.py list --type web --search neon --json
```

Reads the scan cache (run `scan` first). `--type` accepts `video`, `scene`, `web`, `app`
(`application`) and `unknown`. `--search` matches title, id, workshop id or path, case-insensitive.
Text output lines are `id<TAB>type<TAB>title`. `--json` prints `{"items": [...]}` with the same
fields as `scan`. Exit code 4 when the cache is empty or nothing matched.

## extract

```bash
python scripts/we_cli.py extract <id> [<id> ...] --mode copy    -o "D:\\Out"
python scripts/we_cli.py extract --all               --mode packed  -o "D:\\Out" --json
python scripts/we_cli.py extract <id>                --mode remux   -o "D:\\Out" --overwrite
```

| Flag | Meaning |
| --- | --- |
| ids / `--all` | Wallpaper ids from `list`, or every cached wallpaper. Never both. |
| `--mode` | `copy`, `remux`, `transcode` or `packed` (required). |
| `-o`, `--output` | Output directory (required). Created if missing. |
| `--overwrite` | Replace files that already exist. |
| `--dedupe` | Skip files whose content already exists (SHA-256). |
| `--rename` | Prefix output names with the wallpaper title. |
| `--json` | Print one JSON document on stdout. |

`--overwrite`, `--dedupe` and `--rename` are mutually exclusive. Text output is one written path per
line. JSON output:

```json
{"copied": 1, "skipped": 0, "failed": 0, "outputDir": "D:\\Out",
 "files": ["D:\\Out\\clip.mp4"], "missing": []}
```

`missing` lists outputs that were expected but absent or empty after the run. Exit codes: 0 all
copied; 1 failure; 2 bad usage; 3 ffmpeg missing for remux/transcode; 4 nothing found or partial
failure.

Mode details:

- `copy` writes the source video bytes unchanged (fastest, lossless). No ffmpeg needed.
- `remux` runs ffmpeg with `-c copy`; the container changes, the streams do not. Needs ffmpeg.
- `transcode` runs ffmpeg to H.264 (`libx264`, CRF 18, `yuv420p`, AAC 192k, faststart). Slowest.
- `packed` parses `.pkg`/`.tex`/`.mpkg` assets and writes anything video-like it finds. Best effort.

## record

```bash
python scripts/we_cli.py record <id> -o "D:\\Out" --duration 20 --fps 60
python scripts/we_cli.py record <id> -o "D:\\Out" --bitrate 12 --start-delay 3 --chrome-path "C:\\...\\chrome.exe" --json
```

Records web wallpapers only (`recordCapable` in `list`). Output is a video-only `.webm` (no audio,
not bit-exact). Flags: `--duration` seconds (default 15), `--fps` (30), `--bitrate` Mbps (8),
`--start-delay` seconds before recording starts (2), `--chrome-path`. Needs a Chromium-family
browser; without one the command exits 3 before writing anything.

JSON output:

```json
{"recorded": 1, "skipped": 0, "failed": [], "outputs": ["D:\\Out\\Title.webm"],
 "missing": [], "durationWarnings": [], "format": "webm"}
```

`durationWarnings` names recordings whose WebM duration could not be patched; they still play but
seeking may be imprecise. Exit codes match `extract`.

## config

```bash
python scripts/we_cli.py config get
python scripts/we_cli.py config get record.fps
python scripts/we_cli.py config set outputDir "D:\\Wallpapers"
python scripts/we_cli.py config set record.fps 60
python scripts/we_cli.py config set steamPaths '["E:\\SteamLibrary"]'
python scripts/we_cli.py config set ffmpegPath "C:\\ffmpeg\\bin\\ffmpeg.exe"
```

`config get` with no key prints the effective config as JSON; with a dotted key it prints that value
as JSON. Writable keys: `outputDir`, `ffmpegPath`, `steamPaths`, `record.durationSec`, `record.fps`,
`record.bitrateMbps`, `record.startDelaySec`, `record.offlineMode`, `record.chromePath`. Saves go to
the shared `~/.we_extract_config.json` (a `.bak` of the previous file is kept). Invalid keys or
values exit 2. `ffmpegPath`/`chromePath` must point at a known executable name; an empty value
clears the override.

## serve

```bash
python scripts/we_cli.py serve
python scripts/we_cli.py serve --no-browser --scan --port 8751
```

Starts the unchanged local web GUI (`127.0.0.1`, tries the next ports if busy, prints the URL and
token). Flags mirror the old entrypoint: `--port`, `--no-browser`, `--scan`, `--debug`. This is the
same code the GUI launchers use; `serve` is the only long-running command.

## interactive (humans only)

```bash
python scripts/we_cli.py interactive     # aliases: repl, menu
```

A prompt for a person at a keyboard: `list` numbers replace ids and missing values are asked.
Commands: `doctor`, `scan`, `list`, `extract`, `record`, `config`, `serve`, `help`, `quit`. Running
the wrapper with no arguments opens it only when stdin/stdout are a terminal; piped runs still print
help and exit `2`. It never prints `--json`, so agents should keep using the subcommands above.

## Exit codes and stderr

- 0 success, 1 failure, 2 bad usage, 3 missing dependency (ffmpeg or browser), 4 nothing
  found/partial failure.
- stdout contains only results, so `--json` output is always a single valid JSON document; on a
  failure stdout may be empty, so check the exit code and read stderr first.
- stderr contains progress lines (`[ 45%] Recording ...`), warnings and errors.
- The tool never prompts and never touches the network.

## Path safety

- Wallpaper ids must match `[A-Za-z0-9_-]+`; anything that looks like a path is rejected (exit 2).
- The output directory must not contain `..` and must not be inside a source wallpaper folder.
- Sources are opened read-only; the tool never writes into a wallpaper folder.
