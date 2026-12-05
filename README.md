# WE-Extract

Local Wallpaper Engine video extractor with a small web GUI.

WE-Extract scans your installed Wallpaper Engine wallpapers, shows what it can extract, and lets you copy, remux, transcode, or record supported content into normal video files. Everything runs on your machine: the Python backend serves a local page on `127.0.0.1`, reads your local wallpaper folders, and writes output only where you ask it to.

> Status: local developer/power-user tool. The UI and extraction pipeline work for common cases, but packed-scene extraction and browser-based recording are best-effort and have documented limits.

![WE-Extract preview](docs/images/preview.png)

## Quick start

Requirements: **Python 3.9+** (stdlib only, no `pip install`), plus Chrome/Chromium/Edge/Brave for Record mode and ffmpeg for remux/transcode.

```bash
git clone https://github.com/wh1skeyy/WE-Extract.git
cd WE-Extract
python scripts/we_extract.py
```

Windows and macOS/Linux also ship launchers: `run.bat` / `./run.sh`. The server binds `127.0.0.1:8751` and tries the next ports if that one is busy; the URL and access token are printed in the console. Optional flags: `--no-browser`, `--scan`, `--port <n>`, `--verbose`.

Then open the GUI, confirm the detected Steam library, click **Scan**, select wallpapers, and choose a mode.

## Command line

The same backend has a scriptable CLI. It is non-interactive, results go to stdout and progress to
stderr, so it works in scripts and agent pipelines.

```bash
python scripts/we_cli.py doctor                        # Python, ffmpeg, browser, Steam libraries
python scripts/we_cli.py scan --json                   # refresh the scan cache
python scripts/we_cli.py list --type video --json      # pick wallpaper ids
python scripts/we_cli.py extract <id> --mode copy -o "D:\Out"
python scripts/we_cli.py record <id> -o "D:\Out" --duration 20
python scripts/we_cli.py serve --no-browser --scan     # same GUI server as run.bat / run.sh
```

| Command | Purpose |
| --- | --- |
| `scan [--steam-path PATH ...] [--json]` | Scan Steam libraries into the local cache. |
| `list [--type video\|scene\|web\|app\|unknown] [--search TEXT] [--json]` | List scanned wallpapers. |
| `extract <id ...> \| --all --mode copy\|remux\|transcode\|packed -o OUTDIR [--overwrite\|--dedupe\|--rename]` | Extract videos. |
| `record <id ...> -o OUTDIR [--duration S] [--fps N] [--bitrate B] [--start-delay S] [--chrome-path PATH]` | Record web wallpapers to WebM. |
| `config get [key]` / `config set <key> <value>` | Read or change `~/.we_extract_config.json`. |
| `doctor [--json]` | Report environment and tool status. |
| `serve [--no-browser] [--scan] [--port N]` | Start the local GUI server. |

Exit codes: `0` success, `1` failure, `2` bad usage, `3` missing ffmpeg/Chrome, `4` nothing found
or partial failure. With `--json` stdout is a single JSON document on success; on failure stdout may
be empty, so check the exit code and read stderr. The CLI refuses `..` in output paths, refuses
output directories inside a wallpaper folder, and never writes into source folders.
`we-extract.bat` / `we-extract.sh` are thin wrappers next to `run.bat` / `run.sh`.

## Interactive mode

For a human at a keyboard there is a prompt that uses the same commands, so nothing above has to
be memorized. Run `we-extract` (or `python scripts/we_cli.py interactive`, alias `repl` / `menu`):

```text
we-extract> list video
   #  id             type         title
   1  6095583e952f38 video        Fake Clip
we-extract> extract 1 --mode copy -o "D:\Wallpapers\out"
```

`list` numbers replace ids, and missing values (mode, output folder, duration) are asked with the
shared config as the default. Available commands: `doctor`, `scan`, `list`, `extract`, `record`,
`config`, `serve`, `help`, `quit`. Running the wrapper with no arguments starts the prompt only when
stdin and stdout are a terminal; piped runs still print help and exit `2`, so scripts are unaffected.
Ctrl+C interrupts a prompt without leaving, Ctrl+D (Ctrl+Z on Windows) exits.

The non-interactive subcommands above stay the stable interface for tools: they never prompt, keep
stdout parseable (`--json`) and report through exit codes. Agents and scripts should call those, not
the interactive prompt.

## Use as an AI skill

`skills/we-extract/` contains a ready-to-use agent skill: `SKILL.md` (frontmatter plus workflow,
mode guide, exit codes, safety rules) and `reference.md` (full command reference). Copy that folder
into your agent's skills directory (for example `.claude/skills/we-extract/` for Claude Code style
agents, or wherever your tool loads skills from).

The workflow is doctor -> scan -> list -> extract/record -> verify the written files -> report the
paths. The skill expects shell access on the same machine as Wallpaper Engine and never prompts, so
an agent can run the whole flow with `--json`.

## Docs

| Page | What it covers |
| --- | --- |
| [Getting started](docs/guides/getting-started.md) | Prerequisites, install, first run. |
| [Usage](docs/guides/usage.md) | Copy, packed, convert and record modes; job behavior. |
| [Configuration](docs/reference/configuration.md) | Config file keys, scan cache, generated paths. |
| [Architecture](docs/reference/architecture.md) | Folder layout, backend modules, request flow. |
| [API](docs/reference/api.md) | Local HTTP endpoints and response shapes. |
| [Troubleshooting](docs/reference/troubleshooting.md) | Known limits and common failure modes. |

## What it does

- **Video wallpapers** - copy the source file, or remux/transcode it with ffmpeg.
- **Packed wallpapers** - best-effort extraction from `.pkg`, `.tex` and `.mpkg` assets.
- **Web wallpapers** - record the rendered canvas into a video-only WebM through Chrome. Application wallpapers run an `.exe` and cannot be captured.

The service is loopback-only with a per-launch token, `Host`/`Origin` checks, a strict CSP and security headers, so other local pages cannot drive it. See [Usage](docs/guides/usage.md) for details.

## Development

Edit `web/*` and refresh (no build step). Backend changes need a server restart.

```bash
python -m compileall -q scripts tests
python -m unittest discover -s tests -v
python -m ruff check scripts tests   # installed by CI; optional locally
node --check web/app.js
```

CI runs these on Windows/Ubuntu/macOS with Python 3.9, 3.10 and 3.12; a `v*` tag builds a PyInstaller Windows executable via the release workflow.

## Legal

WE-Extract is an interoperability tool for media you are allowed to access on your own machine. Wallpaper Engine and Workshop content remain subject to their own licenses and the Steam Subscriber Agreement; do not redistribute extracted or recorded content you do not have rights to. Extracted and recorded files are for personal use unless the wallpaper's own license says otherwise, and wallpapers remain the property of their creators. The project is not affiliated with or endorsed by Wallpaper Engine, Steam, Google, or Microsoft.

Known gaps and limits are documented in [Troubleshooting](docs/reference/troubleshooting.md). [MIT](LICENSE) © 2026 wh1skeyy.
