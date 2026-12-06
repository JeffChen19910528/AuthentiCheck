"""Fixed pool of worker threads fed by a bounded queue.

Starting one thread per upload let a burst of requests exhaust CPU, memory and
the external APIs' rate limits. Here at most ``workers`` analyses run at once,
at most ``queue_size`` wait, and anything beyond that is refused.
"""
import logging
import queue
import threading
from typing import Callable

log = logging.getLogger(__name__)


class JobQueue:
    def __init__(self, workers: int, queue_size: int):
        self._queue: "queue.Queue" = queue.Queue()
        self._slots = threading.BoundedSemaphore(workers + queue_size)
        for i in range(workers):
            threading.Thread(target=self._run, name=f"analysis-{i}", daemon=True).start()

    def reserve(self) -> bool:
        """Claim a slot before doing any work for a job; False when full."""
        return self._slots.acquire(blocking=False)

    def release(self) -> None:
        """Give back a reserved slot that will not be submitted."""
        self._slots.release()

    def submit(self, fn: Callable, *args) -> None:
        """Run fn(*args) on a worker. The caller must hold a reserved slot."""
        self._queue.put((fn, args))

    def _run(self) -> None:
        while True:
            fn, args = self._queue.get()
            try:
                fn(*args)
            except Exception:
                log.exception("analysis worker failed")
            finally:
                self._slots.release()
