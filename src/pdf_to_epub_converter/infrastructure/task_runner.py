"""Optional PySide6 task scheduling for synchronous domain operations.

The domain remains unaware of Qt.  A submitted operation receives only the
domain cancellation token and progress reporter protocols; Qt is used here
solely to schedule the callable and deliver typed event objects to the UI.
"""

from __future__ import annotations

import threading
import traceback
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol, TypeVar, cast

from pdf_to_epub_converter.domain.contracts import (
    CancellationRequested,
    CancellationToken,
    ProgressReporter,
)
from pdf_to_epub_converter.domain.models import ProgressUpdate

from .cancellation import CancellationTokenSource

QObject: Any = None
QRunnable: Any = None
QThreadPool: Any = None
Signal: Any = None

try:  # PySide6 is a runtime dependency of the desktop app, not of the domain.
    from PySide6.QtCore import (
        QObject as _QObject,
    )
    from PySide6.QtCore import (
        QRunnable as _QRunnable,
    )
    from PySide6.QtCore import (
        QThreadPool as _QThreadPool,
    )
    from PySide6.QtCore import (
        Signal as _Signal,
    )
except ImportError as error:  # pragma: no cover - exercised through guard tests
    _QT_IMPORT_ERROR: ImportError | None = error
    QT_AVAILABLE = False
else:
    QObject = _QObject
    QRunnable = _QRunnable
    QThreadPool = _QThreadPool
    Signal = _Signal
    _QT_IMPORT_ERROR = None
    QT_AVAILABLE = True


class QtUnavailableError(RuntimeError):
    """Raised when Qt-backed infrastructure is used without PySide6."""

    def __init__(self) -> None:
        detail = ""
        if _QT_IMPORT_ERROR is not None:
            detail = f" ({_QT_IMPORT_ERROR})"
        super().__init__(
            "PySide6 is required for the background task runner; "
            "install the desktop dependencies before creating a TaskRunner"
            f"{detail}"
        )


def qt_available() -> bool:
    """Return whether the optional PySide6 task adapter can be used."""

    return QT_AVAILABLE


