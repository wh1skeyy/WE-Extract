"""Tests for the job manager: progress, cancellation, log paging, pruning."""

from __future__ import annotations

import threading
import time
import unittest

from tests import helpers  # noqa: F401

from we_extract_app import jobs


def _wait_state(manager: jobs.JobManager, job_id: str, states, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snap = manager.get(job_id)
        if snap and snap["state"] in states:
            return snap
        time.sleep(0.01)
    raise AssertionError(f"job {job_id} did not reach {states}: {manager.get(job_id)}")


class JobManagerTests(unittest.TestCase):
    def test_successful_job_reports_result(self) -> None:
        manager = jobs.JobManager()

        def worker(progress, cancel_event):
            progress(0.5, "half", "line one")
            progress(1.0, "done", "line two")
            return {"ok": True}

        job_id = manager.new_job("scan", worker)
        snap = _wait_state(manager, job_id, ("done",))
        self.assertEqual(snap["state"], "done")
        self.assertEqual(snap["result"], {"ok": True})
        self.assertEqual(snap["log"], ["line one", "line two"])
        self.assertEqual(snap["logSeq"], 2)

    def test_cancel_request_sets_state(self) -> None:
        manager = jobs.JobManager()

        def worker(progress, cancel_event):
            for _ in range(1000):
                progress(0.1, "working")
                time.sleep(0.005)
            return {"ok": True}

        job_id = manager.new_job("extract", worker)
        time.sleep(0.05)
        self.assertTrue(manager.request_cancel(job_id))
        snap = _wait_state(manager, job_id, ("cancelled",))
        self.assertEqual(snap["state"], "cancelled")
        self.assertTrue(snap["cancelRequested"])

    def test_cancelled_worker_exception_is_handled(self) -> None:
        manager = jobs.JobManager()

        def worker(progress, cancel_event):
            cancel_event.set()
            progress(0.2, "still going")  # raises JobCancelled
            return {"never": True}

        job_id = manager.new_job("record", worker)
        snap = _wait_state(manager, job_id, ("cancelled",))
        self.assertEqual(snap["state"], "cancelled")

    def test_failing_job_reports_error(self) -> None:
        manager = jobs.JobManager()

        def worker(progress, cancel_event):
            raise RuntimeError("boom")

        job_id = manager.new_job("ffmpeg", worker)
        snap = _wait_state(manager, job_id, ("error",))
        self.assertEqual(snap["error"], "boom")
        self.assertIn("boom", snap["message"])

    def test_log_paging_with_since(self) -> None:
        manager = jobs.JobManager()
        release = threading.Event()

        def worker(progress, cancel_event):
            for i in range(5):
                progress(i / 5.0, "", f"line {i}")
            release.wait(5)
            return {}

        job_id = manager.new_job("scan", worker)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            snap = manager.get(job_id)
            if snap and snap["logSeq"] >= 5:
                break
            time.sleep(0.01)
        first = manager.get(job_id)
        self.assertEqual(first["log"], ["line 0", "line 1", "line 2", "line 3", "line 4"])
        tail = manager.get(job_id, since=3)
        self.assertEqual(tail["log"], ["line 3", "line 4"])
        release.set()
        _wait_state(manager, job_id, ("done",))

    def test_active_kind_helpers(self) -> None:
        manager = jobs.JobManager()
        release = threading.Event()

        def worker(progress, cancel_event):
            release.wait(5)
            return {}

        job_id = manager.new_job("scan", worker)
        self.assertTrue(manager.has_active_kind("scan"))
        self.assertFalse(manager.has_active_kind("extract"))
        active = manager.active_job_for_kind("scan")
        self.assertIsNotNone(active)
        self.assertEqual(active["id"], job_id)
        self.assertEqual(len(manager.list_active()), 1)
        release.set()
        _wait_state(manager, job_id, ("done",))

    def test_finished_jobs_are_pruned(self) -> None:
        manager = jobs.JobManager()

        def worker(progress, cancel_event):
            return {}

        ids = [manager.new_job("scan", worker) for _ in range(jobs.MAX_FINISHED_JOBS + 10)]
        # Jobs are pruned as soon as they would exceed the cap, so some ids may
        # already be gone by the time we poll; wait for the queue to settle.
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            remaining = [jid for jid in ids if manager.get(jid) is not None]
            running = [
                jid for jid in remaining
                if (manager.get(jid) or {}).get("state") == "running"
            ]
            if not running:
                break
            time.sleep(0.02)
        manager.prune()
        finished = [j for j in manager.jobs.values() if j["state"] == "done"]
        self.assertLessEqual(len(finished), jobs.MAX_FINISHED_JOBS)
        self.assertGreater(len(finished), 0)


if __name__ == "__main__":
    unittest.main()
