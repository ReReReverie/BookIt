"""Deterministic tests for the serialized multi-book queue service."""

from __future__ import annotations

from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic, sleep
from typing import Any

import pytest

from pdf_to_epub_converter.analysis.artifact import (
    AnalysisAsset,
    PdfAnalysisArtifact,
    PdfPageArtifact,
)
from pdf_to_epub_converter.application.queue import QueueApplicationFacade, QueueDependencies
from pdf_to_epub_converter.domain.contracts import (
    AssetMetadata,
    CancellationRequested,
    DomainOperationError,
    EpubValidator,
    compute_asset_metadata,
)
from pdf_to_epub_converter.domain.models import (
    BookMetadata,
    ConversionProject,
    ExportOptions,
    ExportResult,
    OperationErrorCode,
    OperationStatus,
    PageAnalysis,
    PageClassification,
    ParagraphBlock,
)
from pdf_to_epub_converter.persistence.sources import fingerprint_source
from pdf_to_epub_converter.ui.models import ConflictAction, CoverChoice, QueueItemStatus, QueueState

VALID_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010804000000b51c0c02"
    "0000000b4944415478da6364f80f00010501012718e3660000000049454e44ae426082"
)


def wait_for(predicate: Any, *, timeout: float = 3.0) -> None:
    """Wait briefly for one worker-owned state transition."""

    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if predicate():
            return
        sleep(0.005)
    assert predicate(), "timed out waiting for queue state"


class MetadataReader:
    def __init__(self, values: dict[str, object] | None = None) -> None:
        self.values = values or {}
        self.started = Event()
        self.release = Event()
        self.block = False
        self.events: list[tuple[str, str]] | None = None
        self.event_lock: Lock | None = None

    def read_metadata(self, source_path: str) -> object:
        if self.events is not None and self.event_lock is not None:
            with self.event_lock:
                self.events.append(("metadata_start", source_path))
        self.started.set()
        if self.block:
            assert self.release.wait(3), "metadata reader was not released"
        result = self.values.get(source_path, {})
        if self.events is not None and self.event_lock is not None:
            with self.event_lock:
                self.events.append(("metadata_end", source_path))
        return result


class FakeAnalyzer:
    def __init__(self, events: list[tuple[str, str]], event_lock: Lock) -> None:
        self.events = events
        self.event_lock = event_lock
        self.calls: list[str] = []
        self._project_number = 0
        self.outcomes: dict[str, str] = {}
        self.with_cover = False

    def analyze_artifact(
        self,
        source_path: str,
        _options: object,
        *,
        progress: object,
        cancellation: object,
    ) -> PdfAnalysisArtifact:
        del progress, cancellation
        with self.event_lock:
            self.events.append(("analyze", source_path))
        self.calls.append(source_path)
        if self.outcomes.get(source_path) == "fail":
            raise DomainOperationError("synthetic analyzer failure", OperationErrorCode.ANALYSIS_FAILED)
        if self.outcomes.get(source_path) == "cancel":
            raise CancellationRequested()
        self._project_number += 1
        page = PageAnalysis(
            page_index=0,
            classification=PageClassification.TEXT,
            content_blocks=(ParagraphBlock("A queued page", reading_order=0, block_id="text"),),
        )
        cover_asset_id = "first-cover" if self.with_cover else None
        project = ConversionProject(
            project_id=f"queue-project-{self._project_number}",
            source_path=source_path,
            source_fingerprint=fingerprint_source(source_path),
            metadata=BookMetadata(title="Analyzer title", authors=("Analyzer",), cover_asset_id=cover_asset_id),
            page_analyses=(page,),
            analysis_complete=True,
        )
        assets = () if cover_asset_id is None else (AnalysisAsset(cover_asset_id, "image/png", VALID_PNG),)
        return PdfAnalysisArtifact(project=project, assets=assets, page_artifacts=(PdfPageArtifact(0, page),))


