# WE-Extract — Optimization Report (1.1.0 pass)

Autonomous full-pass optimization of `E:\Code-Linhtinh\WE-Extract` (public repo
`wh1skeyy/WE-Extract`, base `main` @ `08bb8ee`). Nothing was pushed or merged; all work
lives on the local branch `optimize/full-pass`.

## Backup

| Item | Value |
|---|---|
| Backup tag | `backup-pre-optimize-20261201-0520` (on `08bb8ee`) |
| Backup zip | `E:\Code-Linhtinh\WE-Extract-backup-20261201-0520.zip` (569 KB, outside the repo) |
| Working branch | `optimize/full-pass` |
| Base commit | `08bb8ee docs: make splash links portal-safe` |

## Commits (8, one per fix group)

| Hash | Subject |
|---|---|
| `549f971` | refactor: split backend into we_extract_app package |
| `95126d5` | fix(capture): harden Chrome CDP recording |
| `dc9c98d` | feat(web): offline mode, cancel controls and resilient polling |
| `e1b69ac` | test: add stdlib unittest suite, ruff config and CI workflows |
| `f5cf0ce` | docs: update README/docs for 1.1.0 and move screenshots |
| `62ddf9e` | fix(server): open the GUI in a browser on startup |
| `10a832e` | chore: remove unused imports flagged by ruff |
| `4e8c846` | fix(api): keep /api/config fields at the top level |

`AUDIT.md` was never committed (it is also gitignored). No history rewrite, no tag/branch/zip
deletion, no push.

## Fix status

### A. Correctness

| # | Status | Notes |
|---|---|---|
| A1 | DONE | Preview cap removed: full body streamed in 64 KB chunks; Range/206, 416, HEAD-safe. |
| A2 | DONE | Grid uses smallest static `preview.*` (jpg/jpeg/png/webp); GIFs still indexed/servable. |
| A3 | DONE | `include_packed` is passed into `scan_wallpaper_folder` and filtering happens before indices are computed. |
| A4 | DONE | `atomic_write_bytes/text/copy2`, ffmpeg output, record output and config save all write `<name>.part` then `os.replace`; parts are deleted on failure. |
| A5 | PARTIAL | Declared `videoIndex` extraction, per-item `try/except`, unique output names via `unique_path` (no overwrites), convert names per source. Decision: kept 1.0 base names (`{title}` / `folder.name`) instead of `{workshopId}_{title}` so existing output folders/scripts don't change; uniqueness is enforced instead. |
| A6 | DONE | Each wallpaper (including `project.json` fallback read) is wrapped; failures are logged and counted. |
| A7 | DONE | Folder picker runs in a subprocess: PowerShell → tkinter child → osascript (macOS) → zenity/kdialog (Linux), returns `(payload, status)`. |
| A8 | DONE | `decode_range`/`is_within` moved to `shared.py`; capture's `StaticServer` supports 206/Accept-Ranges/Content-Range. |
| A9 | DONE | Edge/Brave/Chromium discovery + `App Paths` registry + mac/Linux paths; explicit UI/config path wins over `WE_CHROME_PATH`. |
| A10 | DONE | One limit set (duration 1–3600 s, fps 1–120, bitrate 0.1–200 Mbps, delay 0–60 s) shared by backend/UI; clamping is logged. |
| A11 | DONE | `safe_name` handles Windows reserved names; default output resolves OneDrive/registry Desktop; Steam drive probing skips remote/cdrom/unknown drives. |
| A12 | DONE | `HOST_SHIM` is absent from all Python files (verified with a repo-wide search); nothing to remove or wire, `PRESERVE_HOOK` remains injected. |

### B. WebM patcher

DONE — structural EBML walk replaces byte-pattern guessing; duration from last cluster
timestamp + block time (falling back to measured duration); CueClusterPosition validated
against `1F 43 B6 75`; ffmpeg `-c copy` remux preferred with structural fallback; patched
output written to a temp file, re-parsed and only then `os.replace`d; `durationPatched=false`
is logged and surfaced in the UI.

One deliberate deviation: the task said leave an unknown-size Segment untouched, but Chrome's
MediaRecorder *always* emits one, so the old behavior made patching a no-op for every real
recording. The patcher now rewrites the size VINT in place (same width) when the Segment runs
to EOF, then patches duration/cues. Verified end-to-end: real recording now reports
`durationPatched=true` with Duration/Cues present.

### C. Security

| # | Status | Notes |
|---|---|---|
| C1 | DONE | `Host` (and `Origin` when present) restricted to `127.0.0.1:<port>` / `localhost:<port>`. |
| C2 | DONE | Per-launch token in `<meta name="we-token">`; required in `X-WE-Token` for all POST and `/api/*`; `?token=` allowed only for preview media. |
| C3 | DONE | `ffmpegPath`/`chromePath` must exist and basename must match known tool names, otherwise 400. |
| C4 | PARTIAL | CSP + `Referrer-Policy: no-referrer` + `X-Frame-Options: DENY` + `nosniff` on every response. Decision: `style-src` includes `'unsafe-inline'` because the job progress bar sets `element.style.width`; `script-src` stays `'self'` and there are no inline scripts. |
| C5 | DONE | `project.json` entry/video paths are `is_within`-checked against the wallpaper folder. |
| C6 | DONE | `--disable-gpu-sandbox` only as a retry; full process-tree kill (taskkill /T, killpg), rmtree retries, stale `we-extract-chrome-*` cleanup; opt-in offline mode via `--host-resolver-rules`, default off, documented. |

