---
title: Build
description: Run from source with no build step, or package a Windows executable with PyInstaller.
order: 4
---

## Run from source

There is nothing to build. The backend is Python stdlib only and the frontend is plain HTML/CSS/JS
with no bundler, so `python scripts/we_extract.py` (or `run.bat` / `run.sh`) serves `web/` straight
from the checkout.

## Windows executable

`.github/workflows/release.yml` builds a single-file executable on `windows-latest` with Python 3.12.
It runs on a `v*` tag push, or manually through `workflow_dispatch`. The same steps work locally in a
Windows shell:

```bash
python -m pip install pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --name WE-Extract \
  --paths scripts --hidden-import we_capture --add-data "web;web" scripts/we_extract.py
```

The build writes `dist/WE-Extract.exe`. The workflow runs `compileall` and the unittest suite first,
then zips the executable with `README.md`, `LICENSE` and `CHANGELOG.md` as
`WE-Extract-<tag>-windows.zip`, uploads it as a workflow artifact, and attaches it to the GitHub
release for the tag.

Only Windows packaging exists; macOS and Linux run from source through `run.sh` / `we-extract.sh`.
