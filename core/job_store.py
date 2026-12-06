"""In-memory analysis-job registry used by the Flask web UI.

The store is bounded: finished jobs expire after ``ttl_seconds`` and the
oldest finished jobs are evicted beyond ``max_jobs``, deleting their report
files. Readers block on a condition variable until a job changes instead of
polling in a sleep loop.

This is still a single-process, in-memory store — it does not survive a
restart and cannot be shared across multiple worker processes. Swapping in
a persistent backend (e.g. Redis) would only require changing this file.
"""
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Optional

_FINISHED = ("done", "error")


class JobStore:
    def __init__(self, ttl_seconds: float = 24 * 3600, max_jobs: int = 500):
        self._changed = threading.Condition()
        self._jobs: "OrderedDict[str, dict]" = OrderedDict()
        self._ttl = ttl_seconds
        self._max_jobs = max_jobs

    def create(self, job_id: str, initial: dict) -> None:
        with self._changed:
            self._purge_locked()
            self._jobs[job_id] = dict(initial, version=0, touched=time.monotonic())

    def update(self, job_id: str, **fields) -> None:
        with self._changed:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.update(fields)
            job["version"] += 1
            job["touched"] = time.monotonic()
            self._changed.notify_all()

    def get(self, job_id: str) -> Optional[dict]:
        with self._changed:
            job = self._jobs.get(job_id)
            return dict(job) if job is not None else None

    def wait_for_change(self, job_id: str, seen_version: int, timeout: float) -> Optional[dict]:
        """Return the job as soon as its version differs from seen_version, or
        its current state after timeout. None if the job does not exist."""
        def changed() -> bool:
            job = self._jobs.get(job_id)
            return job is None or job["version"] != seen_version

        with self._changed:
            self._changed.wait_for(changed, timeout)
            job = self._jobs.get(job_id)
            return dict(job) if job is not None else None

    def __len__(self) -> int:
        with self._changed:
            return len(self._jobs)

    def _purge_locked(self) -> None:
        now = time.monotonic()
        finished = [(k, j) for k, j in self._jobs.items() if j.get("status") in _FINISHED]
        excess = len(self._jobs) + 1 - self._max_jobs
        for job_id, job in finished:  # insertion order: oldest first
            if excess > 0 or now - job["touched"] > self._ttl:
                self._remove_locked(job_id)
                excess -= 1

    def _remove_locked(self, job_id: str) -> None:
        job = self._jobs.pop(job_id, None)
        if job and job.get("report_path"):
            Path(job["report_path"]).unlink(missing_ok=True)
