"""Qt adapter for the UI operation-scheduler protocol.

The shared infrastructure runner owns worker execution and cancellation.  The
adapter below adds the UI-specific callback shape and an explicit queued Qt
bridge so callbacks never execute in the worker thread.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any, TypeVar, cast

from ..domain.contracts import DomainOperationError
from ..infrastructure.task_runner import (
    TaskCancelled,
    TaskError,
    TaskHandle,
    TaskRunner,
    TaskSignals,
)
from ..ui.models import (
    CancellationToken,
    OperationCallable,
    OperationHandle,
    OperationScheduler,
    ProgressEvent,
    TaskFailure,
)
from ..ui.qt_compat import QT_AVAILABLE, QtCore, require_qt

ResultType = TypeVar("ResultType")


class _UiProgressReporterAdapter:
    """Validate UI progress events before dispatching them to the UI bridge."""

    def __init__(self, dispatch: Callable[[ProgressEvent], None]) -> None:
        if not callable(dispatch):
            raise TypeError("progress dispatch must be callable")
        self._dispatch = dispatch

    def report(self, update: ProgressEvent) -> None:
        """Publish one concrete UI progress event through the scheduler."""

        if not isinstance(update, ProgressEvent):
            raise TypeError("progress update must be a ProgressEvent")
        self._dispatch(update)


if QT_AVAILABLE:

    class _QueuedCallbackBridge(QtCore.QObject):  # type: ignore[misc]
        """Deliver one task's callbacks on the QObject's owning thread.

        ``TaskRunner`` signals carry domain ``ProgressUpdate`` values.  Facade
        operations, however, receive the UI-level ``ProgressEvent`` reporter
        from :class:`OperationCallable`.  The dedicated signal below carries
        those UI events without sending them through the domain-only task
        reporter, while retaining queued delivery to the QObject's thread.
        """

        ui_progress = QtCore.Signal(object)

        def __init__(
            self,
            owner: QtOperationScheduler,
            *,
            on_progress: Callable[[ProgressEvent], None],
            on_result: Callable[[object], None],
            on_error: Callable[[TaskFailure], None],
            on_cancelled: Callable[[], None],
        ) -> None:
            super().__init__()
            self._owner = owner
            self._on_progress_callback = on_progress
            self._on_result_callback = on_result
            self._on_error_callback = on_error
            self._on_cancelled_callback = on_cancelled

        def attach(self, signals: TaskSignals) -> None:
            """Connect task signals using an explicit queued connection."""

            queued = QtCore.Qt.ConnectionType.QueuedConnection
            self.ui_progress.connect(self._receive_ui_progress, queued)
            signals.progress.connect(self._receive_progress, queued)
            signals.result.connect(self._receive_result, queued)
            signals.error.connect(self._receive_error, queued)
            signals.cancelled.connect(self._receive_cancelled, queued)
            signals.finished.connect(self._receive_finished, queued)

        def publish_ui_progress(self, update: ProgressEvent) -> None:
            """Queue one UI progress event from a worker thread."""

            self.ui_progress.emit(update)

        @QtCore.Slot(object)  # type: ignore[untyped-decorator]
        def _receive_ui_progress(self, update: object) -> None:
            try:
                if not isinstance(update, ProgressEvent):
                    raise TypeError("UI progress signal did not contain ProgressEvent")
                self._on_progress_callback(update)
            except Exception:  # noqa: BLE001 - isolate faulty UI callbacks
                return

        @QtCore.Slot(object)  # type: ignore[untyped-decorator]
        def _receive_progress(self, update: object) -> None:
            try:
                progress = _progress_event(update)
                self._on_progress_callback(progress)
            except Exception:  # noqa: BLE001 - isolate faulty UI callbacks
                # UI callbacks are outside the worker's terminal-state
                # boundary.  A stale or faulty listener must not strand a
                # task handle or prevent later callbacks from being queued.
                return

        @QtCore.Slot(object)  # type: ignore[untyped-decorator]
        def _receive_result(self, result: object) -> None:
            try:
                self._on_result_callback(result)
            except Exception:  # noqa: BLE001 - isolate faulty UI callbacks
                return

        @QtCore.Slot(object)  # type: ignore[untyped-decorator]
        def _receive_error(self, failure: object) -> None:
            try:
                if not isinstance(failure, TaskError):
                    raise TypeError("task error signal did not contain TaskError")
                self._on_error_callback(_task_failure(failure))
            except Exception:  # noqa: BLE001 - isolate faulty UI callbacks
                return

        @QtCore.Slot(object)  # type: ignore[untyped-decorator]
        def _receive_cancelled(self, cancellation: object) -> None:
            try:
                if not isinstance(cancellation, TaskCancelled):
                    raise TypeError("task cancellation signal did not contain TaskCancelled")
                self._on_cancelled_callback()
            except Exception:  # noqa: BLE001 - isolate faulty UI callbacks
                return

        @QtCore.Slot()  # type: ignore[untyped-decorator]
        def _receive_finished(self) -> None:
            self._owner._release_bridge(self)


else:

    class _QueuedCallbackBridge:  # type: ignore[no-redef]
        """Import-safe placeholder when PySide6 is not installed."""

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            require_qt()

        def publish_ui_progress(self, update: ProgressEvent) -> None:
            del update
            require_qt()


class QtOperationScheduler(OperationScheduler):
    """Adapt :class:`TaskRunner` to the controller's scheduler contract."""

    def __init__(self, runner: TaskRunner | None = None) -> None:
        require_qt()
        self._runner = runner if runner is not None else TaskRunner()
        self._bridges: set[_QueuedCallbackBridge] = set()
        self._lock = threading.Lock()
        self._closed = False

    def submit(
        self,
        operation: OperationCallable[ResultType],
        *,
        on_progress: Callable[[ProgressEvent], None],
        on_result: Callable[[ResultType], None],
        on_error: Callable[[TaskFailure], None],
        on_cancelled: Callable[[], None],
    ) -> OperationHandle:
        """Queue one operation and marshal every callback to the UI thread."""

        if not callable(operation):
            raise TypeError("operation must be callable")
        with self._lock:
            if self._closed:
                raise RuntimeError("cannot submit work after the scheduler is closed")
            bridge = _QueuedCallbackBridge(
                self,
                on_progress=on_progress,
                on_result=cast(Callable[[object], None], on_result),
                on_error=on_error,
                on_cancelled=on_cancelled,
            )
            self._bridges.add(bridge)

            def configure(handle: TaskHandle[object]) -> None:
                bridge.attach(handle.signals)

            def run_operation(cancellation: CancellationToken, _domain_progress: Any) -> ResultType:
                del _domain_progress
                return operation(
                    cancellation,
                    _UiProgressReporterAdapter(bridge.publish_ui_progress),
                )

            try:
                handle = self._runner.submit(
                    run_operation,
                    configure=configure,
                )
            except BaseException:
                self._bridges.discard(bridge)
                raise
            return handle

    def wait_for_done(self, timeout: int | None = None) -> None:
        """Wait for worker completion; ``timeout`` is in milliseconds."""

        self._runner.wait_for_done(timeout)

    def close(self, *, wait: bool = True) -> None:
        """Stop accepting operations and optionally wait for workers."""

        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._runner.close(wait=wait)

    shutdown = close

    def _release_bridge(self, bridge: _QueuedCallbackBridge) -> None:
        with self._lock:
            self._bridges.discard(bridge)


QtTaskRunnerAdapter = QtOperationScheduler
QtTaskScheduler = QtOperationScheduler


def _progress_event(update: object) -> ProgressEvent:
    """Convert a domain progress value into the UI-neutral event type."""

    from ..domain.models import ProgressUpdate

    if not isinstance(update, ProgressUpdate):
        raise TypeError("progress signal did not contain ProgressUpdate")
    return ProgressEvent(
        stage=update.stage.value,
        completed=update.completed,
        total=update.total,
        message=update.message,
        current_page_index=update.current_page_index,
    )


def _task_failure(failure: TaskError) -> TaskFailure:
    """Map a worker exception to the UI's stable failure value."""

    error = failure.exception
    if isinstance(error, DomainOperationError):
        code = error.error_code.value
    else:
        code = "operation_failed"
    return TaskFailure(message=failure.message, code=code, detail=failure.traceback_text)


__all__ = ["QtOperationScheduler", "QtTaskRunnerAdapter", "QtTaskScheduler"]
