"""Job management: state, progress, cancellation, concurrency."""

from __future__ import annotations

import hashlib
import threading
import time
import traceback
from typing import Any, Callable, Dict, Optional, Tuple

from .shared import log

MAX_FINISHED_JOBS = 25


class JobCancelled(RuntimeError):
    pass


class JobManager:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.jobs: Dict[str, Dict[str, Any]] = {}

    def prune(self) -> None:
        with self.lock:
            finished = [
                (jid, job)
                for jid, job in self.jobs.items()
                if job.get("state") in ("done", "error", "cancelled")
            ]
            if len(finished) <= MAX_FINISHED_JOBS:
                return
            for jid, _job in finished[: len(finished) - MAX_FINISHED_JOBS]:
                self.jobs.pop(jid, None)

    def has_active_kind(self, kind: str) -> bool:
        with self.lock:
            return any(
                j.get("kind") == kind and j.get("state") == "running"
                for j in self.jobs.values()
            )

    def active_job_for_kind(self, kind: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            for j in self.jobs.values():
                if j.get("kind") == kind and j.get("state") == "running":
                    return dict(j)
        return None

    def new_job(self, kind: str, worker: Callable[..., Any], args: Tuple[Any, ...] = ()) -> str:
        job_id = hashlib.sha1(f"{time.time_ns()}{kind}".encode()).hexdigest()[:12]
        cancel_event = threading.Event()
        with self.lock:
            self.jobs[job_id] = {
                "id": job_id,
                "kind": kind,
                "state": "running",
                "progress": 0.0,
                "message": "Starting…",
                "log": [],
                "logSeq": 0,
                "result": None,
                "error": None,
                "cancelRequested": False,
                "createdAt": time.time(),
                "updatedAt": time.time(),
            }
        self.prune()

        def append_log(job: Dict[str, Any], line: str) -> None:
            job["log"].append(line)
            job["logSeq"] = int(job.get("logSeq", 0)) + 1
            if len(job["log"]) > 800:
                drop = len(job["log"]) - 800
                del job["log"][:drop]

        def progress(value: float, message: str = "", line: str = "") -> None:
            if cancel_event.is_set():
                raise JobCancelled("cancelled")
            with self.lock:
                job = self.jobs.get(job_id)
                if not job:
                    return
                job["progress"] = max(0.0, min(1.0, float(value)))
                if message:
                    job["message"] = message
                if line:
                    append_log(job, str(line))
                job["updatedAt"] = time.time()

        def run() -> None:
            try:
                result = worker(progress, cancel_event, *args)
                with self.lock:
                    job = self.jobs.get(job_id)
                    if not job:
                        return
                    if cancel_event.is_set() or job.get("state") == "cancelled":
                        job["state"] = "cancelled"
                        job["message"] = "Cancelled"
                        job["cancelRequested"] = True
                    else:
                        job["state"] = "done"
                        job["progress"] = 1.0
                        job["message"] = "Finished"
                        job["result"] = result
                    job["updatedAt"] = time.time()
            except JobCancelled:
                with self.lock:
                    job = self.jobs.get(job_id)
                    if not job:
                        return
                    job["state"] = "cancelled"
                    job["cancelRequested"] = True
                    job["message"] = "Cancelled"
                    job["updatedAt"] = time.time()
            except Exception as exc:
                tb = traceback.format_exc()
                log("Job %s failed: %s\n%s", job_id, exc, tb)
                with self.lock:
                    job = self.jobs.get(job_id)
                    if not job:
                        return
                    job["state"] = "error"
                    job["error"] = str(exc)
                    job["message"] = f"Error: {exc}"
                    job.setdefault("log", []).append(tb)
                    job["logSeq"] = int(job.get("logSeq", 0)) + 1
                    job["updatedAt"] = time.time()

        with self.lock:
            self.jobs[job_id]["_cancel_event"] = cancel_event

        threading.Thread(target=run, name=f"job-{kind}-{job_id}", daemon=True).start()
        return job_id

    def request_cancel(self, job_id: str) -> bool:
        with self.lock:
            job = self.jobs.get(job_id)
            if not job or job.get("state") != "running":
                return False
            job["cancelRequested"] = True
            job["message"] = "Cancelling…"
            job["updatedAt"] = time.time()
            ev = job.get("_cancel_event")
        if isinstance(ev, threading.Event):
            ev.set()
        return True

    def get(self, job_id: str, since: int = 0) -> Optional[Dict[str, Any]]:
        with self.lock:
            job = self.jobs.get(job_id)
            if not job:
                return None
            return self.snapshot(job, since=since)

    def snapshot(self, job: Dict[str, Any], since: int = 0) -> Dict[str, Any]:
        # Copy under lock by caller or with lock held.
        log_lines = list(job.get("log", []))
        seq = int(job.get("logSeq", 0))
        start = max(0, seq - len(log_lines))
        # since is absolute log sequence number.
        if since > start:
            offset = min(len(log_lines), max(0, since - start))
            visible_log = log_lines[offset:]
        else:
            visible_log = log_lines
        return {
            "id": job.get("id"),
            "kind": job.get("kind"),
            "state": job.get("state"),
            "progress": job.get("progress"),
            "message": job.get("message"),
            "log": visible_log,
            "logSeq": seq,
            "logStart": max(since, start),
            "result": job.get("result"),
            "error": job.get("error"),
            "cancelRequested": bool(job.get("cancelRequested")),
            "createdAt": job.get("createdAt"),
            "updatedAt": job.get("updatedAt"),
        }

    def list_active(self) -> list[Dict[str, Any]]:
        with self.lock:
            return [
                self.snapshot(j)
                for j in self.jobs.values()
                if j.get("state") == "running"
            ]
