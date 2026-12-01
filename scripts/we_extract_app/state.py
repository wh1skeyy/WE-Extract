"""Shared mutable runtime state."""

from __future__ import annotations

import threading
from typing import Any, Dict

from .jobs import JobManager

STATE_LOCK = threading.RLock()
WALLPAPERS: Dict[str, Dict[str, Any]] = {}
JOBS = JobManager()
CONFIG: Dict[str, Any] = {}