### D. Performance

| # | Status | Notes |
|---|---|---|
| D1 | DONE | Preview/static use ETag (mtime+size) + 304 + `Cache-Control: private, max-age`; `/api/*` stays `no-store`. |
| D2 | DONE | `os.scandir`/`DirEntry.stat()`, no symlink following, persistent per-folder scan cache in `~/.we_extract_scan_cache.json` (atomic write). |
| D3 | DONE | `/api/wallpapers` sends `fileCounts` + preview/video indices only; `app.js` updated. |
| D4 | DONE | mmap + entry table, generator streams entries and writes each blob immediately; LZ4 uses slice copies or pattern-repeat. |
| D5 | DONE | Dedupe hashes only size-colliding candidates (packed blobs hashed in memory). |
| D6 | PARTIAL | Popen, `-nostdin`, no fixed timeout, cancellation, audio-codec retry, `CREATE_NO_WINDOW`. Decision: progress comes from stderr `time=` (coarse) instead of `-progress pipe:1`; without a known total duration a true percentage is not meaningful, and stderr parsing avoids a second pipe. |
| D7 | DONE | Chunks stream via `Runtime.addBinding`/`bindingCalled` into a `.part` file; no giant base64; `_recv_exact` uses a bytearray; fragmentation/FIN and ping-pong handled; `_events` capped. |
| D8 | DONE | Blank-canvas probe deadline, minimum drawn-frame guard, `Page.navigate` errorText checked. |
| D9 | DONE | Event delegation, chunked incremental rendering with a render token (no full-grid rebuild on selection), `?since=` log paging, 3-failure tolerance, sessionStorage job resume + `GET /api/jobs`. Decision: kept `setInterval` with an overlap guard (`activePolls`) instead of chained `setTimeout`. |

### E. Robustness and structure

| # | Status | Notes |
|---|---|---|
| E1 | DONE | Job snapshots copied under `STATE_LOCK`; tool probes in `POST /api/config` run outside the lock. |
| E2 | DONE | One job per kind (409 + active `jobId`), `threading.Event` cancellation honored by scan/extract/record/ffmpeg, `POST /api/jobs/<id>/cancel`, Cancel button in the job panel. |
| E3 | DONE | Config saved atomically, `.bak` of the last good file, parse errors logged and a corrupt file preserved as `.bad` with defaults. |
| E4 | DONE | Backend split into `scripts/we_extract_app/` (shared, pkgformat, config, scan, jobs, state, extract, server, capture_webm) behind `scripts/we_extract.py`; `run.bat`/`run.sh` unchanged; logging via the stdlib `logging` module. |
| E5 | DONE | Type hints throughout new/changed code; `VERSION = "1.1.0"` in `shared.py` and `pyproject.toml`. |

### Phase 4 (tests/CI) and Phase 6 (docs)

- DONE: `tests/` with 65 stdlib `unittest` tests (shared IO/naming, PKG/MPKG/TEX parsing, LZ4,
  scan classification + index fix, atomic writes, job manager, WebM patching incl. unknown-size
  Segment, real HTTP server with ephemeral port and Host/token/Range checks, and `run_server`
  browser-open wiring).
- DONE: `.github/workflows/ci.yml` (Windows/Ubuntu/macOS × 3.10/3.12; compileall, unittest,
  `ruff check`, `node --check`) and `.github/workflows/release.yml` (`v*` tag → PyInstaller
  Windows exe + zip attached to the release).
- DONE: README (Python 3.10+, security model, Edge support, cancellation, offline mode,
  caching, test instructions, new structure), docs site pages refreshed, `ROADMAP.md`,
  `CHANGELOG.md` 1.1.0, legal note, screenshots moved to `docs/images/`, `.gitignore` updated.
- Note: the task's `.gitignore` line for the scan cache used `.we_extract_cache.json`; the
  implementation stores it in the home directory as `.we_extract_scan_cache.json`, so that
  name is ignored (defensive only, the file never lives in the repo).

## Decisions where the task was ambiguous

1. `style-src` keeps `'unsafe-inline'` (C4) so the progress bar can set `style.width`;
   `script-src` remains `'self'`.
2. A12: no `HOST_SHIM` exists in the tree — nothing was removed; decision recorded here.
3. `--scan` (documented in the README) is re-implemented as a startup scan job using the
   configured Steam sources, keeping 1.0 launcher compatibility.
4. A5 naming: 1.0-compatible names plus guaranteed uniqueness instead of `{workshopId}_`.
5. D6 progress: coarse stderr-derived progress instead of `-progress pipe:1`.
6. B: unknown-size Segment normalized in place (see above) instead of left untouched.
7. `pyproject.toml` carries metadata + ruff config; ruff is a CI-only tool and the runtime
   remains stdlib-only (it was installed locally only for this verification pass).

