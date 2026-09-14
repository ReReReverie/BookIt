"""Focused contract tests for repository, asset, and EPUB service boundaries."""

from __future__ import annotations

import base64
from collections.abc import Sequence
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any

import pytest

from pdf_to_epub_converter.domain.contracts import (
    AssetReader,
    AssetTransaction,
    CancellationRequested,
    EpubExporter,
    EpubValidator,
    IncompleteProjectError,
    InvalidAssetMetadataError,
    OperationErrorCode,
    OutputReplacementError,
    ProjectAssetClosureError,
    ProjectIdentityError,
    ProjectNotExportableError,
    ProjectRepository,
    ProjectSnapshot,
    ProjectSnapshotTransaction,
    RepositoryError,
    SourceMissingError,
    ValidationFailedError,
    commit_project_snapshot,
    compute_asset_metadata,
    ensure_project_complete,
    ensure_project_exportable,
    format_validation_issues,
    require_valid_epub,
    run_analysis,
    run_export,
    save_complete_project,
    save_project_draft,
    stage_asset,
    stage_cover_asset,
)
from pdf_to_epub_converter.domain.models import (
    AnalysisOptions,
    AnalysisResult,
    AssetMetadata,
    BookMetadata,
    ConversionProject,
    ExportOptions,
    ExportResult,
    ImageBlock,
    OperationStatus,
    PageAnalysis,
    PageBreakBlock,
    PageClassification,
    ParagraphBlock,
    ProjectWarning,
    RelinkOutcome,
    SourceFingerprint,
    ValidationIssue,
)
from pdf_to_epub_converter.domain.serialization import project_from_dict

PNG_DATA = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _source_fingerprint(path: str = "book.pdf") -> SourceFingerprint:
    return SourceFingerprint(path, 1, 1, "a" * 64)


def _migrated_zero_page_project() -> ConversionProject:
    """Load a provisional completion that migration must make incomplete."""

    return project_from_dict(
        {
            "schema_version": 0,
            "project": {
                "project_id": "legacy-zero-page",
                "source_path": "legacy.pdf",
                "source_fingerprint": {
                    "source_path": "legacy.pdf",
                    "size_bytes": 100,
                    "modified_time_ns": 200,
                    "sha256": "b" * 64,
                },
                "source_link_status": RelinkOutcome.MATCHED.value,
                "metadata": {"title": "Legacy empty analysis"},
                "page_analyses": [],
                "chapters": [],
                "warnings": [],
                "analysis_complete": True,
            },
        }
    )


def _complete_project(project_id: str = "project-1") -> ConversionProject:
    path = "book.pdf"
    page = PageAnalysis(
        page_index=0,
        classification=PageClassification.TEXT,
        content_blocks=[ParagraphBlock("Analyzed text")],
    )
    return ConversionProject(
        project_id=project_id,
        source_path=path,
        source_fingerprint=_source_fingerprint(path),
        source_link_status=RelinkOutcome.MATCHED,
        page_analyses=[page],
        analysis_complete=True,
    )


def _project_with_asset(project_id: str = "project-1") -> ConversionProject:
    image = ImageBlock(
        asset_id="page-image",
        is_full_page=True,
        mime_type="image/png",
        reading_order=0,
    )
    page_break = PageBreakBlock(reading_order=1)
    page = PageAnalysis(
        page_index=0,
        classification=PageClassification.IMAGE,
        content_blocks=[image, page_break],
        warnings=[ProjectWarning("no_text_layer", "The page has no text layer.", page_index=0)],
        has_text_layer=False,
    )
    path = "book.pdf"
    return ConversionProject(
        project_id=project_id,
        source_path=path,
        source_fingerprint=_source_fingerprint(path),
        source_link_status=RelinkOutcome.MATCHED,
        page_analyses=[page],
        analysis_complete=True,
    )


