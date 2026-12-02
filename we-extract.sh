#!/usr/bin/env bash
# WE-Extract command line wrapper (see scripts/we_cli.py).
set -euo pipefail
exec python3 "$(dirname "$0")/scripts/we_cli.py" "$@"