class TaskState(StrEnum):
    """Terminal and in-flight states exposed by :class:`TaskHandle`."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class TaskError:
    """Typed failure event delivered by a background task."""

    exception: Exception
    traceback_text: str

    @property
    def message(self) -> str:
        """Return a useful display message for the original exception."""

        message = str(self.exception).strip()
        return message or self.exception.__class__.__name__

    @property
    def exception_type(self) -> str:
        """Return the module-qualified exception type name for logging."""

        exception_class = self.exception.__class__
        return f"{exception_class.__module__}.{exception_class.__qualname__}"

    @property
    def traceback(self) -> str:
        """Compatibility alias for the captured traceback text."""

        return self.traceback_text


@dataclass(frozen=True, slots=True)
class TaskCancelled:
    """Typed cancellation event delivered when a task stops cooperatively."""

    reason: CancellationRequested


class TaskExecutionError(RuntimeError):
    """Raised by ``TaskHandle.result`` when the operation failed."""

    def __init__(self, failure: TaskError) -> None:
        super().__init__(failure.message)
        self.failure = failure


TaskOperation = Callable[[CancellationToken, ProgressReporter], object]
ResultType = TypeVar("ResultType")


if QT_AVAILABLE:

    class TaskSignals(QObject):  # type: ignore[misc]
        """Qt signals carrying domain progress and typed task event objects.

        Qt's generic ``object`` signal type is intentional: the result type is
        determined by the submitted callable.  The values are still typed at
        the Python boundary as ``ProgressUpdate``, ``ResultType``,
        ``TaskError``, and ``TaskCancelled`` respectively.
        """

        progress = Signal(object)
        result = Signal(object)
        error = Signal(object)
        cancelled = Signal(object)
        finished = Signal()

else:

    class TaskSignals:  # type: ignore[no-redef]
        """Placeholder that gives a clear error when Qt is not installed."""

        def __init__(self) -> None:
            raise QtUnavailableError()


class TaskHandle[ResultType]:
    """Control and observe one submitted operation."""

    def __init__(
        self,
        source: CancellationTokenSource,
        signals: TaskSignals,
    ) -> None:
        self._source = source
        self.signals = signals
        self._state = TaskState.PENDING
        self._state_lock = threading.Lock()
        self._done = threading.Event()
        self._result: ResultType | None = None
        self._failure: TaskError | None = None
        self._cancellation: TaskCancelled | None = None
        self._finished_callbacks: list[Callable[[], None]] = []

    @property
    def token(self) -> CancellationToken:
        """Return the token passed to the operation."""

        return self._source.token

    @property
    def state(self) -> TaskState:
        """Return the current task state."""

        with self._state_lock:
            return self._state

    @property
    def done(self) -> bool:
        """Return whether the task emitted its terminal event."""

        return self._done.is_set()

    @property
    def is_cancelled(self) -> bool:
        """Return whether cancellation has been requested."""

        return self._source.is_cancelled

    @property
    def cancelled(self) -> bool:
        """Alias for :attr:`is_cancelled`."""

        return self.is_cancelled

    def cancel(self) -> bool:
        """Request cooperative cancellation of this task."""

        with self._state_lock:
            if self._state in {
                TaskState.SUCCEEDED,
                TaskState.FAILED,
                TaskState.CANCELLED,
            }:
                return False
            return self._source.cancel()

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for completion and return whether it completed in time."""

        return self._done.wait(timeout)

    def result(self, timeout: float | None = None) -> ResultType:
        """Return the result or raise a typed task failure/cancellation error."""

        if not self.wait(timeout):
            raise TimeoutError("background task did not finish before the timeout")
        with self._state_lock:
            state = self._state
            result = self._result
            failure = self._failure
            cancellation = self._cancellation

        if state is TaskState.SUCCEEDED:
            return cast(ResultType, result)
        if state is TaskState.CANCELLED:
            if cancellation is None:
                raise CancellationRequested()
            raise cancellation.reason
        if state is TaskState.FAILED and failure is not None:
            raise TaskExecutionError(failure)
        raise RuntimeError(f"background task ended in unexpected state {state.value}")

    def _mark_running(self) -> None:
        with self._state_lock:
            if self._state is TaskState.PENDING:
                self._state = TaskState.RUNNING

    def _complete_result(self, result: ResultType) -> None:
        with self._state_lock:
            if self._state in {
                TaskState.SUCCEEDED,
                TaskState.FAILED,
                TaskState.CANCELLED,
            }:
                return
            if self._source.is_cancelled:
                self._cancellation = TaskCancelled(CancellationRequested())
                self._state = TaskState.CANCELLED
                cancellation = self._cancellation
            else:
                self._result = result
                self._state = TaskState.SUCCEEDED
                cancellation = None

        if cancellation is not None:
            _emit_safely(self.signals.cancelled, cancellation)
        else:
            _emit_safely(self.signals.result, result)

    def _complete_error(self, error: Exception, traceback_text: str) -> None:
        with self._state_lock:
            if self._state in {
                TaskState.SUCCEEDED,
                TaskState.FAILED,
                TaskState.CANCELLED,
            }:
                return
            failure = TaskError(error, traceback_text)
            self._failure = failure
            self._state = TaskState.FAILED
        _emit_safely(self.signals.error, failure)

    def _complete_cancelled(self, reason: CancellationRequested) -> None:
        with self._state_lock:
            if self._state in {
                TaskState.SUCCEEDED,
                TaskState.FAILED,
                TaskState.CANCELLED,
            }:
                return
            cancellation = TaskCancelled(reason)
            self._cancellation = cancellation
            self._state = TaskState.CANCELLED
        _emit_safely(self.signals.cancelled, cancellation)

    def _mark_finished(self) -> None:
        with self._state_lock:
            self._done.set()
            callbacks = tuple(self._finished_callbacks)
            self._finished_callbacks.clear()
        _emit_safely(self.signals.finished)
        for callback in callbacks:
            with suppress(Exception):
                callback()

    def _add_finished_callback(self, callback: Callable[[], None]) -> None:
        """Run a lifecycle callback exactly once when this handle finishes."""

        if not callable(callback):
            raise TypeError("finished callback must be callable")
        with self._state_lock:
            if self._done.is_set():
                run_now = True
            else:
                self._finished_callbacks.append(callback)
                run_now = False
        if run_now:
            callback()


