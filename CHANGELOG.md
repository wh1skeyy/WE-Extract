# Changelog

All notable changes to WE-Extract are documented here. The format is loosely based on
[Keep a Changelog](https://keepachangelog.com/), and the project aims to follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `scripts/we_cli.py`: scriptable CLI with `scan`, `list`, `extract`, `record`, `config`, `doctor`
  and `serve`; results on stdout, progress on stderr, `--json` output and exit codes 0-4.
- `we-extract.bat` / `we-extract.sh` wrappers next to the GUI launchers.
- Interactive prompt (`interactive`, aliases `repl` / `menu`): numbered `list`, selection by
  number/range/id/`all`, and prompts for mode, output folder, recording length and overwrite that
  default to the shared config. The wrapper with no arguments opens it on a terminal and keeps the
  help-and-exit-2 behaviour when piped.
- Intro banner in the CLI: Braille logo plus the project wordmark, printed for `--help` and the
  interactive prompt, never with `--json`.
- `skills/we-extract/` agent skill (`SKILL.md` plus `reference.md`) for tool and agent use.
- CLI, extract temp-file and record-mapping tests; the suite is now 95 tests.

### Changed

- Python floor lowered to 3.9; CI runs 3.9, 3.10 and 3.12 on Windows, Ubuntu and macOS, and the
  push trigger covers every branch.
- Scan and tool-path helpers exposed for reuse by the CLI instead of only the server.

## [1.1.0] - 2026-12-01

This release is a full optimization/hardening pass over the 1.0 codebase. It keeps the same
local-only workflow and HTTP/JSON API surface while fixing correctness, safety, performance
and UX issues. The backend remains Python-stdlib only and the frontend still has no build step.

### Added

- Per-launch API token (`X-WE-Token`, also accepted as `?token=` for preview media), strict
  `Host`/`Origin` allowlists, CSP and security headers on every response.
- Byte-range preview serving with ETag/304/416 support, plus private caching for static assets.
- Cancel buttons and `POST /api/jobs/<id>/cancel`; same-kind jobs now return `409` with the
  active job id instead of silently overlapping.
- Job log paging (`?since=N`) and resumable job polling in the UI (survives a page reload).
- Structural WebM patcher (`we_extract_app/capture_webm.py`) replacing the old
  byte-pattern hack: it normalizes MediaRecorder's unknown-size Segment to a real size and
  writes Duration/Cues, prefers an ffmpeg remux when available, and only reports a warning
  when the file truly cannot be repaired.
- Opt-in offline mode for the capture browser (blocks remote hostnames).
- Persistent scan cache in `~/.we_extract_scan_cache.json` keyed by folder mtime/size.
- Stdlib `unittest` suite (62 tests), `pyproject.toml` with ruff config, GitHub Actions CI
  matrix (Windows/Ubuntu/macOS, Python 3.10/3.12) and a tagged release workflow that builds a
  PyInstaller Windows executable.
- `--port` and `--verbose` CLI flags; `--scan` retained for backward compatibility.
- `CHANGELOG.md`, a legal/acceptable-use note, and screenshots under
  `docs/images/`.

### Changed

- Backend split into the `we_extract_app` package (`shared`, `pkgformat`, `config`, `scan`,
  `jobs`, `state`, `extract`, `server`, `capture_webm`) behind a thin
  `scripts/we_extract.py` entrypoint. Launchers are unchanged.
- Python 3.10+ is now required (was 3.9+); logging uses the stdlib `logging` module.
- Record limits unified at duration 1–3600 s, fps 1–120, bitrate 0.1–200 Mbps, delay 0–60 s
  across backend and UI, with clamping reported in the job log.
- Chrome detection covers Chrome, Chromium, Edge and Brave (explicit path > `WE_CHROME_PATH` >
  well-known locations/registry > `PATH`).
- Packed `PkgV`/`PkgM` extraction memory-maps files and streams entries instead of loading the
  whole package and every blob at once; TEX mipmaps use a slice/pattern-repeat-safe LZ4 decoder.
- Deduplication hashes only candidates whose size collides with another candidate.
- All extract/remux/config/cache writes go through `.part` files and `os.replace`; failed or
  cancelled jobs leave no partial outputs.
- Record summary surfaces a duration-index warning when `durationPatched=false`.
- Chrome's MediaRecorder never produced data with the default GPU stack on some Windows
  machines (all `dataavailable` chunks were 0 bytes); recording now retries once with
  `--disable-gpu` (software compositing) before failing.
- Recorded WebM files now get a real Segment size, Duration and Cues instead of being left
  with an unknown-size Segment (previous behavior made every recording report
  `durationPatched=false`).

### Fixed

- Full-file preview requests were capped/truncated and Range requests were mishandled.
- `includePacked=false` corrupted preview/video indices by filtering after indexing.
- Declared `project.json` entry paths could escape the wallpaper folder.
- Empty/unknown `videoIndex` could extract an unrelated video instead of the declared one.
- A single unreadable wallpaper folder aborted the whole extract job.
- `capture_webm` crashed while computing duration from cluster block timecodes
  (`_read_vint_size` returns three values).
- `extract.py` imported a non-existent `human_size` symbol from `shared`, which broke server
  startup on a clean import path.
- ffmpeg subprocesses could hang forever or fail to terminate the capture browser tree.
- A corrupt config file no longer bricks startup (config is preserved as `.bad`, defaults used).
- Steam library detection could stall on disconnected/remote drives and emit console windows.
- Startup no longer downloads/probes tools while holding the state lock.

### Removed

- `we_extract_app` dependency on third-party packages (there were none) and the old
  single-file server implementation; `AUDIT.md` is developer-only and not part of releases.

## [1.0.0] - 2026-11-30

- Initial public release: scan Steam/Workshop and local Wallpaper Engine projects, copy/remux/
  transcode videos, best-effort packed asset extraction, and Chrome canvas WebM recording via
  a local web GUI.
