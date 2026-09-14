"""Immutable values used by the desktop multi-book conversion queue.

The UI receives immutable queue snapshots and sends small commands to the
queue controller. It does not expose project-session, page-review, chapter,
autosave, or export-wizard state.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class QueueState(StrEnum):
    """Stable state of the controller-independent conversion queue."""

    IDLE = "idle"
    READING_METADATA = "reading_metadata"
    RUNNING = "running"
    WAITING_CONFLICT = "waiting_conflict"
    CANCELLING = "cancelling"
    COMPLETED = "completed"
    CLOSED = "closed"


class QueueItemStatus(StrEnum):
    """User-visible state of one queued PDF."""

    PENDING = "pending"
    READING_METADATA = "reading_metadata"
    READY = "ready"
    RUNNING = "running"
    WAITING_CONFLICT = "waiting_conflict"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"


# Readable spelling for integrations that call an item's status its state.
QueueItemState = QueueItemStatus


class CoverChoiceKind(StrEnum):
    """Cover policy stored with a queue item."""

    FIRST_PAGE = "first_page"
    DEFAULT_FIRST_PAGE = "first_page"
    CUSTOM = "custom"
    NONE = "none"
    NO_COVER = "none"


@dataclass(frozen=True, slots=True)
class CoverChoice:
    """Immutable selected-cover value.

    Custom bytes remain in memory until the active item is exported. They are
    never written to a remembered location or a recovery record.
    """

    kind: CoverChoiceKind = CoverChoiceKind.FIRST_PAGE
    data: bytes | None = None
    mime_type: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, CoverChoiceKind):
            raise TypeError("kind must be a CoverChoiceKind")
        if self.kind is CoverChoiceKind.CUSTOM:
            if type(self.data) is not bytes or not self.data:
                raise ValueError("custom cover data must be non-empty bytes")
            if not isinstance(self.mime_type, str) or not self.mime_type.strip():
                raise ValueError("custom cover mime_type must be a non-empty string")
        elif self.data is not None or self.mime_type is not None:
            raise ValueError("only a custom cover may carry image data")

    @classmethod
    def first_page(cls) -> CoverChoice:
        """Select the analyzer's distinct full-resolution first-page cover."""

        return cls(CoverChoiceKind.FIRST_PAGE)

    @classmethod
    def custom(cls, data: bytes, mime_type: str) -> CoverChoice:
        """Select a validated-in-memory custom JPEG or PNG cover."""

        return cls(CoverChoiceKind.CUSTOM, data=data, mime_type=mime_type)

    @classmethod
    def no_cover(cls) -> CoverChoice:
        """Disable cover output for this item."""

        return cls(CoverChoiceKind.NONE)

    @property
    def is_custom(self) -> bool:
        """Return whether this choice owns standalone image bytes."""

        return self.kind is CoverChoiceKind.CUSTOM


@dataclass(frozen=True, slots=True)
class CoverPreview:
    """Bounded PNG preview generated only when the UI asks for it."""

    data: bytes
    mime_type: str = "image/png"

    def __post_init__(self) -> None:
        if type(self.data) is not bytes or not self.data:
            raise ValueError("cover preview data must be non-empty bytes")
        if self.mime_type.strip().lower() != "image/png":
            raise ValueError("cover previews must be PNG bytes")


@dataclass(frozen=True, slots=True)
class QueueItemError:
    """Stable, actionable failure attached to one queue item."""

    code: str
    message: str
    guidance: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.code, str) or not self.code.strip():
            raise ValueError("error code must be a non-empty string")
        if not isinstance(self.message, str) or not self.message.strip():
            raise ValueError("error message must be a non-empty string")
        if self.guidance is not None and (
            not isinstance(self.guidance, str) or not self.guidance.strip()
        ):
            raise ValueError("error guidance must be a non-empty string or None")

    @property
    def error_code(self) -> str:
        """Alias for integrations that use the domain's longer field name."""

        return self.code

    @property
    def error_message(self) -> str:
        """Alias for integrations that use the domain's longer field name."""

        return self.message


