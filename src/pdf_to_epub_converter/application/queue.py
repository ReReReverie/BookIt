"""Serialized multi-source PDF conversion queue application service."""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, cast

from ..analysis.artifact import AnalysisAsset, PdfAnalysisArtifact, stage_analysis_assets
from ..analysis.rendering import create_cover_thumbnail, validate_custom_cover
from ..domain.contracts import (
    AssetTransaction,
    CancellationRequested,
    EpubExporter,
    EpubValidator,
    ProjectAnalyzer,
    ProjectRepository,
    SourceChangedError,
    SourceMissingError,
)
from ..domain.models import (
    AnalysisOptions,
    ExportOptions,
    ExportResult,
    OperationErrorCode,
    OperationStatus,
    RelinkOutcome,
    SourceFingerprint,
)
from ..infrastructure.cancellation import CancellationTokenSource
from ..persistence.sources import fingerprint_source
from ..ui.models import (
    ConflictAction,
    CoverChoice,
    CoverChoiceKind,
    CoverPreview,
    QueueConflict,
    QueueItemError,
    QueueItemStatus,
    QueueItemView,
    QueueProgress,
    QueueSnapshot,
    QueueState,
    RejectedSourceView,
)


@dataclass(frozen=True, slots=True)
class QueueDependencies:
    """Adapters required by :class:`QueueApplicationFacade`."""

    analyzer: ProjectAnalyzer
    exporter: EpubExporter
    validator: EpubValidator
    repository: ProjectRepository
    metadata_reader: Any | None = None


@dataclass(frozen=True, slots=True)
class _MetadataValue:
    fingerprint: SourceFingerprint | None
    title: str
    author: str
    language: str


@dataclass(slots=True)
class _QueueItem:
    item_id: str
    source_path: str
    canonical_source_path: str
    status: QueueItemStatus = QueueItemStatus.READING_METADATA
    title: str = ""
    author: str = "Unknown"
    language: str = "en"
    cover: CoverChoice = field(default_factory=CoverChoice.first_page)
    source_fingerprint: SourceFingerprint | None = None
    output_path: str | None = None
    error: QueueItemError | None = None
    progress: QueueProgress | None = None
    operation_id: str | None = None
    metadata_loaded: bool = False
    title_overridden: bool = False
    author_overridden: bool = False
    language_overridden: bool = False
    cover_overridden: bool = False
    last_analyzed_cover_data: bytes | None = None
    last_analyzed_cover_mime: str | None = None
    cached_cover_preview: CoverPreview | None = None


class _QueueProgressReporter:
    """Translate domain progress values into immutable queue progress."""

    def __init__(self, facade: QueueApplicationFacade, item_id: str, operation_id: str) -> None:
        self._facade = facade
        self._item_id = item_id
        self._operation_id = operation_id

    def report(self, update: object) -> None:
        stage = getattr(update, "stage", "conversion")
        stage_value = getattr(stage, "value", stage)
        completed = getattr(update, "completed", 0)
        total = getattr(update, "total", 0)
        message = getattr(update, "message", "")
        current_page_index = getattr(update, "current_page_index", None)
        if not isinstance(stage_value, str):
            stage_value = str(stage_value)
        if type(completed) is not int or completed < 0:
            completed = 0
        if type(total) is not int or total < 0:
            total = 0
        if total and completed > total:
            completed = total
        if not isinstance(message, str):
            message = str(message)
        try:
            progress = QueueProgress(
                stage=stage_value,
                completed=completed,
                total=total,
                message=message,
                current_page_index=current_page_index,
            )
        except (TypeError, ValueError):
            return
        self._facade._set_progress(self._item_id, self._operation_id, progress)