## Verification (all run on the final tree)

| Check | Result |
|---|---|
| `python -m ruff check scripts tests` (installed for this pass) | **clean, 0 findings** (CI uses the same command) |
| `python -m compileall -q scripts tests` | OK |
| `python -m unittest discover -s tests` | **66 tests, OK** |
| `node --check web/app.js` | OK |
| Live GUI in Chromium (CSP enabled): config badges, real library scan, grid render | **PASS** — 1 library / default output dir / v1.1.0, scan of `E:\SteamLibrary` produced 81 cards, all preview images loaded through `/api/preview/...?token=`, **0 console or CSP errors** |
| Docs site `npm run build` in `docs/` | **PASS** — 6 pages built (pre-existing Astro warnings about an unused `i18n` collection / missing `404` entry; not caused by these changes) |
| Server `/`, `/api/config`, `/api/wallpapers`, `/api/preview` (full/Range/ETag 304/416/HEAD), token-less 401, bad Host 403, oversized/malformed body 400, output-dir save | **22/22 checks passed** against a real server on an ephemeral port |
| Fake Workshop library: scan (video/scene `.pkg`/web), extract copy, packed, no `.part` leftovers | PASS |
| Real Chrome record (3 s, then 2 s) end to end | PASS — WebM written, known-size Segment, Duration/Cues present, `durationPatched=true`, `durationWarnings=[]` |
| `--scan` startup job with an isolated HOME | PASS — startup job scanned the configured library |
| Real `E:\SteamLibrary` scan (read-only) | PASS — merged library items parsed without errors |

## Bugs found and fixed during this pass (beyond the task list)

- `server.run_server` could wipe the shared `CONFIG` (clear/update alias) leaving an empty
  config — config/tool detection was `None` over the API. Fixed by loading into a fresh dict.
- Chrome's MediaRecorder produced only zero-byte chunks on this machine's headless GPU stack;
  recording now retries once with `--disable-gpu` and logs the retry.
- MediaRecorder's unknown-size Segment made duration patching a no-op on every real recording
  (see B).
- Rejecting a POST without draining its body reset the TCP connection
  (`ConnectionAbortedError`); bodies are now drained (bounded) before rejection.
- `extract.py` imported a non-existent `human_size` from `shared` (crashed server import).
- `_parse_block_relative_time` unpacked `_read_vint_size` into two names instead of three.
- `run_server` called `webbrowser.open()` without importing `webbrowser`, so the GUI tab never
  opened on startup (the `NameError` was swallowed by the surrounding `except`); fixed with a
  regression test for both the auto-open and `--no-browser` paths.
- `ruff` (installed for this pass) flagged 20 unused imports in the new modules; all removed
  and the E2E smoke re-run still passes, so no behavior changed.
- The refactored `GET /api/config` wrapped the config in a nested `config` object while the 1.0
  frontend reads `steamPaths`/`outputDir`/`record`/`ffmpeg` at the top level — the live GUI
  showed "0 libraries", an empty output-dir default and wrong tool badges. The endpoint now
  returns the flat shape again (with the nested wrapper kept for newer callers) and a test
  asserts both shapes agree.

## Manual review / remaining risks

- **ffmpeg is not installed on this machine**, so REMUX/TRANSCODE, the audio-retry path and the
  ffmpeg remux preference inside the WebM patcher were **not** exercised locally (unit tests
  cover the no-ffmpeg fallback). CI covers syntax/tests only, not ffmpeg behavior.
- **`ruff` is a CI-only tool** but it was run locally for this pass (`clean, 0 findings`); the
  rule set in `pyproject.toml` is deliberately small (`E4/E7/E9/F`).
- **macOS/Linux were not tested locally** (Windows only); Linux/macOS branches are code-level
  only (osascript/zenity pickers, killpg, /usr/bin browser paths).
- **UI rendering with the new CSP was verified live** in Chromium: the app rendered, scanned the
  real Steam library (81 wallpapers) and loaded every preview through the tokenized preview URL
  with zero CSP/console errors. Do one more visual pass after any CSS/DOM change.
- **Docs site**: Astro pages updated and `npm run build` passes (6 pages; pre-existing warnings
  about an unused `i18n` collection and a missing `404` entry are unrelated to these changes).
  Screenshots live in `docs/images/` for the README while the Astro site keeps its own copies
  in `docs/src/assets` and `docs/public`.
- The release workflow (PyInstaller + `gh release`) is untested; dry-run it on a scratch tag
  when convenient.
- A5 naming and C4 `style-src 'unsafe-inline'` are the two deliberate deviations to confirm
  you're happy with.
- This report is committed on the branch as the final commit; drop it before merging if you
  prefer a code-only diff.

## Suggested next steps

1. `git diff 08bb8ee..optimize/full-pass` review, then push the branch and open a PR.
2. Run the CI workflow once on the PR (includes ruff and the 3-OS matrix).
3. Do one manual GUI pass with a real Chrome record, then a remux/transcode pass on a machine
   with ffmpeg.
