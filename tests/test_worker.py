from __future__ import annotations

import threading
from collections.abc import Iterator

import pytest

from pluraprint_orcaslicer.worker import Worker

WAIT = 5.0


@pytest.fixture
def worker() -> Iterator[Worker]:
    worker = Worker(name="test-worker")
    worker.start()
    yield worker
    worker.stop()


def test_tasks_run_in_submission_order(worker: Worker) -> None:
    ran: list[int] = []
    done = threading.Event()
    for number in range(20):
        worker.submit(lambda number=number: ran.append(number))
    worker.submit(done.set)

    assert done.wait(WAIT)
    assert ran == list(range(20))


def test_tasks_run_off_the_calling_thread(worker: Worker) -> None:
    names: list[str] = []
    done = threading.Event()
    worker.submit(lambda: names.append(threading.current_thread().name))
    worker.submit(done.set)

    assert done.wait(WAIT)
    assert names == ["test-worker"]


def test_a_failing_task_does_not_stop_the_worker(
    worker: Worker, caplog: pytest.LogCaptureFixture
) -> None:
    done = threading.Event()

    def fail() -> None:
        raise RuntimeError("boom")

    worker.submit(fail)
    worker.submit(done.set)

    assert done.wait(WAIT)
    assert "worker.task_failed" in caplog.messages


def test_submit_later_runs_after_the_delay(worker: Worker) -> None:
    ran: list[str] = []
    done = threading.Event()

    def later() -> None:
        ran.append("later")
        done.set()

    worker.submit_later(0.05, later)
    worker.submit(lambda: ran.append("now"))

    assert done.wait(WAIT)
    assert ran == ["now", "later"]


def test_stop_cancels_delayed_tasks_and_refuses_new_ones(worker: Worker) -> None:
    ran = threading.Event()
    worker.submit_later(0.05, ran.set)

    worker.stop()
    worker.submit(ran.set)
    worker.submit_later(0, ran.set)

    assert worker.stopped
    assert not ran.wait(0.2)