if QT_AVAILABLE:

    class _SignalProgressReporter:
        """Validate progress values before delivering them through Qt."""

        def __init__(self, signals: TaskSignals) -> None:
            self._signals = signals

        def report(self, update: ProgressUpdate) -> None:
            if not isinstance(update, ProgressUpdate):
                raise TypeError("progress update must be a ProgressUpdate")
            _emit_safely(self._signals.progress, update)

    class _TaskRunnable(QRunnable):  # type: ignore[misc]
        """QRunnable wrapper that keeps all domain calls off the GUI thread."""

        def __init__(
            self,
            operation: Callable[[CancellationToken, ProgressReporter], ResultType],
            handle: TaskHandle[ResultType],
        ) -> None:
            super().__init__()
            self._operation = operation
            self._handle = handle
            self.setAutoDelete(True)

        def run(self) -> None:
            self._handle._mark_running()
            reporter = _SignalProgressReporter(self._handle.signals)
            try:
                self._handle.token.raise_if_cancelled()
                result = self._operation(self._handle.token, reporter)
                self._handle.token.raise_if_cancelled()
                self._handle._complete_result(result)
            except CancellationRequested as error:
                self._handle._complete_cancelled(error)
            except Exception as error:  # noqa: BLE001 - worker boundary normalizes adapter errors
                self._handle._complete_error(error, traceback.format_exc())
            finally:
                self._handle._mark_finished()

else:

    class _SignalProgressReporter:  # type: ignore[no-redef]
        def __init__(self, signals: TaskSignals) -> None:
            raise QtUnavailableError()

    class _TaskRunnable:  # type: ignore[no-redef]
        def __init__(self, *args: object, **kwargs: object) -> None:
            raise QtUnavailableError()


class TaskRunner:
    """Submit typed synchronous operations to a PySide6 thread pool."""

    def __init__(self, pool: object | None = None) -> None:
        if not QT_AVAILABLE:
            raise QtUnavailableError()
        if pool is None:
            pool = QThreadPool.globalInstance()
        if not hasattr(pool, "start") or not hasattr(pool, "waitForDone"):
            raise TypeError("pool must provide start() and waitForDone()")
        self._pool = cast(QThreadPool, pool)
        self._closed = False
        self._lock = threading.Lock()
        self._handles: set[TaskHandle[Any]] = set()

    def submit(
        self,
        operation: Callable[[CancellationToken, ProgressReporter], ResultType],
        *,
        configure: Callable[[TaskHandle[ResultType]], None] | None = None,
    ) -> TaskHandle[ResultType]:
        """Queue one operation and return its cancellation/result handle.

        ``configure`` is called after the handle and signals are created but
        before the runnable is started.  UI code can use it to connect slots
        without racing a very short operation that finishes immediately.
        """

        if not callable(operation):
            raise TypeError("operation must be callable")
        with self._lock:
            if self._closed:
                raise RuntimeError("cannot submit work after TaskRunner.close()")
            source = CancellationTokenSource()
            signals = TaskSignals()
            handle: TaskHandle[ResultType] = TaskHandle(source, signals)
            self._handles.add(handle)

            def discard_handle() -> None:
                self._discard_handle(handle)

            handle._add_finished_callback(discard_handle)
            if configure is not None:
                try:
                    configure(handle)
                except BaseException:
                    self._handles.discard(handle)
                    raise
            try:
                runnable = _TaskRunnable(operation, handle)
                self._pool.start(runnable)
            except BaseException:
                self._handles.discard(handle)
                raise
            return handle

    def wait_for_done(self, timeout: int | None = None) -> None:
        """Wait for queued work; ``timeout`` is in milliseconds when supplied."""

        if timeout is None:
            self._pool.waitForDone()
        else:
            if timeout < 0:
                raise ValueError("timeout must be non-negative")
            self._pool.waitForDone(timeout)

    def close(self, *, wait: bool = True) -> None:
        """Cancel outstanding work, stop submissions, and optionally wait.

        Cancellation is requested before waiting so queued or in-flight
        operations can release source readers, temporary workspaces, and
        repository transactions cooperatively instead of making shutdown
        depend on an operation's natural completion time.
        """

        with self._lock:
            already_closed = self._closed
            self._closed = True
            handles = tuple(self._handles)
        if not already_closed:
            for handle in handles:
                handle.cancel()
        if wait:
            self.wait_for_done()

    shutdown = close

    def _discard_handle(self, handle: TaskHandle[Any]) -> None:
        with self._lock:
            self._handles.discard(handle)


BackgroundTaskRunner = TaskRunner
WorkerSignals = TaskSignals


class _SignalEmitter(Protocol):
    def emit(self, *arguments: object) -> object:
        """Deliver one Qt signal event."""


def _emit_safely(signal: _SignalEmitter, *arguments: object) -> None:
    """Keep a faulty UI slot from changing a worker's terminal state."""

    try:
        emit = signal.emit
        emit(*arguments)
    except Exception:  # noqa: BLE001 - a faulty UI slot must not strand worker waiters
        # Signal delivery is a UI concern.  The worker must still release its
        # waiters and emit its own terminal state even if a slot is faulty.
        return
