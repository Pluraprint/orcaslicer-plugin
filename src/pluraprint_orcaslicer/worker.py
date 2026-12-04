"""One background thread for the plugin's network and disk work.

OrcaSlicer's UI thread must never wait on the network, and only the UI thread may touch the
project, so the panel hands work to this thread and posts results back. Tasks run one at a
time, which also keeps a bundle reload from racing an upload.
"""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable

_log = logging.getLogger(__name__)

Task = Callable[[], None]


class Worker:
    def __init__(self, name: str = "pluraprint-worker") -> None:
        self._queue: queue.SimpleQueue[Task | None] = queue.SimpleQueue()
        self._timers: set[threading.Timer] = set()
        self._lock = threading.Lock()
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stopped.set()
        with self._lock:
            for timer in self._timers:
                timer.cancel()
            self._timers.clear()
        self._queue.put(None)

    @property
    def stopped(self) -> bool:
        return self._stopped.is_set()

    def submit(self, task: Task) -> None:
        if not self._stopped.is_set():
            self._queue.put(task)

    def submit_later(self, delay: float, task: Task) -> None:
        def fire() -> None:
            with self._lock:
                self._timers.discard(timer)
            self.submit(task)

        timer = threading.Timer(delay, fire)
        timer.daemon = True
        with self._lock:
            if self._stopped.is_set():
                return
            self._timers.add(timer)
        timer.start()

    def _run(self) -> None:
        while (task := self._queue.get()) is not None:
            try:
                task()
            except Exception:  # noqa: BLE001
                # A task reports its own failures to the panel; this is the last resort.
                _log.exception("worker.task_failed")
