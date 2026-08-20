"""In-memory analysis-job registry used by the Flask web UI.

Previously app.py held this as a bare module-level `jobs = {}` dict,
mutated directly from request handlers and the background worker thread
with no synchronization. Pulling it into its own class keeps app.py
focused on HTTP routing, makes the store independently testable, and adds
the lock that concurrent request threads actually need.

This is still a single-process, in-memory store — it does not survive a
restart and cannot be shared across multiple worker processes. Swapping in
a persistent backend (e.g. Redis) would only require changing this file.
"""
import threading
from typing import Optional


class JobStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._jobs = {}

    def create(self, job_id: str, initial: dict) -> None:
        with self._lock:
            self._jobs[job_id] = dict(initial)

    def update(self, job_id: str, **fields) -> None:
        with self._lock:
            if job_id in self._jobs:
                self._jobs[job_id].update(fields)

    def get(self, job_id: str) -> Optional[dict]:
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job is not None else None