class QueueApplicationFacade:
    """Own queue state and one serialized metadata/conversion worker lane."""

    def __init__(self, dependencies: QueueDependencies) -> None:
        if not isinstance(dependencies, QueueDependencies):
            raise TypeError("dependencies must be QueueDependencies")
        for value, name in (
            (dependencies.analyzer, "analyzer"),
            (dependencies.exporter, "exporter"),
            (dependencies.validator, "validator"),
            (dependencies.repository, "repository"),
        ):
            if value is None:
                raise TypeError(f"{name} is required")

        self._dependencies = dependencies
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._items: list[_QueueItem] = []
        self._items_by_id: dict[str, _QueueItem] = {}
        self._rejected: list[RejectedSourceView] = []
        self._export_folder: str | None = None
        self._state = QueueState.IDLE
        self._active_item_id: str | None = None
        self._active_operation_id: str | None = None
        self._active_project_id: str | None = None
        self._conflict: QueueConflict | None = None
        self._conflict_action: ConflictAction | None = None
        self._cancel_source: CancellationTokenSource | None = None
        self._metadata_pending = 0
        self._run_requested = False
        self._include_cancelled_in_run = False
        self._queue_future: Future[Any] | None = None
        self._listeners: list[Callable[[QueueSnapshot], None]] = []
        self._executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="pdf-to-epub-queue",
        )
        self._closed = False
        self._close_ready = True

    def snapshot(self) -> QueueSnapshot:
        """Return the latest immutable queue state."""

        with self._lock:
            return self._snapshot_locked()

    def subscribe(self, listener: Callable[[QueueSnapshot], None]) -> Callable[[], None]:
        """Subscribe to immutable snapshots and return an idempotent remover."""

        if not callable(listener):
            raise TypeError("listener must be callable")
        with self._lock:
            self._listeners.append(listener)
        removed = False
        remove_lock = threading.Lock()

        def unsubscribe() -> None:
            nonlocal removed
            with remove_lock:
                if removed:
                    return
                removed = True
            with self._lock:
                try:
                    self._listeners.remove(listener)
                except ValueError:
                    pass

        return unsubscribe

    def add_sources(self, paths: Iterable[str | os.PathLike[str]]) -> QueueSnapshot:
        """Admit PDF files and enqueue one lightweight metadata read per file."""

        if isinstance(paths, (str, bytes)):
            raise TypeError("source paths must be an iterable of path-like values")
        try:
            candidates = tuple(paths)
        except TypeError as error:
            raise TypeError("source paths must be an iterable of path-like values") from error

        with self._lock:
            self._ensure_open_locked()
            self._ensure_editable_locked()
            known_paths = {item.canonical_source_path for item in self._items}
            accepted: list[_QueueItem] = []
            for raw_path in candidates:
                rejected = self._admission_rejection(raw_path, known_paths)
                if rejected is not None:
                    self._rejected.append(rejected)
                    continue
                display_path, canonical_path = _normalise_source_path(raw_path)
                known_paths.add(canonical_path)
                item = _QueueItem(
                    item_id=str(uuid.uuid4()),
                    source_path=display_path,
                    canonical_source_path=canonical_path,
                    title=Path(display_path).stem or "Untitled",
                )
                self._items.append(item)
                self._items_by_id[item.item_id] = item
                accepted.append(item)

            if accepted:
                self._state = QueueState.READING_METADATA
                for item in accepted:
                    self._metadata_pending += 1
                    self._executor.submit(self._metadata_job, item.item_id)
            snapshot, listeners = self._snapshot_and_listeners_locked()
        self._notify(snapshot, listeners)
        return snapshot

    def _admission_rejection(
        self,
        raw_path: object,
        known_paths: set[str],
    ) -> RejectedSourceView | None:
        if isinstance(raw_path, bytes) or not isinstance(raw_path, (str, os.PathLike)):
            return RejectedSourceView(
                source_path=str(raw_path),
                code="invalid_path",
                message="The selected source path is not valid.",
            )
        try:
            display_path, canonical_path = _normalise_source_path(raw_path)
            source = Path(display_path)
            if source.is_dir():
                return RejectedSourceView(
                    source_path=display_path,
                    code="directory",
                    message="Folders cannot be added; select PDF files instead.",
                )
            if source.suffix.casefold() != ".pdf":
                return RejectedSourceView(
                    source_path=display_path,
                    code="not_pdf",
                    message="The source file must use the .pdf extension.",
                )
            if not source.is_file():
                return RejectedSourceView(
                    source_path=display_path,
                    code="source_missing",
                    message="The source PDF does not exist or is not a regular file.",
                )
            if canonical_path in known_paths:
                return RejectedSourceView(
                    source_path=display_path,
                    code="duplicate",
                    message="This PDF is already in the queue.",
                )
        except (OSError, ValueError) as error:
            return RejectedSourceView(
                source_path=str(raw_path),
                code="invalid_path",
                message=f"The source path could not be read: {error}",
            )
        return None

    def _metadata_job(self, item_id: str) -> None:
        try:
            with self._lock:
                item = self._items_by_id.get(item_id)
                source_path = None if item is None else item.source_path
            if source_path is None:
                with self._lock:
                    self._metadata_pending = max(0, self._metadata_pending - 1)
                    self._finish_metadata_locked()
                    snapshot, listeners = self._snapshot_and_listeners_locked()
                self._notify(snapshot, listeners)
                return
            value = self._read_metadata(source_path)
        except Exception as error:  # noqa: BLE001 - metadata is advisory
            del error
            fallback_path = source_path if source_path is not None else item_id
            value = _MetadataValue(
                fingerprint=None,
                title=Path(fallback_path).stem or "Untitled",
                author="Unknown",
                language="en",
            )
        with self._lock:
            self._metadata_pending = max(0, self._metadata_pending - 1)
            item = self._items_by_id.get(item_id)
            if item is not None and not self._closed:
                if value.fingerprint is not None:
                    item.source_fingerprint = value.fingerprint
                if not item.title_overridden:
                    item.title = value.title
                if not item.author_overridden:
                    item.author = value.author
                if not item.language_overridden:
                    item.language = value.language
                item.metadata_loaded = True
                if item.status is QueueItemStatus.READING_METADATA:
                    item.status = QueueItemStatus.READY
            self._finish_metadata_locked()
            snapshot, listeners = self._snapshot_and_listeners_locked()
        self._notify(snapshot, listeners)

    def _read_metadata(self, source_path: str) -> _MetadataValue:
        fingerprint = fingerprint_source(source_path)
        fallback_title = Path(source_path).stem or "Untitled"
        title = fallback_title
        author = "Unknown"
        language = "en"
        reader = self._dependencies.metadata_reader
        if reader is None:
            from pypdf import PdfReader

            pdf_reader = PdfReader(source_path, strict=False)
            try:
                metadata = getattr(pdf_reader, "metadata", None)
                title = _metadata_text(metadata, "title", "/Title") or fallback_title
                author = _metadata_text(metadata, "author", "/Author") or "Unknown"
                language = _metadata_text(metadata, "language", "/Lang") or "en"
            finally:
                close = getattr(pdf_reader, "close", None)
                if callable(close):
                    close()
        else:
            value = _invoke_metadata_reader(reader, source_path)
            title, author, language = _coerce_metadata(value, fallback_title)
        return _MetadataValue(fingerprint, title, author, language)

    def _snapshot_locked(self) -> QueueSnapshot:
        return QueueSnapshot(
            state=self._state,
            items=tuple(self._item_view(item) for item in self._items),
            rejected=tuple(self._rejected),
            export_folder=self._export_folder,
            active_item_id=self._active_item_id,
            active_operation_id=self._active_operation_id,
            conflict=self._conflict,
            close_ready=self._close_ready,
        )

    def _snapshot_and_listeners_locked(
        self,
    ) -> tuple[QueueSnapshot, tuple[Callable[[QueueSnapshot], None], ...]]:
        return self._snapshot_locked(), tuple(self._listeners)

    @staticmethod
    def _notify(
        snapshot: QueueSnapshot,
        listeners: Iterable[Callable[[QueueSnapshot], None]],
    ) -> None:
        for listener in listeners:
            try:
                listener(snapshot)
            except Exception as error:  # noqa: BLE001 - stale listeners are isolated
                del error
                continue

    def _item_view(self, item: _QueueItem) -> QueueItemView:
        return QueueItemView(
            item_id=item.item_id,
            source_path=item.source_path,
            canonical_source_path=item.canonical_source_path,
            status=item.status,
            title=item.title,
            author=item.author,
            language=item.language,
            cover=item.cover,
            source_fingerprint=item.source_fingerprint,
            output_path=item.output_path,
            error=item.error,
            progress=item.progress,
            operation_id=item.operation_id,
            metadata_loaded=item.metadata_loaded,
        )

    def _ensure_open_locked(self) -> None:
        if self._closed:
            raise RuntimeError("the queue is closed")

    def _ensure_editable_locked(self) -> None:
        if self._state in {
            QueueState.RUNNING,
            QueueState.WAITING_CONFLICT,
            QueueState.CANCELLING,
        }:
            raise RuntimeError("queue editing is frozen while conversion is active")

    def _set_progress(self, item_id: str, operation_id: str, progress: QueueProgress) -> None:
        with self._lock:
            item = self._items_by_id.get(item_id)
            if (
                item is None
                or item.operation_id != operation_id
                or self._active_item_id != item_id
                or self._active_operation_id != operation_id
            ):
                return
            item.progress = progress
            snapshot, listeners = self._snapshot_and_listeners_locked()
        self._notify(snapshot, listeners)

    def remove_item(self, item_id: str) -> QueueSnapshot:
        """Remove one queued row while no conversion item is active."""

        if not isinstance(item_id, str) or not item_id.strip():
            raise ValueError("item_id must be a non-empty string")
        with self._lock:
            self._ensure_open_locked()
            self._ensure_editable_locked()
            item = self._items_by_id.pop(item_id, None)
            if item is None:
                raise ValueError(f"unknown queue item: {item_id}")
            self._items.remove(item)
            if (
                not self._items
                and self._metadata_pending == 0
                and not self._run_requested
                and self._state is QueueState.READING_METADATA
            ):
                self._state = QueueState.IDLE
            snapshot, listeners = self._snapshot_and_listeners_locked()
        self._notify(snapshot, listeners)
        return snapshot

    def update_item(
        self,
        item_id: str,
        *,
        title: str | None = None,
        author: str | None = None,
        language: str | None = None,
        cover: CoverChoice | None = None,
    ) -> QueueSnapshot:
        """Apply metadata or cover edits to one queued row."""

        if not isinstance(item_id, str) or not item_id.strip():
            raise ValueError("item_id must be a non-empty string")
        for value, name in (
            (title, "title"),
            (author, "author"),
            (language, "language"),
        ):
            if value is not None and not isinstance(value, str):
                raise TypeError(f"{name} must be a string or None")
        if cover is not None and not isinstance(cover, CoverChoice):
            raise TypeError("cover must be a CoverChoice or None")
        if cover is not None and cover.kind is CoverChoiceKind.CUSTOM:
            assert cover.data is not None and cover.mime_type is not None
            validate_custom_cover(cover.data, cover.mime_type)

        with self._lock:
            self._ensure_open_locked()
            self._ensure_editable_locked()
            item = self._items_by_id.get(item_id)
            if item is None:
                raise ValueError(f"unknown queue item: {item_id}")
            if title is not None:
                item.title = title
                item.title_overridden = True
            if author is not None:
                item.author = author
                item.author_overridden = True
            if language is not None:
                item.language = language
                item.language_overridden = True
            if cover is not None:
                item.cover = cover
                item.cover_overridden = True
                item.cached_cover_preview = None
            snapshot, listeners = self._snapshot_and_listeners_locked()
        self._notify(snapshot, listeners)
        return snapshot

    def set_export_folder(self, path: str | os.PathLike[str]) -> QueueSnapshot:
        """Set the folder used for all generated EPUB destinations."""

        if isinstance(path, bytes) or not isinstance(path, (str, os.PathLike)):
            raise TypeError("export folder must be a path-like value")
        raw_path = os.fspath(path)
        if isinstance(raw_path, bytes) or not str(raw_path).strip():
            raise ValueError("export folder must not be empty")
        folder = Path(raw_path).expanduser()
        if folder.exists() and not folder.is_dir():
            raise ValueError("export folder must be a directory")
        with self._lock:
            self._ensure_open_locked()
            self._ensure_editable_locked()
            self._export_folder = str(folder)
            snapshot, listeners = self._snapshot_and_listeners_locked()
        self._notify(snapshot, listeners)
        return snapshot

    def start(self) -> QueueSnapshot:
        """Start conversion of all pending/ready rows in queue order."""

        with self._lock:
            self._ensure_open_locked()
            if self._state in {
                QueueState.RUNNING,
                QueueState.WAITING_CONFLICT,
                QueueState.CANCELLING,
            }:
                raise RuntimeError("the queue is already running")
            if self._export_folder is None:
                raise ValueError("choose an export folder before starting")
            if self._run_requested:
                snapshot, listeners = self._snapshot_and_listeners_locked()
            else:
                candidates = self._pending_conversion_items_locked()
                if not candidates:
                    raise ValueError("there are no pending queue items")
                self._schedule_run_locked(include_cancelled=True)
                snapshot, listeners = self._snapshot_and_listeners_locked()
        self._notify(snapshot, listeners)
        return snapshot

    def retry_failed(self) -> QueueSnapshot:
        """Reset failed rows and start them again; cancelled rows stay cancelled."""

        with self._lock:
            self._ensure_open_locked()
            self._ensure_editable_locked()
            if self._export_folder is None and any(
                item.status is QueueItemStatus.FAILED for item in self._items
            ):
                raise ValueError("choose an export folder before retrying")
            reset = False
            for item in self._items:
                if item.status is QueueItemStatus.FAILED:
                    item.status = QueueItemStatus.READY
                    item.error = None
                    item.progress = None
                    item.output_path = None
                    item.operation_id = None
                    reset = True
            if not reset:
                snapshot, listeners = self._snapshot_and_listeners_locked()
            else:
                self._schedule_run_locked(include_cancelled=False)
                snapshot, listeners = self._snapshot_and_listeners_locked()
        self._notify(snapshot, listeners)
        return snapshot

    def resolve_conflict(
        self,
        item_id: str,
        operation_id: str,
        action: ConflictAction,
    ) -> QueueSnapshot:
        """Resolve the currently active output collision using fresh IDs."""

        if not isinstance(item_id, str) or not item_id.strip():
            raise ValueError("item_id must be a non-empty string")
        if not isinstance(operation_id, str) or not operation_id.strip():
            raise ValueError("operation_id must be a non-empty string")
        if not isinstance(action, ConflictAction):
            try:
                action = ConflictAction(action)
            except (TypeError, ValueError) as error:
                raise TypeError("action must be a ConflictAction") from error
        with self._lock:
            self._ensure_open_locked()
            conflict = self._conflict
            if (
                self._state is not QueueState.WAITING_CONFLICT
                or conflict is None
                or conflict.item_id != item_id
                or conflict.operation_id != operation_id
            ):
                raise ValueError("the conflict response is stale or does not match the active item")
            self._conflict_action = action
            self._conflict = None
            if action is ConflictAction.CANCEL:
                if self._cancel_source is not None:
                    self._cancel_source.cancel()
                self._state = QueueState.CANCELLING
            else:
                self._state = QueueState.RUNNING
            self._condition.notify_all()
            snapshot, listeners = self._snapshot_and_listeners_locked()
        self._notify(snapshot, listeners)
        return snapshot

    def preview_cover(self, item_id: str) -> CoverPreview:
        """Create one bounded selected-cover preview on demand."""

        if not isinstance(item_id, str) or not item_id.strip():
            raise ValueError("item_id must be a non-empty string")
        with self._lock:
            item = self._items_by_id.get(item_id)
            if item is None:
                raise ValueError(f"unknown queue item: {item_id}")
            if item.cover.kind is CoverChoiceKind.NONE:
                raise ValueError("this queue item has no cover")
            if item.cached_cover_preview is not None:
                return item.cached_cover_preview
            if item.cover.kind is CoverChoiceKind.CUSTOM:
                data = item.cover.data
                mime_type = item.cover.mime_type
            else:
                data = item.last_analyzed_cover_data
                mime_type = item.last_analyzed_cover_mime
            if data is None or mime_type is None:
                raise ValueError("the selected cover is not available until analysis completes")
        preview = CoverPreview(create_cover_thumbnail(data, mime_type))
        with self._lock:
            current = self._items_by_id.get(item_id)
            if current is not None and current.cover.kind is not CoverChoiceKind.NONE:
                if current.cover.kind is CoverChoiceKind.CUSTOM:
                    same_cover = current.cover.data == data and current.cover.mime_type == mime_type
                else:
                    same_cover = (
                        current.last_analyzed_cover_data == data
                        and current.last_analyzed_cover_mime == mime_type
                    )
                if same_cover:
                    current.cached_cover_preview = preview
        return preview

    def cancel(self) -> QueueSnapshot:
        """Request cooperative cancellation and wake a conflict waiter."""

        with self._lock:
            self._ensure_open_locked()
            if self._state not in {
                QueueState.RUNNING,
                QueueState.WAITING_CONFLICT,
                QueueState.CANCELLING,
            } and not self._run_requested:
                snapshot, listeners = self._snapshot_and_listeners_locked()
            else:
                if self._cancel_source is not None:
                    self._cancel_source.cancel()
                self._state = QueueState.CANCELLING
                self._condition.notify_all()
                snapshot, listeners = self._snapshot_and_listeners_locked()
        self._notify(snapshot, listeners)
        return snapshot

    def close(self, wait: bool = True) -> None:
        """Cancel active work, drain the owned executor, and close the queue."""

        if not isinstance(wait, bool):
            raise TypeError("wait must be a boolean")
        with self._lock:
            if self._closed and (wait is False or self._close_ready):
                return
            self._closed = True
            self._close_ready = False
            if self._cancel_source is not None:
                self._cancel_source.cancel()
            self._condition.notify_all()
            snapshot, listeners = self._snapshot_and_listeners_locked()
        self._notify(snapshot, listeners)
        try:
            self._executor.shutdown(wait=wait, cancel_futures=True)
        finally:
            if wait:
                self._cleanup_active_project()
                with self._lock:
                    self._active_item_id = None
                    self._active_operation_id = None
                    self._conflict = None
                    self._state = QueueState.CLOSED
                    self._close_ready = True
                    snapshot, listeners = self._snapshot_and_listeners_locked()
                self._notify(snapshot, listeners)
            else:
                with self._lock:
                    active_future = self._queue_future
                    if active_future is None or active_future.done():
                        self._close_ready = True
                    self._state = QueueState.CLOSED
                    snapshot, listeners = self._snapshot_and_listeners_locked()
                self._notify(snapshot, listeners)

    def _pending_conversion_items_locked(self) -> tuple[_QueueItem, ...]:
        return tuple(
            item
            for item in self._items
                    if item.status
                    in {
                        QueueItemStatus.PENDING,
                        QueueItemStatus.READING_METADATA,
                        QueueItemStatus.READY,
                        QueueItemStatus.CANCELLED,
                    }
        )

    def _schedule_run_locked(self, *, include_cancelled: bool = True) -> None:
        if self._run_requested:
            return
        self._run_requested = True
        self._include_cancelled_in_run = include_cancelled
        self._cancel_source = CancellationTokenSource()
        self._state = QueueState.READING_METADATA if self._metadata_pending else QueueState.RUNNING
        if self._metadata_pending == 0:
            self._submit_run_locked()

    def _submit_run_locked(self) -> None:
        current = self._queue_future
        if current is None or current.done():
            self._queue_future = self._executor.submit(self._run_queue)

    def _finish_metadata_locked(self) -> None:
        if self._metadata_pending != 0:
            return
        if self._run_requested:
            source = self._cancel_source
            if self._closed or source is None or source.is_cancelled:
                self._run_requested = False
                self._cancel_source = None
                self._state = QueueState.CLOSED if self._closed else QueueState.IDLE
            else:
                self._state = QueueState.RUNNING
                self._submit_run_locked()
        elif self._state is QueueState.READING_METADATA:
            self._state = QueueState.IDLE

    def _run_queue(self) -> None:
        with self._lock:
            source = self._cancel_source
            include_cancelled = self._include_cancelled_in_run
        if source is None:
            return
        token = source.token
        attempted_item_ids: set[str] = set()
        try:
            while not token.is_cancelled:
                with self._lock:
                    item = next(
                        (
                            candidate
                            for candidate in self._items
                            if candidate.status
                            in {
                                QueueItemStatus.PENDING,
                                QueueItemStatus.READY,
                                QueueItemStatus.CANCELLED,
                            }
                            and candidate.item_id not in attempted_item_ids
                            and (
                                include_cancelled
                                or candidate.status is not QueueItemStatus.CANCELLED
                            )
                        ),
                        None,
                    )
                    if item is None:
                        break
                    attempted_item_ids.add(item.item_id)
                    operation_id = str(uuid.uuid4())
                    item.operation_id = operation_id
                    item.status = QueueItemStatus.RUNNING
                    item.error = None
                    item.progress = None
                    if self._export_folder is None:
                        raise RuntimeError("export folder was cleared while the queue was running")
                    item.output_path = str(
                        Path(self._export_folder) / f"{Path(item.source_path).stem}.epub"
                    )
                    self._active_item_id = item.item_id
                    self._active_operation_id = operation_id
                    self._state = QueueState.RUNNING
                    snapshot, listeners = self._snapshot_and_listeners_locked()
                self._notify(snapshot, listeners)
                self._run_item(item.item_id, operation_id, token)
        except BaseException as error:  # noqa: BLE001 - worker must always settle the queue
            with self._lock:
                active_item_id = self._active_item_id
                active_operation_id = self._active_operation_id
            if active_item_id is not None and active_operation_id is not None:
                if token.is_cancelled or isinstance(error, CancellationRequested):
                    self._mark_cancelled(active_item_id, active_operation_id)
                else:
                    self._mark_failed(active_item_id, active_operation_id, error)
        finally:
            with self._lock:
                self._active_item_id = None
                self._active_operation_id = None
                self._conflict = None
                self._conflict_action = None
                self._run_requested = False
                self._include_cancelled_in_run = False
                self._cancel_source = None
                if self._closed:
                    self._state = QueueState.CLOSED
                    self._close_ready = True
                elif token.is_cancelled:
                    self._state = QueueState.IDLE
                else:
                    self._state = QueueState.COMPLETED
                snapshot, listeners = self._snapshot_and_listeners_locked()
            self._notify(snapshot, listeners)

    def _run_item(self, item_id: str, operation_id: str, token: object) -> None:
        source_path: str
        expected_fingerprint: SourceFingerprint | None
        cover: CoverChoice
        output_path: str
        with self._lock:
            item = self._items_by_id.get(item_id)
            if not self._is_active_locked(item_id, operation_id, item):
                return
            assert item is not None
            source_path = item.source_path
            expected_fingerprint = item.source_fingerprint
            cover = item.cover
            if item.output_path is None:
                raise RuntimeError("active queue item has no output path")
            output_path = item.output_path

        project_id: str | None = None
        reader: object | None = None
        transaction: object | None = None
        committed = False
        try:
            _raise_if_cancelled(token)
            current_fingerprint = fingerprint_source(source_path, cancellation=token)
            if expected_fingerprint is not None and current_fingerprint != expected_fingerprint:
                raise SourceChangedError(source_path)
            _raise_if_cancelled(token)

            analyzer_method = getattr(self._dependencies.analyzer, "analyze_artifact", None)
            if not callable(analyzer_method):
                raise TypeError("analyzer must provide analyze_artifact")
            progress = _QueueProgressReporter(self, item_id, operation_id)
            artifact = analyzer_method(
                source_path,
                AnalysisOptions(),
                progress=progress,
                cancellation=token,
            )
            if not isinstance(artifact, PdfAnalysisArtifact):
                raise TypeError("analyze_artifact must return PdfAnalysisArtifact")
            _raise_if_cancelled(token)
            prepared = self._prepare_artifact(
                artifact,
                item_id,
                operation_id,
                current_fingerprint,
                cover,
            )
            self._cache_analyzed_cover(item_id, operation_id, prepared)
            _raise_if_cancelled(token)

            if Path(output_path).exists():
                action = self._wait_for_conflict(
                    item_id,
                    operation_id,
                    source_path,
                    output_path,
                    token,
                )
                if action is ConflictAction.SKIP:
                    self._mark_skipped(item_id, operation_id)
                    return
                if action is ConflictAction.CANCEL:
                    raise CancellationRequested()

            project = prepared.project
            project_id = project.project_id
            with self._lock:
                if not self._is_active_locked(item_id, operation_id, self._items_by_id.get(item_id)):
                    raise CancellationRequested()
                self._active_project_id = project_id
            transaction = self._begin_project(project_id)
            stage_analysis_assets(prepared, transaction)
            _raise_if_cancelled(token)
            commit = getattr(transaction, "commit", None)
            if not callable(commit):
                raise TypeError("project transaction must provide commit(project)")
            committed_snapshot = commit(project)
            committed = True

            loaded_snapshot = self._load_project(project_id, committed_snapshot)
            export_project = getattr(loaded_snapshot, "project", project)
            reader = getattr(loaded_snapshot, "assets", None)
            if reader is None:
                reader = getattr(committed_snapshot, "assets", None)
            if reader is None:
                reader = transaction
            _raise_if_cancelled(token)

            result = self._export_project(
                export_project,
                output_path,
                reader,
                progress,
                token,
            )
            self._handle_export_result(result, output_path)
            self._mark_completed(item_id, operation_id, output_path)
        except CancellationRequested:
            self._mark_cancelled(item_id, operation_id)
        except BaseException as error:  # noqa: BLE001 - each row owns its failure
            if _token_cancelled(token):
                self._mark_cancelled(item_id, operation_id)
            else:
                self._mark_failed(item_id, operation_id, error)
        finally:
            _close_if_available(reader)
            if transaction is not None and not committed:
                abort = getattr(transaction, "abort", None)
                if callable(abort):
                    try:
                        abort()
                    except Exception as error:  # noqa: BLE001 - preserve the conversion failure
                        del error
            if project_id is not None:
                self._cleanup_project(project_id)
                with self._lock:
                    if self._active_project_id == project_id:
                        self._active_project_id = None

    def _prepare_artifact(
        self,
        artifact: PdfAnalysisArtifact,
        item_id: str,
        operation_id: str,
        fingerprint: SourceFingerprint,
        cover: CoverChoice,
    ) -> PdfAnalysisArtifact:
        with self._lock:
            item = self._items_by_id.get(item_id)
            if not self._is_active_locked(item_id, operation_id, item):
                raise CancellationRequested()
            assert item is not None
            title, author, language = item.title, item.author, item.language
            source_path = item.source_path

        project = replace(
            artifact.project,
            source_path=source_path,
            source_fingerprint=fingerprint,
            source_link_status=RelinkOutcome.MATCHED,
            metadata=replace(
                artifact.project.metadata,
                title=title,
                authors=(author,),
                language=language,
            ),
        )
        assets = list(artifact.assets)
        page_asset_ids = {
            asset_id for page in project.page_analyses for asset_id in page.asset_ids
        }
        original_cover_id = project.cover_asset_id
        if cover.kind is CoverChoiceKind.NONE:
            project = project.with_cover_asset(None)
            if original_cover_id is not None and original_cover_id not in page_asset_ids:
                assets = [asset for asset in assets if asset.asset_id != original_cover_id]
        elif cover.kind is CoverChoiceKind.CUSTOM:
            assert cover.data is not None and cover.mime_type is not None
            validate_custom_cover(cover.data, cover.mime_type)
            custom_id = f"queue-cover-{item_id}"
            if original_cover_id is not None and original_cover_id not in page_asset_ids:
                assets = [asset for asset in assets if asset.asset_id != original_cover_id]
            assets = [asset for asset in assets if asset.asset_id != custom_id]
            assets.append(AnalysisAsset(custom_id, cover.mime_type, cover.data))
            project = project.with_cover_asset(custom_id)
        # FIRST_PAGE deliberately retains the analyzer's selected cover asset.
        return PdfAnalysisArtifact(
            project=project,
            assets=tuple(assets),
            page_artifacts=artifact.page_artifacts,
        )

    def _cache_analyzed_cover(
        self,
        item_id: str,
        operation_id: str,
        artifact: PdfAnalysisArtifact,
    ) -> None:
        selected = artifact.read_cover_asset()
        with self._lock:
            item = self._items_by_id.get(item_id)
            if not self._is_active_locked(item_id, operation_id, item):
                raise CancellationRequested()
            assert item is not None
            if selected is None:
                item.last_analyzed_cover_data = None
                item.last_analyzed_cover_mime = None
            else:
                item.last_analyzed_cover_data = selected.data
                item.last_analyzed_cover_mime = selected.mime_type
            item.cached_cover_preview = None

    def _wait_for_conflict(
        self,
        item_id: str,
        operation_id: str,
        source_path: str,
        output_path: str,
        token: object,
    ) -> ConflictAction:
        with self._lock:
            item = self._items_by_id.get(item_id)
            if not self._is_active_locked(item_id, operation_id, item):
                raise CancellationRequested()
            assert item is not None
            conflict = QueueConflict(item_id, operation_id, source_path, output_path)
            item.status = QueueItemStatus.WAITING_CONFLICT
            self._state = QueueState.WAITING_CONFLICT
            self._conflict = conflict
            self._conflict_action = None
            snapshot, listeners = self._snapshot_and_listeners_locked()
            self._condition.notify_all()
        self._notify(snapshot, listeners)

        with self._lock:
            while self._conflict_action is None:
                if self._closed or _token_cancelled(token):
                    action = ConflictAction.CANCEL
                    break
                self._condition.wait(timeout=0.5)
            else:
                action = self._conflict_action
            self._conflict_action = None
            if self._conflict is not None and self._conflict.item_id == item_id:
                self._conflict = None
            if action is ConflictAction.CANCEL:
                self._state = QueueState.CANCELLING
            else:
                self._state = QueueState.RUNNING
            if item.status is QueueItemStatus.WAITING_CONFLICT:
                item.status = QueueItemStatus.RUNNING
            snapshot, listeners = self._snapshot_and_listeners_locked()
        self._notify(snapshot, listeners)
        return action

    def _begin_project(self, project_id: str) -> AssetTransaction:
        repository = self._dependencies.repository
        begin = getattr(repository, "begin", None)
        if callable(begin):
            return cast(AssetTransaction, begin(project_id))
        begin_snapshot = getattr(repository, "begin_snapshot", None)
        if not callable(begin_snapshot):
            raise TypeError("repository must provide begin(project_id) or begin_snapshot(project_id)")
        return cast(AssetTransaction, begin_snapshot(project_id, expected_revision=None))

    def _load_project(self, project_id: str, committed_snapshot: object) -> object:
        loader = getattr(self._dependencies.repository, "load_snapshot", None)
        if callable(loader):
            return loader(project_id)
        return committed_snapshot

    def _export_project(
        self,
        project: object,
        output_path: str,
        reader: object,
        progress: _QueueProgressReporter,
        token: object,
    ) -> object:
        options = ExportOptions(output_path=output_path)
        export = getattr(self._dependencies.exporter, "export", None)
        if not callable(export):
            raise TypeError("exporter must provide export(...)" )
        return export(
            project,
            options,
            reader,
            self._dependencies.validator,
            progress=progress,
            cancellation=token,
        )

    @staticmethod
    def _handle_export_result(result: object, output_path: str) -> None:
        if isinstance(result, ExportResult):
            if result.status is OperationStatus.CANCELLED:
                raise CancellationRequested()
            if result.status is OperationStatus.FAILED:
                code = result.error_code.value if result.error_code else OperationErrorCode.EXPORT_FAILED.value
                message = result.error_message or "EPUB export failed."
                raise _QueueFailure(code, message)
            if result.status is not OperationStatus.COMPLETED or not result.output_committed:
                raise _QueueFailure(
                    OperationErrorCode.EXPORT_FAILED.value,
                    "The EPUB exporter did not commit the requested output.",
                )
            return
        status = getattr(result, "status", None)
        if status is not None and str(getattr(status, "value", status)) == OperationStatus.CANCELLED.value:
            raise CancellationRequested()
        if status is not None and str(getattr(status, "value", status)) == OperationStatus.FAILED.value:
            raw_code = getattr(result, "error_code", None)
            code_text = getattr(raw_code, "value", raw_code) or OperationErrorCode.EXPORT_FAILED.value
            raise _QueueFailure(str(code_text), str(getattr(result, "error_message", "export failed")))
        if result is None and not Path(output_path).exists():
            # A small injected exporter may signal success by returning None;
            # it is still accepted because the adapter owns output publication.
            return

    def _mark_completed(self, item_id: str, operation_id: str, output_path: str) -> None:
        with self._lock:
            item = self._items_by_id.get(item_id)
            if not self._is_active_locked(item_id, operation_id, item):
                return
            assert item is not None
            item.status = QueueItemStatus.COMPLETED
            item.output_path = output_path
            item.error = None
            item.progress = None
            item.operation_id = None
            snapshot, listeners = self._snapshot_and_listeners_locked()
        self._notify(snapshot, listeners)

    def _mark_skipped(self, item_id: str, operation_id: str) -> None:
        with self._lock:
            item = self._items_by_id.get(item_id)
            if not self._is_active_locked(item_id, operation_id, item):
                return
            assert item is not None
            item.status = QueueItemStatus.SKIPPED
            item.error = None
            item.progress = None
            item.operation_id = None
            snapshot, listeners = self._snapshot_and_listeners_locked()
        self._notify(snapshot, listeners)

    def _mark_cancelled(self, item_id: str, operation_id: str) -> None:
        with self._lock:
            item = self._items_by_id.get(item_id)
            if not self._is_active_locked(item_id, operation_id, item):
                return
            assert item is not None
            item.status = QueueItemStatus.CANCELLED
            item.error = None
            item.progress = None
            item.operation_id = None
            snapshot, listeners = self._snapshot_and_listeners_locked()
        self._notify(snapshot, listeners)

    def _mark_failed(self, item_id: str, operation_id: str, error: BaseException) -> None:
        code, message, guidance = _queue_error(error)
        with self._lock:
            item = self._items_by_id.get(item_id)
            if not self._is_active_locked(item_id, operation_id, item):
                return
            assert item is not None
            item.status = QueueItemStatus.FAILED
            item.error = QueueItemError(code=code, message=message, guidance=guidance)
            item.progress = None
            item.operation_id = None
            snapshot, listeners = self._snapshot_and_listeners_locked()
        self._notify(snapshot, listeners)

    def _is_active_locked(
        self,
        item_id: str,
        operation_id: str,
        item: _QueueItem | None,
    ) -> bool:
        return (
            item is not None
            and item.item_id == item_id
            and item.operation_id == operation_id
            and self._active_item_id == item_id
            and self._active_operation_id == operation_id
        )

    def _cleanup_project(self, project_id: str) -> None:
        repository = self._dependencies.repository
        cleanup = getattr(repository, "cleanup_project", None)
        if not callable(cleanup):
            cleanup = getattr(repository, "delete", None)
        if callable(cleanup):
            try:
                cleanup(project_id)
            except Exception as error:  # noqa: BLE001 - cleanup must not mask the operation
                del error

    def _cleanup_active_project(self) -> None:
        with self._lock:
            project_id = self._active_project_id
            self._active_project_id = None
        if project_id is not None:
            self._cleanup_project(project_id)