@dataclass
class ReadableAssetReader:
    """Small in-memory reader with the same integrity shape as an adapter."""

    project_id: str
    stored: dict[str, tuple[AssetMetadata, bytes]] = field(default_factory=dict)

    def exists(self, asset_id: str) -> bool:
        return asset_id in self.stored

    def metadata(self, asset_id: str) -> AssetMetadata:
        try:
            return self.stored[asset_id][0]
        except KeyError as error:
            raise FileNotFoundError(asset_id) from error

    def read(self, asset_id: str) -> bytes:
        metadata, data = self.stored[asset_id]
        if sha256(data).hexdigest() != metadata.sha256 or len(data) != metadata.size_bytes:
            raise RepositoryError("asset bytes do not match metadata")
        return data


class ReadableAssetTransaction(ReadableAssetReader):
    """In-memory staged transaction used to exercise commit preconditions."""

    def __init__(self, project_id: str, base_revision: int | None = None) -> None:
        super().__init__(project_id)
        self._base_revision = base_revision
        self.commit_called = False
        self.abort_called = False

    @property
    def base_revision(self) -> int | None:
        return self._base_revision

    def stage_asset(self, asset_id: str, data: bytes, mime_type: str) -> AssetMetadata:
        metadata = compute_asset_metadata(asset_id, data, mime_type)
        self.stored[asset_id] = (metadata, data)
        return metadata

    def commit(self, project: ConversionProject) -> ProjectSnapshot:
        self.commit_called = True
        next_revision = 0 if self.base_revision is None else self.base_revision + 1
        return ProjectSnapshot(
            project,
            next_revision,
            ReadableAssetReader(self.project_id, self.stored.copy()),
        )

    def abort(self) -> None:
        self.abort_called = True
        self.stored.clear()