class FakeTransaction:
    def __init__(self, project_id: str) -> None:
        self.project_id = project_id
        self.base_revision = None
        self._assets: dict[str, tuple[AssetMetadata, bytes]] = {}

    def exists(self, asset_id: str) -> bool:
        return asset_id in self._assets

    def metadata(self, asset_id: str) -> AssetMetadata:
        try:
            return self._assets[asset_id][0]
        except KeyError:
            raise KeyError(asset_id) from None

    def read(self, asset_id: str) -> bytes:
        try:
            return self._assets[asset_id][1]
        except KeyError:
            raise KeyError(asset_id) from None

    def stage_asset(self, asset_id: str, data: bytes, mime_type: str) -> AssetMetadata:
        metadata = compute_asset_metadata(asset_id, data, mime_type)
        self._assets[asset_id] = (metadata, data)
        return metadata

    def commit(self, project: ConversionProject) -> ConversionProject:
        return project

    def abort(self) -> None:
        return None


class FakeRepository:
    def __init__(self, events: list[tuple[str, str]], event_lock: Lock) -> None:
        self.events = events
        self.event_lock = event_lock

    def begin(self, project_id: str) -> FakeTransaction:
        return FakeTransaction(project_id)

    def cleanup_project(self, project_id: str) -> None:
        with self.event_lock:
            self.events.append(("cleanup", project_id))


