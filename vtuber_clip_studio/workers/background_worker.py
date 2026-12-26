"""QThread-based background task runner with cancellation and clean shutdown."""

from __future__ import annotations

import logging
import threading
import traceback
from typing import Any, Callable

from PySide6.QtCore import QObject, QThread, Signal

from vtuber_clip_studio.services.errors import TaskCancelledError

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, str], None]
LogCallback = Callable[[str], None]
TaskCallable = Callable[[ProgressCallback, LogCallback, threading.Event], Any]


class WorkerSignals(QObject):
    progress = Signal(int, str)
    log = Signal(str)
    result = Signal(object)
    error = Signal(str)
    cancelled = Signal()
    finished = Signal()


class _WorkerObject(QObject):
    def __init__(self, fn: TaskCallable, cancel_event: threading.Event) -> None:
        super().__init__()
        self.fn = fn
        self.cancel_event = cancel_event
        self.signals = WorkerSignals()

    def run(self) -> None:
        def progress_cb(pct: int, msg: str) -> None:
            self.signals.progress.emit(int(max(0, min(100, pct))), str(msg))

        def log_cb(msg: str) -> None:
            self.signals.log.emit(str(msg))

        try:
            value = self.fn(progress_cb, log_cb, self.cancel_event)
            if self.cancel_event.is_set():
                self.signals.cancelled.emit()
            else:
                self.signals.result.emit(value)
        except TaskCancelledError:
            self.signals.cancelled.emit()
        except Exception as exc:
            logger.debug("Background task failed:\n%s", traceback.format_exc())
            self.signals.error.emit(str(exc))
        finally:
            self.signals.finished.emit()


class RunningTask:
    """Handle to a running background QThread task."""

    def __init__(self, thread: QThread, worker: _WorkerObject, cancel_event: threading.Event) -> None:
        self.thread = thread
        self.worker = worker
        self.cancel_event = cancel_event
        self.signals = worker.signals

    def cancel(self) -> None:
        self.cancel_event.set()

    def is_running(self) -> bool:
        try:
            return self.thread.isRunning()
        except RuntimeError:
            return False


class TaskManager(QObject):
    """Owns active QThread tasks and guarantees safe shutdown."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._tasks: list[RunningTask] = []

    def start(self, fn: TaskCallable) -> RunningTask:
        cancel_event = threading.Event()
        thread = QThread()
        worker = _WorkerObject(fn, cancel_event)
        worker.moveToThread(thread)

        task = RunningTask(thread, worker, cancel_event)
        self._tasks.append(task)

        thread.started.connect(worker.run)
        worker.signals.finished.connect(thread.quit)
        thread.finished.connect(lambda t=task: self._cleanup(t))
        thread.start()
        return task

    def _cleanup(self, task: RunningTask) -> None:
        if task in self._tasks:
            self._tasks.remove(task)
        task.worker.deleteLater()
        task.thread.deleteLater()

    def has_running(self) -> bool:
        return any(t.is_running() for t in self._tasks)

    def cancel_all(self) -> None:
        for task in list(self._tasks):
            task.cancel()

    def cancel_all_and_wait(self, timeout_ms: int = 5000) -> None:
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            try:
                if task.thread.isRunning():
                    task.thread.quit()
                    task.thread.wait(timeout_ms)
            except RuntimeError:
                pass
        self._tasks.clear()
