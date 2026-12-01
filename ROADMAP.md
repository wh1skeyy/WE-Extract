# WE-Extract Roadmap

Known gaps and planned work after the 1.1.0 optimization pass. Items already shipped in
1.1.0 are recorded in [CHANGELOG.md](CHANGELOG.md); the review that drove this list is
summarized in the final optimization report rather than kept in the README.

## High priority

- **Static asset streaming**: preview/API responses stream correctly, but `web/` static files
  are still read fully into memory before being served. Streaming them would help only if the
  frontend grew large assets; current assets are tiny (fonts + CSS/JS).
- **CSRF depth**: POSTs require the per-launch token, JSON content type, and an allowed
  `Host`/`Origin`. Rejecting requests with a missing `Origin` outright would break the
  same-origin fetch path, so it is deliberately not enforced.
- **Job lifecycle**: same-kind jobs are serialized with `409`, jobs are cancelable and
  finished jobs are pruned to 25. Longer-term ownership/expiry policies are still open.
- **Capture fidelity**: headless capture depends on GPU/browser behavior for some WebGL
  wallpapers. A non-headless fallback or per-wallpaper quirks table would help; both are
  heavier than the current design.
- **WebM patcher coverage**: MediaRecorder's unknown-size Segment is now normalized and
  Duration/Cues are written. Streams with non-appendable Cues layouts may still fall back to
  a warning, and a full SeekHead rewrite without ffmpeg remains future work.

## Medium priority

- **Frontend accessibility**: keyboard focus styling exists for the main controls; a full
  audit of modal focus traps and live-region announcements is still worth doing.
- **Grid rendering**: rows render in chunks and selection updates patch single cards, but a
  virtualized list would scale better for tens of thousands of wallpapers.
- **Selection model**: "Select visible" replaces the selection. Explicit "Add visible" /
  "Invert visible" actions would make bulk selection less surprising.
- **Overwrite UX**: overwrite is a toggle; a pre-flight summary of files that will be
  replaced would reduce accidental data loss.
- **Config UI validation**: invalid tool paths are rejected server-side with a message; an
  inline field-level error state would be clearer.

## Low priority / cleanup

- Consider packaging via `zipapp` for macOS/Linux in addition to the PyInstaller Windows exe.
- Add screenshots/GIFs for the record flow to the docs site.
- Evaluate an optional GPU-assisted capture path (ffmpeg `x11grab`/`gdigrab`) for wallpapers
  that are too heavy for the canvas relay.
- Keep the docs site (`docs/`) in sync when the API changes; it is not built in CI.

## Explicit non-goals

- No runtime third-party Python dependencies.
- No Node/npm build step for the GUI.
- No automatic redistribution of extracted Wallpaper Engine content.