class FakeExporter:
    def __init__(self, events: list[tuple[str, str]], event_lock: Lock) -> None:
        self.events = events
        self.event_lock = event_lock
        self.projects: list[ConversionProject] = []
        self.asset_readers: list[object] = []
        self.block_sources: set[str] = set()
        self.started = Event()
        self.release = Event()

    def export(
        self,
        project: ConversionProject,
        options: ExportOptions,
        _asset_reader: object,
        _validator: EpubValidator,
        *,
        progress: object,
        cancellation: object,
    ) -> ExportResult:
        del progress
        with self.event_lock:
            self.events.append(("export", project.project_id))
        self.projects.append(project)
        self.asset_readers.append(_asset_reader)
        if project.source_path in self.block_sources:
            self.started.set()
            assert self.release.wait(3), "exporter was not released"
        if bool(getattr(cancellation, "is_cancelled", False)):
            return ExportResult(status=OperationStatus.CANCELLED, error_code=OperationErrorCode.CANCELLED)
        destination = Path(options.output_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(project.project_id.encode())
        return ExportResult(
            status=OperationStatus.COMPLETED,
            output_path=options.output_path,
            output_committed=True,
        )


def make_queue(
    metadata_reader: MetadataReader,
    events: list[tuple[str, str]] | None = None,
    event_lock: Lock | None = None,
) -> tuple[
    QueueApplicationFacade,
    FakeAnalyzer,
    FakeExporter,
    FakeRepository,
    list[tuple[str, str]],
    Lock,
]:
    recorded = events if events is not None else []
    recorded_lock = event_lock if event_lock is not None else Lock()
    analyzer = FakeAnalyzer(recorded, recorded_lock)
    repository = FakeRepository(recorded, recorded_lock)
    exporter = FakeExporter(recorded, recorded_lock)
    metadata_reader.events = recorded
    metadata_reader.event_lock = recorded_lock
    queue = QueueApplicationFacade(
        QueueDependencies(
            analyzer=analyzer,
            exporter=exporter,
            validator=object(),  # type: ignore[arg-type]
            repository=repository,  # type: ignore[arg-type]
            metadata_reader=metadata_reader,
        )
    )
    return queue, analyzer, exporter, repository, recorded, recorded_lock


def test_admission_rejects_non_pdf_directories_and_canonical_duplicates(tmp_path: Path) -> None:
    source = tmp_path / "book.pdf"
    source.write_bytes(b"pdf fixture")
    text_file = tmp_path / "notes.txt"
    text_file.write_text("not a PDF", encoding="utf-8")
    folder = tmp_path / "folder.pdf"
    folder.mkdir()
    reader = MetadataReader()
    queue, _analyzer, _exporter, _repository, _events, _lock = make_queue(reader)
    try:
        snapshot = queue.add_sources((source, source.parent / "." / source.name, text_file, folder))
        wait_for(lambda: queue.snapshot().state is QueueState.IDLE)

        assert len(snapshot.items) == 1
        assert [rejection.code for rejection in queue.snapshot().rejected] == [
            "duplicate",
            "not_pdf",
            "directory",
        ]
    finally:
        queue.close()


def test_metadata_defaults_and_async_user_overrides_are_preserved(tmp_path: Path) -> None:
    overridden = tmp_path / "overridden.pdf"
    overridden.write_bytes(b"first")
    defaults = tmp_path / "defaults.pdf"
    defaults.write_bytes(b"second")
    reader = MetadataReader(
        {
            str(overridden): {"title": "Reader title", "author": "Reader author", "language": "fr"},
            str(defaults): {"title": "", "author": None, "language": ""},
        }
    )
    reader.block = True
    queue, _analyzer, _exporter, _repository, _events, _lock = make_queue(reader)
    try:
        queue.add_sources((overridden, defaults))
        assert reader.started.wait(3)
        first, second = queue.snapshot().items
        queue.update_item(first.item_id, title="User title", author="User author", language="de")
        reader.release.set()
        wait_for(lambda: queue.snapshot().state is QueueState.IDLE)

        first, second = queue.snapshot().items
        assert (first.title, first.author, first.language) == (
            "User title",
            "User author",
            "de",
        )
        assert (second.title, second.author, second.language) == ("defaults", "Unknown", "en")
    finally:
        reader.release.set()
        queue.close()


def test_start_during_metadata_waits_then_runs_conversion(tmp_path: Path) -> None:
    source = tmp_path / "metadata-race.pdf"
    source.write_bytes(b"metadata race")
    reader = MetadataReader()
    reader.block = True
    queue, analyzer, _exporter, _repository, _events, _lock = make_queue(reader)
    try:
        queue.add_sources((source,))
        assert reader.started.wait(3)
        queue.set_export_folder(tmp_path / "exports")
        started = queue.start()
        assert started.state is QueueState.READING_METADATA
        assert analyzer.calls == []
        reader.release.set()
        wait_for(lambda: queue.snapshot().state is QueueState.COMPLETED)
        assert analyzer.calls == [str(source)]
    finally:
        reader.release.set()
        queue.close()


def test_one_worker_preserves_order_and_cleans_before_next_analysis(tmp_path: Path) -> None:
    sources = tuple(tmp_path / f"book-{index}.pdf" for index in range(3))
    for index, source in enumerate(sources):
        source.write_bytes(f"book-{index}".encode())
    reader = MetadataReader()
    events: list[tuple[str, str]] = []
    event_lock = Lock()
    queue, analyzer, _exporter, _repository, events, _lock = make_queue(reader, events, event_lock)
    output_folder = tmp_path / "exports"
    try:
        queue.add_sources(sources)
        wait_for(lambda: queue.snapshot().state is QueueState.IDLE)
        queue.set_export_folder(output_folder)
        queue.start()
        wait_for(lambda: queue.snapshot().state is QueueState.COMPLETED)

        assert analyzer.calls == [str(source) for source in sources]
        metadata_end_positions = [
            position for position, event in enumerate(events) if event[0] == "metadata_end"
        ]
        first_analysis_position = events.index(("analyze", str(sources[0])))
        assert metadata_end_positions
        assert max(metadata_end_positions) < first_analysis_position
        assert [item.status for item in queue.snapshot().items] == [
            QueueItemStatus.COMPLETED,
            QueueItemStatus.COMPLETED,
            QueueItemStatus.COMPLETED,
        ]
        assert [item.output_path for item in queue.snapshot().items] == [
            str(output_folder / f"book-{index}.epub") for index in range(3)
        ]
        for index in range(2):
            cleanup_position = events.index(("cleanup", f"queue-project-{index + 1}"))
            next_analysis_position = events.index(("analyze", str(sources[index + 1])))
            assert cleanup_position < next_analysis_position
    finally:
        queue.close()


def test_metadata_and_cover_choices_are_independent_per_book_and_preview_is_on_demand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sources = tuple(tmp_path / name for name in ("first.pdf", "custom.pdf", "none.pdf"))
    for source in sources:
        source.write_bytes(source.stem.encode())
    reader = MetadataReader(
        {
            str(sources[0]): {"title": "First title", "author": "First author", "language": "en"},
            str(sources[1]): {"title": "Custom title", "author": "Custom author", "language": "fr"},
            str(sources[2]): {"title": "No-cover title", "author": "No-cover author", "language": "de"},
        }
    )
    queue, analyzer, exporter, _repository, _events, _lock = make_queue(reader)
    analyzer.with_cover = True
    preview_calls: list[tuple[bytes, str]] = []

    def fake_preview(data: bytes, mime_type: str) -> bytes:
        preview_calls.append((data, mime_type))
        return b"bounded-preview"

    monkeypatch.setattr(
        "pdf_to_epub_converter.application.queue.create_cover_thumbnail",
        fake_preview,
    )
    try:
        queue.add_sources(sources)
        wait_for(lambda: queue.snapshot().state is QueueState.IDLE)
        items = queue.snapshot().items
        queue.update_item(items[0].item_id, cover=CoverChoice.first_page())
        queue.update_item(items[1].item_id, cover=CoverChoice.custom(VALID_PNG, "image/png"))
        queue.update_item(items[2].item_id, cover=CoverChoice.no_cover())
        queue.set_export_folder(tmp_path / "exports")
        queue.start()
        wait_for(lambda: queue.snapshot().state is QueueState.COMPLETED)

        assert preview_calls == []
        projects = exporter.projects
        assert [(project.metadata.title, project.metadata.authors, project.metadata.language) for project in projects] == [
            ("First title", ("First author",), "en"),
            ("Custom title", ("Custom author",), "fr"),
            ("No-cover title", ("No-cover author",), "de"),
        ]
        assert projects[0].cover_asset_id == "first-cover"
        assert projects[1].cover_asset_id == f"queue-cover-{items[1].item_id}"
        assert projects[2].cover_asset_id is None
        assert exporter.asset_readers[0].read("first-cover") == VALID_PNG  # type: ignore[attr-defined]
        assert exporter.asset_readers[1].read(projects[1].cover_asset_id) == VALID_PNG  # type: ignore[arg-type, attr-defined]
        with pytest.raises(KeyError):
            exporter.asset_readers[2].read("first-cover")  # type: ignore[attr-defined]

        preview = queue.preview_cover(items[0].item_id)
        assert preview.data == b"bounded-preview"
        assert queue.preview_cover(items[0].item_id) is preview
        assert len(preview_calls) == 1
        with pytest.raises(ValueError, match="no cover"):
            queue.preview_cover(items[2].item_id)
    finally:
        queue.close()


def test_existing_output_conflict_requires_fresh_ids_and_honors_each_action(tmp_path: Path) -> None:
    for action in ConflictAction:
        source = tmp_path / f"{action.value}.pdf"
        source.write_bytes(action.value.encode())
        output_folder = tmp_path / f"exports-{action.value}"
        output_folder.mkdir()
        output = output_folder / f"{source.stem}.epub"
        output.write_bytes(b"sentinel")
        reader = MetadataReader()
        queue, _analyzer, exporter, _repository, events, _lock = make_queue(reader)
        try:
            queue.add_sources((source,))
            wait_for(lambda queue=queue: queue.snapshot().state is QueueState.IDLE)
            queue.set_export_folder(output_folder)
            queue.start()
            wait_for(lambda queue=queue: queue.snapshot().state is QueueState.WAITING_CONFLICT)
            conflict = queue.snapshot().conflict
            assert conflict is not None
            assert conflict.output_path == str(output)
            with pytest.raises(ValueError, match="stale"):
                queue.resolve_conflict("wrong-item", conflict.operation_id, action)
            with pytest.raises(ValueError, match="stale"):
                queue.resolve_conflict(conflict.item_id, "wrong-operation", action)
            assert queue.snapshot().conflict == conflict
            with pytest.raises(RuntimeError, match="frozen"):
                queue.update_item(conflict.item_id, title="blocked")
            with pytest.raises(RuntimeError, match="frozen"):
                queue.set_export_folder(tmp_path / "other")
            with pytest.raises(RuntimeError, match="frozen"):
                queue.remove_item(conflict.item_id)

            queue.resolve_conflict(conflict.item_id, conflict.operation_id, action)
            wait_for(lambda queue=queue: not queue.snapshot().running)
            item = queue.snapshot().items[0]
            if action is ConflictAction.REPLACE:
                assert item.status is QueueItemStatus.COMPLETED
                assert output.read_bytes() == b"queue-project-1"
                assert exporter.projects
            elif action is ConflictAction.SKIP:
                assert item.status is QueueItemStatus.SKIPPED
                assert output.read_bytes() == b"sentinel"
                assert not exporter.projects
            else:
                assert item.status is QueueItemStatus.CANCELLED
                assert output.read_bytes() == b"sentinel"
                assert not exporter.projects
            cleanup_events = [event for event in events if event[0] == "cleanup"]
            if action is ConflictAction.REPLACE:
                assert cleanup_events == [("cleanup", "queue-project-1")]
            else:
                assert cleanup_events == []
            assert all(str(source) not in event and str(output) not in event for event in cleanup_events)
        finally:
            queue.close()


def test_same_stem_sources_share_a_conflict_destination_without_silent_overwrite(
    tmp_path: Path,
) -> None:
    first = tmp_path / "one" / "book.pdf"
    second = tmp_path / "two" / "book.pdf"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    reader = MetadataReader()
    queue, analyzer, exporter, _repository, _events, _lock = make_queue(reader)
    try:
        queue.add_sources((first, second))
        wait_for(lambda: queue.snapshot().state is QueueState.IDLE)
        queue.set_export_folder(tmp_path / "exports")
        queue.start()
        wait_for(lambda: queue.snapshot().state is QueueState.WAITING_CONFLICT)
        conflict = queue.snapshot().conflict
        assert conflict is not None
        assert conflict.source_path == str(second)
        assert conflict.output_path == str(tmp_path / "exports" / "book.epub")
        assert exporter.projects[0].source_path == str(first)
        assert analyzer.calls == [str(first), str(second)]
        first_output = Path(conflict.output_path).read_bytes()

        queue.resolve_conflict(conflict.item_id, conflict.operation_id, ConflictAction.SKIP)
        wait_for(lambda: queue.snapshot().state is QueueState.COMPLETED)
        assert [item.status for item in queue.snapshot().items] == [
            QueueItemStatus.COMPLETED,
            QueueItemStatus.SKIPPED,
        ]
        assert Path(conflict.output_path).read_bytes() == first_output
        assert len(exporter.projects) == 1
    finally:
        queue.close()


def test_cancel_preserves_successes_and_leaves_unstarted_rows_ready(tmp_path: Path) -> None:
    sources = tuple(tmp_path / f"book-{index}.pdf" for index in range(3))
    for source in sources:
        source.write_bytes(source.stem.encode())
    reader = MetadataReader()
    queue, _analyzer, exporter, _repository, _events, _lock = make_queue(reader)
    exporter.block_sources.add(str(sources[1]))
    try:
        queue.add_sources(sources)
        wait_for(lambda: queue.snapshot().state is QueueState.IDLE)
        queue.set_export_folder(tmp_path / "exports")
        queue.start()
        assert exporter.started.wait(3)
        running = queue.snapshot()
        assert [item.status for item in running.items] == [
            QueueItemStatus.COMPLETED,
            QueueItemStatus.RUNNING,
            QueueItemStatus.READY,
        ]
        with pytest.raises(RuntimeError, match="frozen"):
            queue.update_item(running.items[0].item_id, title="blocked")
        with pytest.raises(RuntimeError, match="frozen"):
            queue.set_export_folder(tmp_path / "other")
        with pytest.raises(RuntimeError, match="frozen"):
            queue.remove_item(running.items[2].item_id)

        queue.cancel()
        exporter.release.set()
        wait_for(lambda: queue.snapshot().state is QueueState.IDLE)
        final = queue.snapshot()
        assert [item.status for item in final.items] == [
            QueueItemStatus.COMPLETED,
            QueueItemStatus.CANCELLED,
            QueueItemStatus.READY,
        ]
        assert final.items[0].output_path is not None
        assert Path(final.items[0].output_path).read_bytes() == b"queue-project-1"
    finally:
        exporter.release.set()
        queue.close()


def test_close_cancels_waits_and_cleans_only_the_project_scope(tmp_path: Path) -> None:
    source = tmp_path / "close-me.pdf"
    source.write_bytes(b"close me")
    output_folder = tmp_path / "exports"
    reader = MetadataReader()
    queue, _analyzer, exporter, _repository, events, _lock = make_queue(reader)
    exporter.block_sources.add(str(source))
    try:
        queue.add_sources((source,))
        wait_for(lambda: queue.snapshot().state is QueueState.IDLE)
        queue.set_export_folder(output_folder)
        queue.start()
        assert exporter.started.wait(3)

        close_finished = Event()

        def close_queue() -> None:
            queue.close()
            close_finished.set()

        close_thread = Thread(target=close_queue)
        close_thread.start()
        wait_for(lambda: not queue.snapshot().close_ready)
        assert close_thread.is_alive()
        assert not [event for event in events if event[0] == "cleanup"]

        exporter.release.set()
        assert close_finished.wait(3)
        close_thread.join(timeout=1)
        snapshot = queue.snapshot()
        assert snapshot.state is QueueState.CLOSED
        assert snapshot.close_ready
        cleanup_events = [event for event in events if event[0] == "cleanup"]
        assert cleanup_events == [("cleanup", "queue-project-1")]
        assert cleanup_events[0][1] not in {str(source), str(output_folder / "close-me.epub")}
    finally:
        exporter.release.set()
        queue.close()


def test_source_change_and_missing_failures_include_readd_guidance(tmp_path: Path) -> None:
    changed = tmp_path / "changed.pdf"
    changed.write_bytes(b"original")
    reader = MetadataReader()
    queue, analyzer, _exporter, _repository, _events, _lock = make_queue(reader)
    try:
        queue.add_sources((changed,))
        wait_for(lambda: queue.snapshot().state is QueueState.IDLE)
        changed.write_bytes(b"different content")
        queue.set_export_folder(tmp_path / "changed-exports")
        queue.start()
        wait_for(lambda: queue.snapshot().state is QueueState.COMPLETED)
        changed_item = queue.snapshot().items[0]
        assert changed_item.status is QueueItemStatus.FAILED
        assert changed_item.error_code == "source_changed"
        assert changed_item.guidance is not None
        assert "remove" in changed_item.guidance.lower()
        assert "re-add" in changed_item.guidance.lower()
        assert analyzer.calls == []
    finally:
        queue.close()

    missing = tmp_path / "missing.pdf"
    missing.write_bytes(b"will disappear")
    reader = MetadataReader()
    queue, _analyzer, _exporter, _repository, _events, _lock = make_queue(reader)
    try:
        queue.add_sources((missing,))
        wait_for(lambda: queue.snapshot().state is QueueState.IDLE)
        missing.unlink()
        queue.set_export_folder(tmp_path / "missing-exports")
        queue.start()
        wait_for(lambda: queue.snapshot().state is QueueState.COMPLETED)
        missing_item = queue.snapshot().items[0]
        assert missing_item.status is QueueItemStatus.FAILED
        assert missing_item.error_code == "source_missing"
        assert missing_item.guidance is not None
        assert "remove" in missing_item.guidance.lower()
        assert "re-add" in missing_item.guidance.lower()
    finally:
        queue.close()


def test_queue_exposes_no_autosave_or_page_thumbnail_state(tmp_path: Path) -> None:
    source = tmp_path / "plain.pdf"
    source.write_bytes(b"plain")
    queue, _analyzer, _exporter, _repository, _events, _lock = make_queue(MetadataReader())
    try:
        queue.add_sources((source,))
        wait_for(lambda: queue.snapshot().state is QueueState.IDLE)
        assert not hasattr(queue, "save_draft")
        assert not hasattr(queue, "autosave")
        assert not hasattr(queue, "draft")
        assert not hasattr(queue.snapshot().items[0], "thumbnail")
    finally:
        queue.close()


def test_retry_failed_only_retries_failed_rows_and_leaves_cancelled_rows(tmp_path: Path) -> None:
    failed_source = tmp_path / "failed.pdf"
    cancelled_source = tmp_path / "cancelled.pdf"
    successful_source = tmp_path / "successful.pdf"
    failed_source.write_bytes(b"failed")
    cancelled_source.write_bytes(b"cancelled")
    successful_source.write_bytes(b"successful")
    reader = MetadataReader()
    queue, analyzer, _exporter, _repository, _events, _lock = make_queue(reader)
    analyzer.outcomes[str(failed_source)] = "fail"
    analyzer.outcomes[str(cancelled_source)] = "cancel"
    try:
        queue.add_sources((failed_source, cancelled_source, successful_source))
        wait_for(lambda: queue.snapshot().state is QueueState.IDLE)
        queue.set_export_folder(tmp_path / "exports")
        queue.start()
        wait_for(lambda: queue.snapshot().state is QueueState.COMPLETED)
        assert [item.status for item in queue.snapshot().items] == [
            QueueItemStatus.FAILED,
            QueueItemStatus.CANCELLED,
            QueueItemStatus.COMPLETED,
        ]

        analyzer.outcomes.pop(str(failed_source))
        queue.retry_failed()
        wait_for(lambda: queue.snapshot().state is QueueState.COMPLETED)
        assert [item.status for item in queue.snapshot().items] == [
            QueueItemStatus.COMPLETED,
            QueueItemStatus.CANCELLED,
            QueueItemStatus.COMPLETED,
        ]
        assert analyzer.calls == [
            str(failed_source),
            str(cancelled_source),
            str(successful_source),
            str(failed_source),
        ]
    finally:
        queue.close()


def test_retry_failed_on_cancelled_only_queue_is_a_noop(tmp_path: Path) -> None:
    source = tmp_path / "cancelled-only.pdf"
    source.write_bytes(b"cancelled")
    reader = MetadataReader()
    queue, analyzer, _exporter, _repository, _events, _lock = make_queue(reader)
    analyzer.outcomes[str(source)] = "cancel"
    try:
        queue.add_sources((source,))
        wait_for(lambda: queue.snapshot().state is QueueState.IDLE)
        queue.set_export_folder(tmp_path / "exports")
        queue.start()
        wait_for(lambda: queue.snapshot().state is QueueState.COMPLETED)
        before = queue.snapshot()

        after = queue.retry_failed()

        assert after == before
        assert after.items[0].status is QueueItemStatus.CANCELLED
        assert analyzer.calls == [str(source)]

        analyzer.outcomes.pop(str(source))
        queue.start()
        wait_for(lambda: queue.snapshot().state is QueueState.COMPLETED)
        assert queue.snapshot().items[0].status is QueueItemStatus.COMPLETED
        assert analyzer.calls == [str(source), str(source)]
    finally:
        queue.close()
