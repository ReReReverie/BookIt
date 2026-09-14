"""Qt-free controller for the multi-book conversion queue.

The queue application service owns conversion state and worker lifetime.  This
module deliberately contains no PDF, EPUB, persistence, or Qt code: it only
normalises user input, forwards commands to the queue facade, and republishes
immutable snapshots to the view.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from os import PathLike
from typing import Any, TypeGuard

from .models import (
    ConflictAction,
    CoverChoice,
    CoverPreview,
    QueueItemView,
    QueueSnapshot,
)

QueueListener = Callable[[QueueSnapshot], None]


class MainWindowController:
    """Coordinate the desktop widgets with ``QueueApplicationFacade``.

    The controller stores only the latest immutable queue snapshot and the
    selected row identifier. All mutations, validation, background work,
    conflict handling, and cleanup remain inside the facade. Keeping this
    boundary small makes the workflow straightforward to exercise headlessly.
    """

    def __init__(self, facade: Any) -> None:
        if facade is None:
            raise TypeError("facade is required")
        for method_name in ("snapshot", "subscribe"):
            if not callable(getattr(facade, method_name, None)):
                raise TypeError(f"facade must provide {method_name}()")

        snapshot = facade.snapshot()
        self._validate_snapshot(snapshot)
        self._facade = facade
        self._snapshot: QueueSnapshot = snapshot
        self._selected_item_id: str | None = (
            snapshot.items[0].item_id if snapshot.items else None
        )
        self._listeners: list[QueueListener] = []
        self._closed = False
        self._last_error: str | None = None
        self._unsubscribe_facade = facade.subscribe(self._on_facade_snapshot)

    @property
    def facade(self) -> Any:
        """Return the queue facade used by this controller."""

        return self._facade

    @property
    def snapshot(self) -> QueueSnapshot:
        """Return the latest immutable queue state."""

        return self._snapshot

    @property
    def state(self) -> QueueSnapshot:
        """Readable compatibility alias for callers that call state a state."""

        return self._snapshot

    @property
    def selected_item_id(self) -> str | None:
        """Return the selected queue row, if one exists."""

        return self._selected_item_id

    @property
    def selected_item(self) -> QueueItemView | None:
        """Return the selected immutable row, if one exists."""

        if self._selected_item_id is None:
            return None
        return next(
            (item for item in self._snapshot.items if item.item_id == self._selected_item_id),
            None,
        )

    @property
    def last_error(self) -> str | None:
        """Return the latest command error suitable for a status label."""

        return self._last_error

    @property
    def editing_frozen(self) -> bool:
        """Return whether queue work currently freezes mutable controls."""

        return self._snapshot.editing_frozen

    @property
    def is_closed(self) -> bool:
        """Return whether the facade has been closed by this controller."""

        return self._closed

    def subscribe(self, listener: QueueListener) -> Callable[[], None]:
        """Subscribe to snapshots and return an idempotent unsubscribe callback."""

        if not callable(listener):
            raise TypeError("listener must be callable")
        self._listeners.append(listener)

        def unsubscribe() -> None:
            try:
                self._listeners.remove(listener)
            except ValueError:
                return

        return unsubscribe

    def select_item(self, item_id: str | None) -> QueueSnapshot:
        """Select one queue row without changing application state."""

        if item_id is not None and not isinstance(item_id, str):
            raise TypeError("item_id must be a string or None")
        if item_id is not None and not any(
            item.item_id == item_id for item in self._snapshot.items
        ):
            raise ValueError(f"unknown queue item: {item_id}")
        if item_id == self._selected_item_id:
            return self._snapshot
        self._selected_item_id = item_id
        self._notify_listeners()
        return self._snapshot

    def add_sources(self, paths: Iterable[str | PathLike[str]]) -> QueueSnapshot:
        """Add selected or dropped paths, preserving facade rejection details."""

        normalised = _normalise_paths(paths)
        if not normalised:
            raise ValueError("select at least one source file")
        return self._invoke("add_sources", normalised)

    # These names make signal wiring and small integrations self-documenting.
    add_files = add_sources
    import_sources = add_sources

    def handle_drop(self, paths: Iterable[str | PathLike[str]]) -> QueueSnapshot:
        """Handle a multi-file drop through the same queue admission boundary."""

        return self.add_sources(paths)

    def set_export_folder(self, path: str | PathLike[str]) -> QueueSnapshot:
        """Select the destination folder for all queued EPUBs."""

        if isinstance(path, bytes) or not isinstance(path, (str, PathLike)):
            raise TypeError("export folder must be a path-like value")
        normalised = str(path).strip()
        if not normalised:
            raise ValueError("export folder must not be empty")
        return self._invoke("set_export_folder", normalised)

    def update_item(
        self,
        item_id: str,
        *,
        title: str | None = None,
        author: str | None = None,
        language: str | None = None,
        cover: CoverChoice | None = None,
    ) -> QueueSnapshot:
        """Apply selected-book metadata or cover changes through the facade."""

        if not isinstance(item_id, str) or not item_id.strip():
            raise ValueError("item_id must be a non-empty string")
        if cover is not None and not isinstance(cover, CoverChoice):
            raise TypeError("cover must be a CoverChoice or None")
        for value, field_name in (
            (title, "title"),
            (author, "author"),
            (language, "language"),
        ):
            if value is not None and not isinstance(value, str):
                raise TypeError(f"{field_name} must be a string or None")
        return self._invoke(
            "update_item",
            item_id,
            title=title,
            author=author,
            language=language,
            cover=cover,
        )

    def update_selected_item(
        self,
        *,
        title: str | None = None,
        author: str | None = None,
        language: str | None = None,
        cover: CoverChoice | None = None,
    ) -> QueueSnapshot:
        """Update the selected row, or leave the queue unchanged when empty."""

        if self._selected_item_id is None:
            return self._snapshot
        return self.update_item(
            self._selected_item_id,
            title=title,
            author=author,
            language=language,
            cover=cover,
        )

    def remove_item(self, item_id: str | None = None) -> QueueSnapshot:
        """Remove a queued source while the queue is idle."""

        target = self._selected_item_id if item_id is None else item_id
        if target is None:
            return self._snapshot
        if not isinstance(target, str) or not target.strip():
            raise ValueError("item_id must be a non-empty string")
        return self._invoke("remove_item", target)

    def start(self) -> QueueSnapshot:
        """Start sequential metadata reading and conversion."""

        return self._invoke("start")

    def retry_failed(self) -> QueueSnapshot:
        """Retry only rows with a terminal failed status."""

        return self._invoke("retry_failed")

    def cancel(self) -> QueueSnapshot:
        """Request cooperative cancellation from the queue facade."""

        return self._invoke("cancel")

    def resolve_conflict(
        self,
        item_id: str,
        operation_id: str,
        action: ConflictAction,
    ) -> QueueSnapshot:
        """Resolve the currently displayed overwrite conflict."""

        if not isinstance(action, ConflictAction):
            raise TypeError("action must be a ConflictAction")
        if not isinstance(item_id, str) or not item_id.strip():
            raise ValueError("item_id must be a non-empty string")
        if not isinstance(operation_id, str) or not operation_id.strip():
            raise ValueError("operation_id must be a non-empty string")
        return self._invoke("resolve_conflict", item_id, operation_id, action)

    def preview_cover(self, item_id: str | None = None) -> CoverPreview:
        """Request one selected item's cover preview on demand."""

        target = self._selected_item_id if item_id is None else item_id
        if not isinstance(target, str) or not target.strip():
            raise ValueError("item_id must be a non-empty string")
        preview = self._facade.preview_cover(target)
        if not isinstance(preview, CoverPreview):
            raise TypeError("preview_cover must return CoverPreview")
        self._last_error = None
        return preview

    def clear_error(self) -> None:
        """Clear a local command error and refresh subscribers."""

        if self._last_error is None:
            return
        self._last_error = None
        self._notify_listeners()

    def close(self, *, wait: bool = True) -> None:
        """Cancel active work, close the facade, and detach listeners safely."""

        if self._closed:
            return
        self._closed = True
        try:
            if self._snapshot.running:
                try:
                    self._facade.cancel()
                except Exception as error:  # noqa: BLE001 - continue shutdown cleanup
                    self._last_error = _friendly_error(error)
            self._facade.close(wait=wait)
        finally:
            unsubscribe = self._unsubscribe_facade
            self._unsubscribe_facade = None
            if callable(unsubscribe):
                unsubscribe()

    shutdown = close

    def _invoke(self, method_name: str, *args: object, **kwargs: object) -> QueueSnapshot:
        if self._closed:
            raise RuntimeError("the queue controller is closed")
        method = getattr(self._facade, method_name, None)
        if not callable(method):
            raise TypeError(f"facade must provide {method_name}()")
        try:
            snapshot = method(*args, **kwargs)
            self._validate_snapshot(snapshot)
        except Exception as error:  # noqa: BLE001 - a UI boundary needs a visible error
            self._last_error = _friendly_error(error)
            self._notify_listeners()
            return self._snapshot
        self._last_error = None
        self._accept_snapshot(snapshot)
        return self._snapshot

    def _on_facade_snapshot(self, snapshot: QueueSnapshot) -> None:
        """Receive worker-safe immutable state from the queue service."""

        try:
            self._validate_snapshot(snapshot)
        except (TypeError, ValueError) as error:
            self._last_error = _friendly_error(error)
            self._notify_listeners()
            return
        self._last_error = None
        self._accept_snapshot(snapshot)

    def _accept_snapshot(self, snapshot: QueueSnapshot) -> None:
        self._snapshot = snapshot
        item_ids = {item.item_id for item in snapshot.items}
        if self._selected_item_id not in item_ids:
            self._selected_item_id = snapshot.items[0].item_id if snapshot.items else None
        self._notify_listeners()

    def _notify_listeners(self) -> None:
        for listener in tuple(self._listeners):
            try:
                listener(self._snapshot)
            except Exception as error:  # noqa: BLE001 - isolate stale UI listeners
                # A stale widget listener must not strand queue state or hide
                # later updates from other observers.
                self._last_error = _friendly_error(error)

    @staticmethod
    def _validate_snapshot(snapshot: object) -> TypeGuard[QueueSnapshot]:
        if not isinstance(snapshot, QueueSnapshot):
            raise TypeError("queue facade methods must return QueueSnapshot")
        return True


QueueController = MainWindowController


def _normalise_paths(paths: Iterable[str | PathLike[str]]) -> tuple[str, ...]:
    if isinstance(paths, (str, bytes)):
        raise TypeError("source paths must be an iterable of path-like values")
    normalised: list[str] = []
    try:
        iterator = iter(paths)
    except TypeError as error:
        raise TypeError("source paths must be an iterable of path-like values") from error
    for path in iterator:
        if isinstance(path, bytes) or not isinstance(path, (str, PathLike)):
            raise TypeError("source paths must contain only strings or path-like values")
        value = str(path).strip()
        if value:
            normalised.append(value)
    return tuple(normalised)


def _friendly_error(error: Exception) -> str:
    message = str(error).strip()
    return message or error.__class__.__name__


__all__ = ["MainWindowController", "QueueController", "QueueListener"]
