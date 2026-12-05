---
title: Command line
description: Scriptable subcommands, JSON output, exit codes, and the interactive prompt.
order: 3
---

`scripts/we_cli.py` drives the same backend as the GUI without opening a browser. Results go to
stdout, progress and errors go to stderr, and nothing ever prompts, so it works in scripts and agent
pipelines. `we-extract.bat` (Windows) and `we-extract.sh` (bash) are thin wrappers next to the GUI
launchers.

```bash
python scripts/we_cli.py doctor                        # Python, ffmpeg, browser, Steam libraries
python scripts/we_cli.py scan --json                   # refresh the scan cache
python scripts/we_cli.py list --type video --json      # pick wallpaper ids
python scripts/we_cli.py extract <id> --mode copy -o "D:\Out"
python scripts/we_cli.py record <id> -o "D:\Out" --duration 20
python scripts/we_cli.py serve --no-browser --scan     # same GUI server as run.bat / run.sh
```

`python scripts/we_cli.py --help` lists the subcommands and the intro banner.

![CLI help with the intro banner](../images/cli-intro.png)

## Subcommands

| Command | Flags | Purpose |
| --- | --- | --- |
| `scan` | `--steam-path PATH` (repeatable), `--json` | Scan Steam libraries into the local cache. |
| `list` | `--type {app,scene,unknown,video,web}`, `--search TEXT`, `--json` | List scanned wallpapers and their ids. |
| `extract` | `id ...` or `--all`, `--mode {copy,remux,transcode,packed}`, `-o/--output OUTDIR`, `--overwrite` or `--dedupe` or `--rename`, `--json` | Extract videos. |
| `record` | `id ...`, `-o/--output OUTDIR`, `--duration S`, `--fps N`, `--bitrate B`, `--start-delay S`, `--chrome-path PATH`, `--json` | Record web wallpapers to WebM. |
| `config` | `get [key]`, `set <key> <value>` | Read or change `~/.we_extract_config.json`. |
| `doctor` | `--json` | Report Python, ffmpeg, browser and Steam status. |
| `serve` | `--port N`, `--no-browser`, `--scan`, `--debug` | Start the local GUI server (long-running). |
| `interactive` | none (aliases `repl`, `menu`) | Prompt for humans, see below. |

`record` only accepts wallpapers that can run in a browser; application wallpapers and plain video
files are reported as not recordable.

## Output and exit codes

With `--json`, stdout is a single JSON document on success. On failure stdout may be empty, so check
the exit code and read stderr; stderr lines start with `we-extract:` for usage and tool errors.

| Code | Meaning |
| --- | --- |
| 0 | Success. |
| 1 | A job failed or nothing was written. |
| 2 | Bad usage (bad id, unknown flag, unsafe path). |
| 3 | ffmpeg or Chrome is missing for the requested mode. |
| 4 | Nothing found or partial success. |

The CLI refuses `..` in output paths, refuses output directories inside a wallpaper folder, and never
writes into source folders.

## Interactive prompt

Run `we-extract` with no arguments (or `python scripts/we_cli.py interactive`) to get a prompt for a
human at a keyboard. The wrapper starts it only when stdin and stdout are a terminal; piped runs still
print help and exit `2`, so scripts are unaffected.

```text
we-extract> list --type video
   #  id             type         title
   1  6095583e952f38 video        Fake Clip
we-extract> extract 1 --mode copy -o "D:\Wallpapers\out"
```

`list` numbers replace ids, and selection accepts numbers, ranges (`2-5`), ids, or `all`. Missing
values are asked with the shared config as the default: mode menu, output folder, recording length,
and overwrite versus keeping a numbered copy. Commands: `doctor`, `scan`, `list`, `extract`, `record`,
`config`, `serve`, `help`, `quit`. Ctrl+C interrupts a prompt without leaving; Ctrl+D (Ctrl+Z on
Windows) exits.

The subcommands stay the stable machine interface: they never prompt, keep `--json` parseable and
report through exit codes. Agents should call those, not the interactive prompt; the
[AI skill](../../skills/we-extract/SKILL.md) packages that workflow.