@dataclass(frozen=True, slots=True)
class QueueProgress:
    """UI-neutral progress for the currently active queue item."""

    stage: str
    completed: int
    total: int
    message: str = ""
    current_page_index: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.stage, str) or not self.stage.strip():
            raise ValueError("progress stage must be a non-empty string")
        if type(self.completed) is not int or self.completed < 0:
            raise ValueError("progress completed must be a non-negative integer")
        if type(self.total) is not int or self.total < 0:
            raise ValueError("progress total must be a non-negative integer")
        if self.total and self.completed > self.total:
            raise ValueError("progress completed must not exceed total")
        if not isinstance(self.message, str):
            raise TypeError("progress message must be a string")
        if self.current_page_index is not None and (
            type(self.current_page_index) is not int or self.current_page_index < 0
        ):
            raise ValueError("current_page_index must be a non-negative integer or None")

    @property
    def fraction(self) -> float | None:
        """Return a bounded fraction, or ``None`` for indeterminate work."""

        if self.total == 0:
            return None
        return min(1.0, self.completed / self.total)


@dataclass(frozen=True, slots=True)
class QueueItemView:
    """Immutable row model consumed by a queue UI."""

    item_id: str
    source_path: str
    canonical_source_path: str
    status: QueueItemStatus = QueueItemStatus.PENDING
    title: str = ""
    author: str = "Unknown"
    language: str = "en"
    cover: CoverChoice = field(default_factory=CoverChoice.first_page)
    source_fingerprint: object | None = None
    output_path: str | None = None
    error: QueueItemError | None = None
    progress: QueueProgress | None = None
    operation_id: str | None = None
    metadata_loaded: bool = False

    def __post_init__(self) -> None:
        for value, field_name in (
            (self.item_id, "item_id"),
            (self.source_path, "source_path"),
            (self.canonical_source_path, "canonical_source_path"),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be a non-empty string")
        if not isinstance(self.status, QueueItemStatus):
            raise TypeError("status must be a QueueItemStatus")
        for value, field_name in (
            (self.title, "title"),
            (self.author, "author"),
            (self.language, "language"),
        ):
            if not isinstance(value, str):
                raise TypeError(f"{field_name} must be a string")
        if not isinstance(self.cover, CoverChoice):
            raise TypeError("cover must be a CoverChoice")
        if self.output_path is not None and not isinstance(self.output_path, str):
            raise TypeError("output_path must be a string or None")
        if self.error is not None and not isinstance(self.error, QueueItemError):
            raise TypeError("error must be a QueueItemError or None")
        if self.progress is not None and not isinstance(self.progress, QueueProgress):
            raise TypeError("progress must be a QueueProgress or None")
        if self.operation_id is not None and not isinstance(self.operation_id, str):
            raise TypeError("operation_id must be a string or None")
        if type(self.metadata_loaded) is not bool:
            raise TypeError("metadata_loaded must be a boolean")

    @property
    def source(self) -> str:
        """Short alias for the selected source path."""

        return self.source_path

    @property
    def error_code(self) -> str | None:
        """Return the stable failure code, when this item failed."""

        return None if self.error is None else self.error.code

    @property
    def error_message(self) -> str | None:
        """Return the stable failure message, when this item failed."""

        return None if self.error is None else self.error.message

    @property
    def failure_reason(self) -> str | None:
        """UI wording for a visible per-item failure reason."""

        return self.error_message

    @property
    def guidance(self) -> str | None:
        """Return repair guidance associated with a failure."""

        return None if self.error is None else self.error.guidance

    @property
    def is_terminal(self) -> bool:
        """Return whether this row will not be processed by the current run."""

        return self.status in {
            QueueItemStatus.COMPLETED,
            QueueItemStatus.FAILED,
            QueueItemStatus.CANCELLED,
            QueueItemStatus.SKIPPED,
        }


@dataclass(frozen=True, slots=True)
class RejectedSourceView:
    """Reason one selected path was not admitted to the queue."""

    source_path: str
    code: str
    message: str

    def __post_init__(self) -> None:
        if not isinstance(self.source_path, str) or not self.source_path.strip():
            raise ValueError("source_path must be a non-empty string")
        if not isinstance(self.code, str) or not self.code.strip():
            raise ValueError("code must be a non-empty string")
        if not isinstance(self.message, str) or not self.message.strip():
            raise ValueError("message must be a non-empty string")

    @property
    def path(self) -> str:
        """Alias used by drop/import presenters."""

        return self.source_path


class ConflictAction(StrEnum):
    """Explicit resolution for an existing EPUB destination."""

    REPLACE = "replace"
    SKIP = "skip"
    CANCEL = "cancel"


ConflictResolution = ConflictAction


@dataclass(frozen=True, slots=True)
class QueueConflict:
    """Typed pause state emitted before a destination can be replaced."""

    item_id: str
    operation_id: str
    source_path: str
    output_path: str
    actions: tuple[ConflictAction, ...] = (
        ConflictAction.REPLACE,
        ConflictAction.SKIP,
        ConflictAction.CANCEL,
    )

    def __post_init__(self) -> None:
        for value, field_name in (
            (self.item_id, "item_id"),
            (self.operation_id, "operation_id"),
            (self.source_path, "source_path"),
            (self.output_path, "output_path"),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be a non-empty string")
        actions = tuple(self.actions)
        if not actions or not all(isinstance(action, ConflictAction) for action in actions):
            raise ValueError("actions must contain ConflictAction values")
        object.__setattr__(self, "actions", actions)


ConflictState = QueueConflict


@dataclass(frozen=True, slots=True)
class QueueSnapshot:
    """Complete immutable state published by the queue service."""

    state: QueueState = QueueState.IDLE
    items: tuple[QueueItemView, ...] = field(default_factory=tuple)
    rejected: tuple[RejectedSourceView, ...] = field(default_factory=tuple)
    export_folder: str | None = None
    active_item_id: str | None = None
    active_operation_id: str | None = None
    conflict: QueueConflict | None = None
    close_ready: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.state, QueueState):
            raise TypeError("state must be a QueueState")
        items = tuple(self.items)
        rejected = tuple(self.rejected)
        if not all(isinstance(item, QueueItemView) for item in items):
            raise TypeError("items must contain only QueueItemView values")
        if not all(isinstance(item, RejectedSourceView) for item in rejected):
            raise TypeError("rejected must contain only RejectedSourceView values")
        if len({item.item_id for item in items}) != len(items):
            raise ValueError("queue item IDs must be unique")
        if self.export_folder is not None and not isinstance(self.export_folder, str):
            raise TypeError("export_folder must be a string or None")
        if self.active_item_id is not None and not isinstance(self.active_item_id, str):
            raise TypeError("active_item_id must be a string or None")
        if self.active_operation_id is not None and not isinstance(self.active_operation_id, str):
            raise TypeError("active_operation_id must be a string or None")
        if self.conflict is not None and not isinstance(self.conflict, QueueConflict):
            raise TypeError("conflict must be a QueueConflict or None")
        if type(self.close_ready) is not bool:
            raise TypeError("close_ready must be a boolean")
        object.__setattr__(self, "items", items)
        object.__setattr__(self, "rejected", rejected)

    @property
    def status(self) -> QueueState:
        """Alias for code that calls the queue state a status."""

        return self.state

    @property
    def running(self) -> bool:
        """Return whether work is active or paused for conflict resolution."""

        return self.state in {
            QueueState.READING_METADATA,
            QueueState.RUNNING,
            QueueState.WAITING_CONFLICT,
            QueueState.CANCELLING,
        }

    @property
    def editing_frozen(self) -> bool:
        """Return whether row edits and destination changes are disabled."""

        return self.running

    @property
    def frozen(self) -> bool:
        """Short alias for :attr:`editing_frozen`."""

        return self.editing_frozen

    @property
    def completed_outputs(self) -> tuple[str, ...]:
        """Return committed output paths in queue order."""

        return tuple(
            item.output_path
            for item in self.items
            if item.status is QueueItemStatus.COMPLETED and item.output_path is not None
        )

    @property
    def failed_items(self) -> tuple[QueueItemView, ...]:
        """Return only rows eligible for retry."""

        return tuple(item for item in self.items if item.status is QueueItemStatus.FAILED)

    @property
    def pending_items(self) -> tuple[QueueItemView, ...]:
        """Return rows not yet completed or skipped."""

        return tuple(
            item
            for item in self.items
            if item.status
            in {
                QueueItemStatus.PENDING,
                QueueItemStatus.READY,
                QueueItemStatus.CANCELLED,
                QueueItemStatus.WAITING_CONFLICT,
            }
        )


# Queue-facing aliases keep the public vocabulary independent of the
# implementation's chosen noun while remaining one runtime type each.
QueueItem = QueueItemView
QueueConflictState = QueueConflict
QueueRejection = RejectedSourceView
QueueUiState = QueueSnapshot


__all__ = [
    "ConflictAction",
    "ConflictResolution",
    "ConflictState",
    "CoverChoice",
    "CoverChoiceKind",
    "CoverPreview",
    "QueueConflict",
    "QueueConflictState",
    "QueueItem",
    "QueueItemError",
    "QueueItemState",
    "QueueItemStatus",
    "QueueItemView",
    "QueueProgress",
    "QueueRejection",
    "QueueSnapshot",
    "QueueState",
    "QueueUiState",
    "RejectedSourceView",
]