class _QueueFailure(Exception):
    """Internal typed failure used to preserve adapter error codes."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code or OperationErrorCode.EXPORT_FAILED.value
        self.message = message.strip() or self.code
        super().__init__(self.message)


def _raise_if_cancelled(token: object | None) -> None:
    if token is None:
        return
    if bool(getattr(token, "is_cancelled", False)):
        raise CancellationRequested()
    raise_if_cancelled = getattr(token, "raise_if_cancelled", None)
    if callable(raise_if_cancelled):
        raise_if_cancelled()


def _token_cancelled(token: object | None) -> bool:
    return bool(token is not None and getattr(token, "is_cancelled", False))


def _close_if_available(value: object | None) -> None:
    close = getattr(value, "close", None)
    if callable(close):
        try:
            close()
        except Exception as error:  # noqa: BLE001 - preview/resource cleanup is best effort
            del error


def _queue_error(error: BaseException) -> tuple[str, str, str | None]:
    if isinstance(error, _QueueFailure):
        return error.code, error.message, None
    if isinstance(error, SourceChangedError):
        return (
            OperationErrorCode.SOURCE_CHANGED.value,
            str(error),
            "Remove this queue item and re-add the current PDF before retrying.",
        )
    if isinstance(error, (SourceMissingError, FileNotFoundError)):
        return (
            OperationErrorCode.SOURCE_MISSING.value,
            str(error) or "The source PDF is missing.",
            "Restore the PDF, then remove this queue item and re-add it before retrying.",
        )
    raw_code = getattr(error, "error_code", None)
    code = getattr(raw_code, "value", raw_code)
    if isinstance(code, str) and code.strip():
        return code, str(error).strip() or error.__class__.__name__, None
    if isinstance(error, OSError):
        return OperationErrorCode.IO_ERROR.value, str(error) or "A filesystem operation failed.", None
    if isinstance(error, (TypeError, ValueError)):
        return (
            OperationErrorCode.INVALID_METADATA.value,
            str(error) or "The analyzed metadata is invalid.",
            None,
        )
    return OperationErrorCode.ANALYSIS_FAILED.value, str(error).strip() or error.__class__.__name__, None


def _normalise_source_path(raw_path: str | os.PathLike[str]) -> tuple[str, str]:
    value = os.fspath(raw_path)
    if isinstance(value, bytes):
        raise TypeError("source paths must be text paths")
    display_path = str(Path(value).expanduser())
    canonical_path = os.path.normcase(os.path.realpath(os.path.abspath(display_path)))
    return display_path, canonical_path


def _metadata_text(metadata: object, *keys: str) -> str | None:
    if metadata is None:
        return None
    for key in keys:
        value: object | None = None
        if isinstance(metadata, Mapping):
            value = metadata.get(key)
        else:
            value = getattr(metadata, key.lstrip("/"), None)
            if value is None:
                try:
                    value = metadata[key]  # type: ignore[index]
                except (KeyError, TypeError, AttributeError):
                    value = None
        if value is not None:
            text = str(value).strip()
            if text:
                return text
    return None


def _invoke_metadata_reader(reader: object, source_path: str) -> object:
    for name in ("read_metadata", "read"):
        method = getattr(reader, name, None)
        if callable(method):
            return method(source_path)
    if callable(reader):
        return reader(source_path)
    raise TypeError("metadata_reader must be callable or provide read_metadata/read")


def _coerce_metadata(value: object, fallback_title: str) -> tuple[str, str, str]:
    title: object | None = None
    author: object | None = None
    language: object | None = None
    if isinstance(value, Mapping):
        title = value.get("title")
        author = value.get("author", value.get("authors"))
        language = value.get("language", value.get("lang"))
    elif isinstance(value, (tuple, list)) and len(value) >= 3:
        title, author, language = value[0], value[1], value[2]
    else:
        title = getattr(value, "title", None)
        author = getattr(value, "author", getattr(value, "authors", None))
        language = getattr(value, "language", getattr(value, "lang", None))

    def text(candidate: object | None, fallback: str) -> str:
        if isinstance(candidate, (tuple, list)):
            candidate = candidate[0] if candidate else None
        if candidate is None:
            return fallback
        result = str(candidate).strip()
        return result or fallback

    return text(title, fallback_title), text(author, "Unknown"), text(language, "en")


__all__ = ["QueueApplicationFacade", "QueueDependencies"]