class RecordingExporter:
    """Exporter fake that records whether the service reached the adapter."""

    def __init__(self, result: ExportResult | None = None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls = 0

    def export(
        self,
        project: ConversionProject,
        options: ExportOptions,
        asset_reader: AssetReader,
        validator: EpubValidator,
        *,
        progress: Any = None,
        cancellation: Any = None,
    ) -> ExportResult:
        self.calls += 1
        if self.error is not None:
            raise self.error
        assert self.result is not None
        return self.result


class EmptyValidator:
    def validate(
        self,
        archive_path: str,
        *,
        progress: Any = None,
        cancellation: Any = None,
    ) -> Sequence[ValidationIssue]:
        return ()


class FindingValidator:
    def __init__(self, issues: Sequence[ValidationIssue]) -> None:
        self.issues = tuple(issues)

    def validate(
        self,
        archive_path: str,
        *,
        progress: Any = None,
        cancellation: Any = None,
    ) -> Sequence[ValidationIssue]:
        return self.issues


class RecordingRepository:
    def __init__(self, snapshot: ProjectSnapshot) -> None:
        self.snapshot = snapshot
        self.saved_projects: list[ConversionProject] = []
        self.drafts: list[tuple[ConversionProject, int | None]] = []

    def begin_snapshot(
        self, project_id: str, *, expected_revision: int | None = None
    ) -> ProjectSnapshotTransaction:
        return ReadableAssetTransaction(project_id, expected_revision)

    def load_snapshot(self, project_id: str) -> ProjectSnapshot:
        return self.snapshot

    def save(
        self, project: ConversionProject, *, expected_revision: int | None = None
    ) -> ProjectSnapshot:
        self.saved_projects.append(project)
        return self.snapshot

    def save_draft(
        self, project: ConversionProject, *, expected_revision: int | None = None
    ) -> None:
        self.drafts.append((project, expected_revision))

    def delete(self, project_id: str) -> None:
        return None

    def list_project_ids(self) -> Sequence[str]:
        return (self.snapshot.project.project_id,)


class CancellationTokenFake:
    def __init__(self, cancelled: bool = False) -> None:
        self.is_cancelled = cancelled

    def raise_if_cancelled(self) -> None:
        if self.is_cancelled:
            raise CancellationRequested()


def test_staging_computes_stable_metadata_and_abort_cleans_staged_bytes() -> None:
    transaction = ReadableAssetTransaction("project-1")
    expected = compute_asset_metadata("image-1", b"bytes", "image/png")

    actual = stage_asset(transaction, "image-1", b"bytes", "image/png")

    assert actual == expected
    assert transaction.metadata("image-1") == expected
    transaction.abort()
    assert transaction.abort_called is True
    assert transaction.exists("image-1") is False


def test_standalone_cover_is_validated_staged_and_closed_by_commit() -> None:
    project = _complete_project()
    project = project.replace(metadata=BookMetadata(cover_asset_id="custom-cover"))
    transaction = ReadableAssetTransaction(project.project_id)

    metadata = stage_cover_asset(transaction, "custom-cover", PNG_DATA, "image/png")
    snapshot = commit_project_snapshot(transaction, project)

    assert metadata.mime_type == "image/png"
    assert snapshot.assets.read("custom-cover") == PNG_DATA
    assert snapshot.project.asset_ids == ("custom-cover",)


def test_standalone_cover_rejects_bad_format_before_staging() -> None:
    transaction = ReadableAssetTransaction("project-1")

    with pytest.raises(InvalidAssetMetadataError, match="valid PNG"):
        stage_cover_asset(transaction, "custom-cover", b"not-an-image", "image/png")

    assert transaction.abort_called is True
    assert transaction.stored == {}


def test_commit_rejects_incomplete_project_and_aborts_without_calling_adapter() -> None:
    transaction = ReadableAssetTransaction("project-1")
    incomplete = ConversionProject(project_id="project-1")

    with pytest.raises(IncompleteProjectError):
        commit_project_snapshot(transaction, incomplete)

    assert transaction.commit_called is False
    assert transaction.abort_called is True


def test_complete_and_export_guards_reject_migrated_zero_page_project() -> None:
    project = _migrated_zero_page_project()

    assert project.analysis_complete is False
    assert project.page_count == 0
    with pytest.raises(IncompleteProjectError):
        ensure_project_complete(project)
    with pytest.raises(ProjectNotExportableError) as raised:
        ensure_project_exportable(project)
    assert raised.value.error_code is OperationErrorCode.ANALYSIS_FAILED


def test_commit_requires_matching_identity_and_closed_asset_references() -> None:
    project = _project_with_asset()
    wrong_transaction = ReadableAssetTransaction("other-project")

    with pytest.raises(ProjectIdentityError):
        commit_project_snapshot(wrong_transaction, project)

    assert wrong_transaction.commit_called is False
    assert wrong_transaction.abort_called is True

    transaction = ReadableAssetTransaction(project.project_id)
    with pytest.raises(ProjectAssetClosureError):
        commit_project_snapshot(transaction, project)

    assert transaction.commit_called is False
    assert transaction.abort_called is True


def test_commit_publishes_only_after_asset_staging_and_returns_snapshot() -> None:
    project = _project_with_asset()
    transaction = ReadableAssetTransaction(project.project_id, base_revision=4)
    stage_asset(transaction, "page-image", b"image", "image/png")

    snapshot = commit_project_snapshot(transaction, project)

    assert snapshot.project.project_id == project.project_id
    assert snapshot.revision == 5
    assert snapshot.assets.project_id == project.project_id
    assert snapshot.assets.metadata("page-image").size_bytes == len(b"image")
    assert transaction.commit_called is True
    assert transaction.abort_called is False


def test_commit_preserves_primary_error_when_rollback_raises_base_exception() -> None:
    class RollbackFailure(BaseException):
        pass

    class FailingCommitTransaction(ReadableAssetTransaction):
        def __init__(self, project_id: str, primary_error: RuntimeError) -> None:
            super().__init__(project_id)
            self.primary_error = primary_error

        def commit(self, project: ConversionProject) -> ProjectSnapshot:
            raise self.primary_error

        def abort(self) -> None:
            self.abort_called = True
            raise RollbackFailure("rollback failed")

    project = _complete_project()
    primary_error = RuntimeError("commit failed")
    transaction = FailingCommitTransaction(project.project_id, primary_error)

    with pytest.raises(RuntimeError) as raised:
        commit_project_snapshot(transaction, project)

    assert raised.value is primary_error
    assert raised.value.__notes__ == ["transaction abort failed with RollbackFailure"]
    assert transaction.abort_called is True


def test_repository_helpers_separate_complete_save_from_recovery_draft() -> None:
    complete = _complete_project()
    snapshot = ProjectSnapshot(complete, 1, ReadableAssetReader(complete.project_id))
    repository = RecordingRepository(snapshot)

    save_complete_project(repository, complete)
    assert repository.saved_projects == [complete]

    draft = ConversionProject(project_id=complete.project_id)
    save_project_draft(repository, draft, expected_revision=1)
    assert repository.drafts == [(draft, 1)]
    assert repository.load_snapshot(complete.project_id) == snapshot

    with pytest.raises(IncompleteProjectError):
        save_complete_project(repository, draft)
    with pytest.raises(ValueError):
        save_project_draft(repository, complete)


def test_complete_save_guard_rejects_migrated_zero_page_project_before_repository() -> None:
    complete = _complete_project()
    snapshot = ProjectSnapshot(complete, 1, ReadableAssetReader(complete.project_id))
    repository = RecordingRepository(snapshot)
    legacy_project = _migrated_zero_page_project()

    with pytest.raises(IncompleteProjectError):
        save_complete_project(repository, legacy_project)

    assert repository.saved_projects == []


def test_run_export_rejects_migrated_zero_page_project_before_exporter() -> None:
    project = _migrated_zero_page_project()
    exporter = RecordingExporter(
        ExportResult(
            status=OperationStatus.COMPLETED,
            output_path="book.epub",
            output_committed=True,
        )
    )

    result = run_export(
        exporter,
        project,
        ExportOptions("book.epub"),
        ReadableAssetReader(project.project_id),
        EmptyValidator(),
    )

    assert result.status is OperationStatus.FAILED
    assert result.error_code is OperationErrorCode.ANALYSIS_FAILED
    assert result.output_committed is False
    assert exporter.calls == 0


def test_run_export_rejects_reader_from_another_project_before_exporter() -> None:
    project = _complete_project("project-1")
    options = ExportOptions("book.epub")
    exporter = RecordingExporter(
        ExportResult(
            status=OperationStatus.COMPLETED,
            output_path=options.output_path,
            output_committed=True,
        )
    )

    result = run_export(
        exporter,
        project,
        options,
        ReadableAssetReader("project-2"),
        EmptyValidator(),
    )

    assert result.status is OperationStatus.FAILED
    assert result.error_code is OperationErrorCode.INVALID_METADATA
    assert exporter.calls == 0


def test_run_export_rejects_missing_referenced_asset_before_exporter() -> None:
    project = _project_with_asset()
    options = ExportOptions("book.epub")
    exporter = RecordingExporter()

    result = run_export(
        exporter,
        project,
        options,
        ReadableAssetReader(project.project_id),
        EmptyValidator(),
    )

    assert result.status is OperationStatus.FAILED
    assert result.error_code is OperationErrorCode.MISSING_ASSET
    assert exporter.calls == 0


def test_export_validation_is_mandatory() -> None:
    project = _complete_project()
    options = ExportOptions("book.epub", validate_epub=False)
    exporter = RecordingExporter()

    result = run_export(
        exporter,
        project,
        options,
        ReadableAssetReader(project.project_id),
        EmptyValidator(),
    )

    assert result.status is OperationStatus.FAILED
    assert result.error_code is OperationErrorCode.VALIDATION_FAILED
    assert exporter.calls == 0


def test_coded_validation_findings_survive_current_result_model() -> None:
    issues = (ValidationIssue("missing_nav", "navigation is missing", "OEBPS/nav.xhtml"),)

    with pytest.raises(ValidationFailedError) as raised:
        require_valid_epub(FindingValidator(issues), "temporary.epub")

    assert raised.value.issues == issues
    assert format_validation_issues(issues) == [
        "missing_nav (OEBPS/nav.xhtml): navigation is missing"
    ]


def test_run_export_maps_validation_failure_and_never_reports_committed_output() -> None:
    project = _complete_project()
    options = ExportOptions("book.epub")
    issues = (ValidationIssue("invalid_manifest", "manifest is invalid"),)
    exporter = RecordingExporter(error=ValidationFailedError(issues))

    result = run_export(
        exporter,
        project,
        options,
        ReadableAssetReader(project.project_id),
        EmptyValidator(),
    )

    assert result.status is OperationStatus.FAILED
    assert result.error_code is OperationErrorCode.VALIDATION_FAILED
    assert result.validation_errors == issues
    assert result.output_path is None
    assert result.output_committed is False


def test_run_export_normalizes_cancellation_without_output_commit() -> None:
    project = _complete_project()
    options = ExportOptions("book.epub")
    exporter = RecordingExporter(error=CancellationRequested())

    result = run_export(
        exporter,
        project,
        options,
        ReadableAssetReader(project.project_id),
        EmptyValidator(),
    )

    assert result.status is OperationStatus.CANCELLED
    assert result.error_code is OperationErrorCode.CANCELLED
    assert result.output_path is None
    assert result.output_committed is False


def test_file_not_found_mapping_is_contextual_and_typed_source_errors_are_stable() -> None:
    class MissingSourceAnalyzer:
        def analyze(
            self,
            source_path: str,
            options: AnalysisOptions,
            *,
            progress: Any = None,
            cancellation: Any = None,
        ) -> AnalysisResult:
            raise FileNotFoundError(source_path)

    analysis_result = run_analysis(MissingSourceAnalyzer(), "missing.pdf", AnalysisOptions())
    assert analysis_result.error_code is OperationErrorCode.SOURCE_MISSING

    class MissingOutputExporter(RecordingExporter):
        def export(self, *args: Any, **kwargs: Any) -> ExportResult:
            raise FileNotFoundError("temporary-output.epub")

    project = _complete_project()
    options = ExportOptions("book.epub")
    export_result = run_export(
        MissingOutputExporter(),
        project,
        options,
        ReadableAssetReader(project.project_id),
        EmptyValidator(),
    )
    assert export_result.error_code is OperationErrorCode.IO_ERROR

    class ExplicitlyMissingAnalyzer:
        def analyze(self, *args: Any, **kwargs: Any) -> AnalysisResult:
            raise SourceMissingError("missing.pdf")

    typed_result = run_analysis(ExplicitlyMissingAnalyzer(), "missing.pdf", AnalysisOptions())
    assert typed_result.error_code is OperationErrorCode.SOURCE_MISSING


def test_public_protocols_accept_readable_fakes() -> None:
    project = _complete_project()
    reader = ReadableAssetReader(project.project_id)
    transaction = ReadableAssetTransaction(project.project_id)
    repository = RecordingRepository(ProjectSnapshot(project, 0, reader))

    assert isinstance(reader, AssetReader)
    assert isinstance(transaction, AssetTransaction)
    assert isinstance(repository, ProjectRepository)
    assert isinstance(EmptyValidator(), EpubValidator)
    assert isinstance(RecordingExporter(), EpubExporter)


def test_output_replacement_error_has_stable_code() -> None:
    error = OutputReplacementError("replace failed")

    assert error.error_code is OperationErrorCode.OUTPUT_REPLACE_FAILED

    project = _complete_project()
    result = run_export(
        RecordingExporter(error=error),
        project,
        ExportOptions("book.epub"),
        ReadableAssetReader(project.project_id),
        EmptyValidator(),
    )
    assert result.error_code is OperationErrorCode.OUTPUT_REPLACE_FAILED
    assert result.output_committed is False
