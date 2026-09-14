"""Synchronous boundaries between the domain and application adapters.

The protocols are intentionally free of Qt, PDF, EPUB, and filesystem types.
Workers may raise :class:`CancellationRequested` internally.  Application
services should call :func:`run_analysis` or :func:`run_export` so that
cooperative cancellation becomes a normal result at the UI boundary.

The repository contracts make one project the ownership boundary for both its
JSON snapshot and binary assets.  The helper functions in this module are the
executable precondition checks that adapters should call before committing a
snapshot or handing assets to the EPUB exporter.
"""

from __future__ import annotations

import struct
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import Protocol, runtime_checkable

from .models import (
    MAX_IMAGE_HEIGHT,
    MAX_IMAGE_PIXELS,
    MAX_IMAGE_WIDTH,
    SUPPORTED_COVER_MIME_TYPES,
    AnalysisOptions,
    AnalysisResult,
    AssetMetadata,
    ConversionProject,
    ExportOptions,
    ExportResult,
    ImageBlock,
    OperationStatus,
    ProgressUpdate,
    RelinkOutcome,
    ValidationIssue,
)
from .models import OperationErrorCode as _OperationErrorCode

OperationErrorCode = _OperationErrorCode


class DomainOperationError(RuntimeError):
    """Base exception for an adapter error with a stable result code."""

    def __init__(self, message: str, error_code: OperationErrorCode) -> None:
        super().__init__(message)
        self.error_code = error_code

    @property
    def code(self) -> OperationErrorCode:
        """Alias for callers that refer to the stable code as ``code``."""

        return self.error_code


class CancellationRequested(DomainOperationError):
    """Raised cooperatively inside a worker after cancellation was requested."""

    def __init__(self, message: str = "operation cancelled") -> None:
        super().__init__(message, OperationErrorCode.CANCELLED)


class RepositoryError(DomainOperationError):
    """Base error for project and asset repository failures."""

    def __init__(
        self,
        message: str,
        error_code: OperationErrorCode = OperationErrorCode.IO_ERROR,
    ) -> None:
        super().__init__(message, error_code)


class ProjectNotFoundError(RepositoryError):
    """Raised when a requested committed project snapshot does not exist."""

    def __init__(self, project_id: str) -> None:
        super().__init__(f"project {project_id!r} was not found", OperationErrorCode.IO_ERROR)


class RevisionConflictError(RepositoryError):
    """Raised when a snapshot CAS token no longer names the current revision."""

    def __init__(self, project_id: str, expected: int | None, actual: int | None) -> None:
        super().__init__(
            f"project {project_id!r} revision conflict: expected {expected}, actual {actual}",
            OperationErrorCode.REVISION_CONFLICT,
        )


class AssetNotFoundError(RepositoryError):
    """Raised when a project snapshot references an asset that is not present."""

    def __init__(self, project_id: str, asset_id: str) -> None:
        super().__init__(
            f"asset {asset_id!r} is missing from project {project_id!r}",
            OperationErrorCode.MISSING_ASSET,
        )


class AssetIntegrityError(RepositoryError):
    """Raised when stored bytes or staged metadata fail integrity verification."""

    def __init__(self, project_id: str, asset_id: str, detail: str | None = None) -> None:
        suffix = f": {detail}" if detail else ""
        super().__init__(
            f"asset {asset_id!r} failed integrity verification in project {project_id!r}{suffix}",
            OperationErrorCode.MISSING_ASSET,
        )


class InvalidAssetMetadataError(RepositoryError):
    """Raised when an asset reader returns metadata inconsistent with its ID."""

    def __init__(self, project_id: str, asset_id: str, detail: str) -> None:
        super().__init__(
            f"asset {asset_id!r} has invalid metadata in project {project_id!r}: {detail}",
            OperationErrorCode.INVALID_METADATA,
        )


class SnapshotStateError(RepositoryError):
    """Raised when a transaction is committed or aborted more than once."""


class ProjectIdentityError(RepositoryError):
    """Raised when a project, transaction, or asset reader has different IDs."""

    def __init__(self, expected_project_id: str, actual_project_id: str) -> None:
        super().__init__(
            "project identity mismatch: "
            f"expected {expected_project_id!r}, got {actual_project_id!r}",
            OperationErrorCode.INVALID_METADATA,
        )


class ProjectAssetClosureError(AssetNotFoundError):
    """Raised when a project reference is not staged or readable before commit."""


class IncompleteProjectError(RepositoryError):
    """Raised when an incomplete analysis is submitted as a committed snapshot."""

    def __init__(self, project_id: str) -> None:
        super().__init__(
            f"incomplete project {project_id!r} can be saved only as a draft",
            OperationErrorCode.ANALYSIS_FAILED,
        )


class SourceMissingError(DomainOperationError):
    """Raised when the source PDF cannot be read at an analysis boundary."""

    def __init__(self, source_path: str | None = None) -> None:
        path_text = f" {source_path!r}" if source_path else ""
        super().__init__(f"source PDF{path_text} is missing", OperationErrorCode.SOURCE_MISSING)


class SourceChangedError(DomainOperationError):
    """Raised when source content no longer matches the analyzed fingerprint."""

    def __init__(self, source_path: str | None = None) -> None:
        path_text = f" {source_path!r}" if source_path else ""
        super().__init__(
            f"source PDF{path_text} changed and requires reanalysis",
            OperationErrorCode.SOURCE_CHANGED,
        )


class InvalidMetadataError(DomainOperationError):
    """Raised when project or EPUB metadata is not valid for the operation."""

    def __init__(self, message: str) -> None:
        super().__init__(message, OperationErrorCode.INVALID_METADATA)


class ValidationConfigurationError(DomainOperationError):
    """Raised when an export is attempted without its required validator."""

    def __init__(self, message: str) -> None:
        super().__init__(message, OperationErrorCode.VALIDATION_FAILED)


class ValidationFailedError(DomainOperationError):
    """Raised for coded findings returned by the EPUB validator."""

    def __init__(self, issues: Sequence[ValidationIssue]) -> None:
        normalized_issues = _normalize_validation_issues(issues)
        if not normalized_issues:
            raise ValueError("validation failure requires at least one ValidationIssue")
        self.issues = normalized_issues
        message = "; ".join(issue.format() for issue in normalized_issues)
        super().__init__(message, OperationErrorCode.VALIDATION_FAILED)


class OutputWriteError(DomainOperationError):
    """Raised when temporary EPUB output cannot be written."""

    def __init__(self, message: str) -> None:
        super().__init__(message, OperationErrorCode.IO_ERROR)


class OutputReplacementError(DomainOperationError):
    """Raised when the validated temporary EPUB cannot replace its destination."""

    def __init__(self, message: str) -> None:
        super().__init__(message, OperationErrorCode.OUTPUT_REPLACE_FAILED)


# Descriptive aliases make adapter-specific naming choices harmless at the
# boundary while keeping one stable error-code implementation.
InvalidProjectMetadataError = InvalidMetadataError
OutputReplaceError = OutputReplacementError


class ProjectNotExportableError(DomainOperationError):
    """Raised when stale, missing, or incomplete source state blocks export."""

    def __init__(self, message: str, error_code: OperationErrorCode) -> None:
        super().__init__(message, error_code)


@runtime_checkable
class CancellationToken(Protocol):
    """Read-only cancellation state shared by analysis and export workers."""

    @property
    def is_cancelled(self) -> bool:
        """Return whether the operation should stop as soon as practical."""

    def raise_if_cancelled(self) -> None:
        """Raise :class:`CancellationRequested` when cancellation was requested."""


@runtime_checkable
class ProgressReporter(Protocol):
    """Sink for progress updates; UI adapters may translate them to Qt signals."""

    def report(self, update: ProgressUpdate) -> None:
        """Publish one progress update."""


@runtime_checkable
class AssetReader(Protocol):
    """Read-only view of assets belonging to one committed project snapshot.

    The reader is project-scoped.  ``metadata`` is stable for the lifetime of
    the snapshot and describes the exact bytes returned by ``read``.  A reader
    must raise a typed repository error, or return ``False`` from ``exists``,
    when an asset is not present; it must not silently read another project's
    asset with the same ID.
    """

    @property
    def project_id(self) -> str:
        """Return the owning project identifier."""

    def exists(self, asset_id: str) -> bool:
        """Return whether an asset is present in this project scope."""

    def metadata(self, asset_id: str) -> AssetMetadata:
        """Return MIME type, digest, and size metadata for an asset."""

    def read(self, asset_id: str) -> bytes:
        """Read bytes after verifying the committed digest and size."""


ReadOnlyAssetSource = AssetReader


@runtime_checkable
class AssetTransaction(AssetReader, Protocol):
    """Project-scoped staged asset transaction.

    A transaction starts from ``base_revision`` and owns all temporary staged
    bytes until either ``commit`` or ``abort``.  Staging never changes the
    committed snapshot.  Implementations must make ``commit`` compare-and-swap
    against the base revision, durably write every staged asset before making
    project JSON references visible, and publish no new state if the commit
    fails.  ``abort`` must remove every staged temporary asset and be safe to
    call while handling a failed commit.
    """

    @property
    def base_revision(self) -> int | None:
        """Revision observed when the transaction began."""

    def stage_asset(self, asset_id: str, data: bytes, mime_type: str) -> AssetMetadata:
        """Stage bytes and return stable metadata computed from those bytes."""

    def commit(self, project: ConversionProject) -> ProjectSnapshot:
        """Atomically publish the complete project and staged assets."""

    def abort(self) -> None:
        """Discard staged assets without changing the committed snapshot."""


@runtime_checkable
class ProjectSnapshotTransaction(AssetTransaction, Protocol):
    """Compatibility name for the project snapshot transaction contract."""


@dataclass(frozen=True, slots=True)
class ProjectSnapshot:
    """A committed complete project revision and its read-only asset source."""

    project: ConversionProject
    revision: int
    assets: AssetReader

    def __post_init__(self) -> None:
        if not isinstance(self.project, ConversionProject):
            raise ValueError("project must be a ConversionProject")  # noqa: TRY004 - stable constructor contract
        if type(self.revision) is not int or self.revision < 0:
            raise ValueError("revision must be a non-negative integer")
        if not isinstance(self.assets, AssetReader):
            raise ValueError("assets must implement AssetReader")  # noqa: TRY004 - stable constructor contract
        if self.assets.project_id != self.project.project_id:
            raise ValueError("asset source must belong to the snapshot project")
        ensure_project_complete(self.project)
        validate_project_asset_closure(self.project, self.assets)


@runtime_checkable
class ProjectAnalyzer(Protocol):
    """Analyze one PDF synchronously inside a caller-owned worker."""

    def analyze(
        self,
        source_path: str,
        options: AnalysisOptions,
        *,
        progress: ProgressReporter | None = None,
        cancellation: CancellationToken | None = None,
    ) -> AnalysisResult:
        """Return a result or raise ``CancellationRequested`` cooperatively."""


@runtime_checkable
class EpubValidator(Protocol):
    """Validate a generated temporary EPUB archive before replacement.

    Validation is mandatory for every export.  The archive path is temporary,
    not the requested destination, and findings retain their stable code and
    optional path through :class:`ValidationIssue`.
    """

    def validate(
        self,
        archive_path: str,
        *,
        progress: ProgressReporter | None = None,
        cancellation: CancellationToken | None = None,
    ) -> Sequence[ValidationIssue]:
        """Return typed structural issues; an empty sequence means valid."""


@runtime_checkable
class EpubExporter(Protocol):
    """Generate an EPUB 3.0 using explicitly injected read-only dependencies.

    Implementations must write to a unique temporary archive, validate that
    temporary path with the supplied validator, check cancellation before
    replacement, and atomically replace ``options.output_path`` only after
    successful validation.  Any validation, cancellation, write, or replace
    failure must clean up the temporary path and leave an existing destination
    untouched.  The returned result must never report an output as committed
    for a failed or cancelled operation.
    """

    def export(
        self,
        project: ConversionProject,
        options: ExportOptions,
        asset_reader: AssetReader,
        validator: EpubValidator,
        *,
        progress: ProgressReporter | None = None,
        cancellation: CancellationToken | None = None,
    ) -> ExportResult:
        """Write, validate, and atomically replace the requested EPUB output."""


@runtime_checkable
class ProjectRepository(Protocol):
    """Repository that owns committed project JSON and its asset snapshots.

    ``save`` is the complete-snapshot path.  It must reject incomplete
    projects, use the transaction's project ID and base revision as a CAS
    guard, and make durable assets visible before the JSON references them.
    ``save_draft`` is separate recovery state: its expected revision is the
    last completed revision, its draft revision is independent, and writing a
    draft must never replace or hide the last completed snapshot returned by
    ``load_snapshot``.  A failed draft write leaves that snapshot readable.
    """

    def begin_snapshot(
        self, project_id: str, *, expected_revision: int | None = None
    ) -> ProjectSnapshotTransaction:
        """Start a project-scoped transaction guarded by a revision token.

        ``None`` means that the caller expects no existing committed revision;
        it is not an unconditional overwrite.  Existing projects must pass
        their last completed revision explicitly.
        """

    def load_snapshot(self, project_id: str) -> ProjectSnapshot:
        """Load the last committed complete snapshot, never an incomplete draft."""

    def save(
        self, project: ConversionProject, *, expected_revision: int | None = None
    ) -> ProjectSnapshot:
        """Commit a complete project with compare-and-swap revision semantics.

        ``None`` is the create-if-absent token.  A replacement must name the
        last completed revision so concurrent saves fail with
        :class:`RevisionConflictError` instead of overwriting one another.
        """

    def save_draft(
        self, project: ConversionProject, *, expected_revision: int | None = None
    ) -> None:
        """Persist incomplete recovery state without replacing the last-good snapshot.

        The token is checked against the last completed revision.  Draft
        revisions are independent recovery metadata and are never returned by
        ``load_snapshot``.
        """

    def delete(self, project_id: str) -> None:
        """Delete a project and only assets owned by its committed/draft snapshots."""

    def list_project_ids(self) -> Sequence[str]:
        """Return saved project identifiers in a stable display order."""


@runtime_checkable
class AssetStore(AssetReader, Protocol):
    """Legacy adapter shape; new code should use project transactions.

    Implementations must scope this interface to one project and must not
    expose it directly to EPUB export, which receives :class:`AssetReader`.
    """

    def put(self, asset_id: str, data: bytes, mime_type: str) -> AssetMetadata:
        """Store one asset in the adapter's explicitly selected project scope."""

    def delete(self, asset_id: str) -> None:
        """Delete one unreferenced asset from the selected project scope."""


def compute_asset_metadata(asset_id: str, data: bytes, mime_type: str) -> AssetMetadata:
    """Compute deterministic metadata for staged bytes.

    Adapters should use this helper rather than duplicating digest and size
    calculations.  It also makes invalid asset input fail before any write.
    """

    if type(data) is not bytes:
        raise TypeError("asset data must be bytes")
    try:
        return AssetMetadata(
            asset_id=asset_id,
            mime_type=mime_type,
            sha256=sha256(data).hexdigest(),
            size_bytes=len(data),
        )
    except ValueError as error:
        raise InvalidAssetMetadataError(
            project_id="<unassigned>",
            asset_id=asset_id,
            detail=str(error),
        ) from error


asset_metadata_for = compute_asset_metadata


def stage_asset(
    transaction: AssetTransaction,
    asset_id: str,
    data: bytes,
    mime_type: str,
) -> AssetMetadata:
    """Stage one asset and verify that the adapter returned matching metadata.

    The transaction is aborted if staging fails or returns metadata that does
    not describe the supplied bytes.  Callers can then safely retry with a new
    transaction without leaking temporary assets.
    """

    _require_asset_transaction(transaction)
    try:
        expected = compute_asset_metadata(asset_id, data, mime_type)
        actual = transaction.stage_asset(asset_id, data, mime_type)
    except BaseException as staging_error:
        _abort_quietly(transaction, original_error=staging_error)
        raise
    if not isinstance(actual, AssetMetadata):
        metadata_error = InvalidAssetMetadataError(
            transaction.project_id,
            asset_id,
            "stage_asset must return AssetMetadata",
        )
        _abort_quietly(transaction, original_error=metadata_error)
        raise metadata_error
    if not _same_asset_metadata(actual, expected):
        integrity_error = AssetIntegrityError(
            transaction.project_id,
            asset_id,
            "returned metadata does not match staged bytes",
        )
        _abort_quietly(transaction, original_error=integrity_error)
        raise integrity_error
    return actual


def stage_cover_asset(
    transaction: AssetTransaction,
    asset_id: str,
    data: bytes,
    mime_type: str,
) -> AssetMetadata:
    """Validate and stage a standalone JPEG/PNG cover asset.

    Ordinary ``stage_asset`` remains format-agnostic for embedded/page images;
    callers opt into this helper when the asset is selected as a cover.
    """

    _require_asset_transaction(transaction)
    try:
        if type(data) is not bytes:
            raise TypeError("cover asset data must be bytes")
        normalized_mime = _cover_mime_type(mime_type)
        _validate_cover_payload(data, normalized_mime)
    except (TypeError, ValueError) as error:
        metadata_error = InvalidAssetMetadataError(
            transaction.project_id,
            asset_id,
            str(error),
        )
        _abort_quietly(transaction, original_error=metadata_error)
        raise metadata_error from error
    return stage_asset(transaction, asset_id, data, normalized_mime)


def ensure_project_complete(project: ConversionProject) -> None:
    """Require a complete project before committing a snapshot."""

    if not isinstance(project, ConversionProject):
        raise TypeError("project must be a ConversionProject")
    if not project.analysis_complete or project.page_count == 0:
        raise IncompleteProjectError(project.project_id)


def validate_project_asset_closure(
    project: ConversionProject,
    asset_reader: AssetReader,
) -> None:
    """Verify project identity, existence, and stable metadata for every reference."""

    if not isinstance(project, ConversionProject):
        raise TypeError("project must be a ConversionProject")
    _require_asset_reader(asset_reader)
    if asset_reader.project_id != project.project_id:
        raise ProjectIdentityError(project.project_id, asset_reader.project_id)

    expected_mime_types = _expected_image_mime_types(project)
    for asset_id in project.asset_ids:
        try:
            present = asset_reader.exists(asset_id)
        except FileNotFoundError as error:
            raise AssetNotFoundError(project.project_id, asset_id) from error
        except OSError as error:
            raise RepositoryError(
                f"could not check asset {asset_id!r} in project {project.project_id!r}: {error}",
                OperationErrorCode.IO_ERROR,
            ) from error
        if type(present) is not bool:
            raise InvalidAssetMetadataError(
                project.project_id,
                asset_id,
                "exists must return bool",
            )
        if not present:
            raise ProjectAssetClosureError(project.project_id, asset_id)

        try:
            metadata = asset_reader.metadata(asset_id)
        except FileNotFoundError as error:
            raise AssetNotFoundError(project.project_id, asset_id) from error
        except OSError as error:
            raise RepositoryError(
                f"could not read metadata for asset {asset_id!r} in project "
                f"{project.project_id!r}: {error}",
                OperationErrorCode.IO_ERROR,
            ) from error

        if not isinstance(metadata, AssetMetadata):
            raise InvalidAssetMetadataError(
                project.project_id,
                asset_id,
                "metadata must return AssetMetadata",
            )
        if metadata.asset_id != asset_id:
            raise InvalidAssetMetadataError(
                project.project_id,
                asset_id,
                f"metadata identifies {metadata.asset_id!r}",
            )
        expected_mime_type = expected_mime_types.get(asset_id)
        if expected_mime_type is not None and metadata.mime_type != expected_mime_type:
            raise InvalidAssetMetadataError(
                project.project_id,
                asset_id,
                f"MIME type {metadata.mime_type!r} does not match "
                f"the project reference {expected_mime_type!r}",
            )
        if asset_id == project.cover_asset_id:
            if metadata.mime_type not in SUPPORTED_COVER_MIME_TYPES:
                raise InvalidAssetMetadataError(
                    project.project_id,
                    asset_id,
                    "cover assets must use image/jpeg or image/png",
                )
            try:
                cover_data = asset_reader.read(asset_id)
            except FileNotFoundError as error:
                raise AssetNotFoundError(project.project_id, asset_id) from error
            except OSError as error:
                raise RepositoryError(
                    f"could not read cover asset {asset_id!r} in project "
                    f"{project.project_id!r}: {error}",
                    OperationErrorCode.IO_ERROR,
                ) from error
            if type(cover_data) is not bytes:
                raise InvalidAssetMetadataError(
                    project.project_id,
                    asset_id,
                    "read must return bytes",
                )
            if len(cover_data) != metadata.size_bytes or sha256(cover_data).hexdigest() != metadata.sha256:
                raise AssetIntegrityError(
                    project.project_id,
                    asset_id,
                    "cover bytes do not match metadata",
                )
            try:
                _validate_cover_payload(cover_data, metadata.mime_type)
            except ValueError as error:
                raise InvalidAssetMetadataError(
                    project.project_id,
                    asset_id,
                    str(error),
                ) from error


validate_asset_closure = validate_project_asset_closure


def ensure_transaction_project_identity(
    transaction: AssetTransaction,
    project: ConversionProject,
) -> None:
    """Require a transaction and project to have exactly the same project ID."""

    if not isinstance(project, ConversionProject):
        raise TypeError("project must be a ConversionProject")
    _require_asset_transaction(transaction)
    if transaction.project_id != project.project_id:
        raise ProjectIdentityError(project.project_id, transaction.project_id)


def validate_transaction_commit(
    transaction: AssetTransaction,
    project: ConversionProject,
) -> None:
    """Check all commit preconditions before calling an adapter's ``commit``."""

    ensure_project_complete(project)
    ensure_transaction_project_identity(transaction, project)
    _validate_revision_token(transaction.base_revision, "transaction.base_revision")
    validate_project_asset_closure(project, transaction)


def commit_project_snapshot(
    transaction: AssetTransaction,
    project: ConversionProject,
) -> ProjectSnapshot:
    """Commit a complete project after enforcing identity and asset closure.

    Any precondition or commit failure triggers best-effort transaction abort;
    the original failure is preserved so a cleanup problem cannot turn a
    revision conflict or cancellation into a misleading error.
    """

    _require_asset_transaction(transaction)
    try:
        validate_transaction_commit(transaction, project)
        snapshot = transaction.commit(project)
        if not isinstance(snapshot, ProjectSnapshot):
            raise RepositoryError(
                "transaction commit must return ProjectSnapshot",
                OperationErrorCode.IO_ERROR,
            )
        if snapshot.project.project_id != project.project_id:
            raise ProjectIdentityError(project.project_id, snapshot.project.project_id)
        if transaction.base_revision is not None and snapshot.revision <= transaction.base_revision:
            raise RevisionConflictError(
                project.project_id,
                transaction.base_revision,
                snapshot.revision,
            )
        return snapshot
    except BaseException as error:
        _abort_quietly(transaction, original_error=error)
        raise


def save_complete_project(
    repository: ProjectRepository,
    project: ConversionProject,
    *,
    expected_revision: int | None = None,
) -> ProjectSnapshot:
    """Guard a repository ``save`` call so incomplete projects cannot commit."""

    _require_project_repository(repository)
    ensure_project_complete(project)
    _validate_revision_token(expected_revision, "expected_revision")
    snapshot = repository.save(project, expected_revision=expected_revision)
    if not isinstance(snapshot, ProjectSnapshot):
        raise RepositoryError(
            "repository save must return ProjectSnapshot",
            OperationErrorCode.IO_ERROR,
        )
    if snapshot.project.project_id != project.project_id:
        raise ProjectIdentityError(project.project_id, snapshot.project.project_id)
    if expected_revision is not None and snapshot.revision <= expected_revision:
        raise RevisionConflictError(project.project_id, expected_revision, snapshot.revision)
    return snapshot


def save_project_draft(
    repository: ProjectRepository,
    project: ConversionProject,
    *,
    expected_revision: int | None = None,
) -> None:
    """Persist incomplete recovery state without replacing a completed snapshot."""

    _require_project_repository(repository)
    if not isinstance(project, ConversionProject):
        raise TypeError("project must be a ConversionProject")
    if project.analysis_complete:
        raise ValueError("save_project_draft requires an incomplete project")
    _validate_revision_token(expected_revision, "expected_revision")
    repository.save_draft(project, expected_revision=expected_revision)


def ensure_project_exportable(project: ConversionProject) -> None:
    """Raise a coded domain error when source state cannot be exported."""

    if not isinstance(project, ConversionProject):
        raise TypeError("project must be a ConversionProject")
    if not project.analysis_complete or project.page_count == 0:
        raise ProjectNotExportableError(
            "analysis is incomplete or has no analyzed pages; "
            "export requires a committed complete snapshot",
            OperationErrorCode.ANALYSIS_FAILED,
        )
    if project.source_link_status is RelinkOutcome.MISSING:
        raise ProjectNotExportableError(
            "the source PDF is missing; relink it before export",
            OperationErrorCode.SOURCE_MISSING,
        )
    if project.source_link_status is RelinkOutcome.CHANGED_REQUIRES_REANALYSIS:
        raise ProjectNotExportableError(
            "the source PDF changed; reanalysis is required before export",
            OperationErrorCode.SOURCE_CHANGED,
        )
    if project.source_path is None or project.source_fingerprint is None:
        raise ProjectNotExportableError(
            "the exportable project has no current source fingerprint",
            OperationErrorCode.SOURCE_MISSING,
        )
    if project.source_fingerprint.source_path != project.source_path:
        raise ProjectNotExportableError(
            "the source path does not match the analyzed fingerprint",
            OperationErrorCode.SOURCE_CHANGED,
        )


def validate_epub_archive(
    validator: EpubValidator,
    archive_path: str,
    *,
    progress: ProgressReporter | None = None,
    cancellation: CancellationToken | None = None,
) -> tuple[ValidationIssue, ...]:
    """Run the required validator and retain typed findings unchanged."""

    if not isinstance(validator, EpubValidator):
        raise ValidationConfigurationError("an EpubValidator is required for export")
    issues = validator.validate(
        archive_path,
        progress=progress,
        cancellation=cancellation,
    )
    return _normalize_validation_issues(issues)


def require_valid_epub(
    validator: EpubValidator,
    archive_path: str,
    *,
    progress: ProgressReporter | None = None,
    cancellation: CancellationToken | None = None,
) -> None:
    """Run validation and raise a coded error when findings are returned."""

    issues = validate_epub_archive(
        validator,
        archive_path,
        progress=progress,
        cancellation=cancellation,
    )
    if issues:
        raise ValidationFailedError(issues)


def format_validation_issues(issues: Sequence[ValidationIssue]) -> list[str]:
    """Convert coded findings to stable human-readable display strings."""

    return [issue.format() for issue in _normalize_validation_issues(issues)]


def run_analysis(
    analyzer: ProjectAnalyzer,
    source_path: str,
    options: AnalysisOptions,
    *,
    progress: ProgressReporter | None = None,
    cancellation: CancellationToken | None = None,
) -> AnalysisResult:
    """Normalize cooperative cancellation and adapter errors at an app boundary."""

    try:
        _raise_if_cancelled(cancellation)
        result = analyzer.analyze(
            source_path,
            options,
            progress=progress,
            cancellation=cancellation,
        )
        if not isinstance(result, AnalysisResult):
            raise TypeError("analyzer must return AnalysisResult")
        return result
    except CancellationRequested:
        return AnalysisResult(
            status=OperationStatus.CANCELLED,
            error_code=OperationErrorCode.CANCELLED,
        )
    except DomainOperationError as error:
        if error.error_code is OperationErrorCode.CANCELLED:
            return AnalysisResult(
                status=OperationStatus.CANCELLED,
                error_code=OperationErrorCode.CANCELLED,
            )
        return AnalysisResult(
            status=OperationStatus.FAILED,
            error_code=error.error_code,
            error_message=_error_message(error),
        )
    except Exception as error:  # noqa: BLE001 - adapter errors must not cross the UI boundary
        return AnalysisResult(
            status=OperationStatus.FAILED,
            error_code=_error_code_for(
                error,
                OperationErrorCode.ANALYSIS_FAILED,
                file_not_found_code=OperationErrorCode.SOURCE_MISSING,
            ),
            error_message=_error_message(error),
        )


def run_export(
    exporter: EpubExporter,
    project: ConversionProject,
    options: ExportOptions,
    asset_reader: AssetReader,
    validator: EpubValidator,
    *,
    progress: ProgressReporter | None = None,
    cancellation: CancellationToken | None = None,
) -> ExportResult:
    """Validate export dependencies and normalize errors at the app boundary.

    Asset scope and all referenced metadata are checked before the exporter is
    called.  The exporter owns temporary output and atomic replacement; this
    boundary never performs a replacement and only returns a committed output
    for a valid completed result.
    """

    try:
        _raise_if_cancelled(cancellation)
        if not isinstance(project, ConversionProject):
            raise TypeError("project must be a ConversionProject")
        if not isinstance(options, ExportOptions):
            raise TypeError("options must be ExportOptions")
        if not isinstance(exporter, EpubExporter):
            raise InvalidMetadataError("exporter must implement EpubExporter")
        if not isinstance(validator, EpubValidator):
            raise ValidationConfigurationError("an EpubValidator is required for export")
        if not options.validate_epub:
            raise ValidationConfigurationError("EPUB validation is mandatory")

        ensure_project_exportable(project)
        validate_project_asset_closure(project, asset_reader)
        result = exporter.export(
            project,
            options,
            asset_reader,
            validator,
            progress=progress,
            cancellation=cancellation,
        )
        if not isinstance(result, ExportResult):
            raise TypeError("exporter must return ExportResult")
        if result.status is OperationStatus.COMPLETED and result.output_path != options.output_path:
            raise OutputReplacementError(
                "completed export output_path does not match the requested destination"
            )
        return result
    except CancellationRequested:
        return ExportResult(
            status=OperationStatus.CANCELLED,
            error_code=OperationErrorCode.CANCELLED,
        )
    except DomainOperationError as error:
        if error.error_code is OperationErrorCode.CANCELLED:
            return ExportResult(
                status=OperationStatus.CANCELLED,
                error_code=OperationErrorCode.CANCELLED,
            )
        return _failed_export_result(error, OperationErrorCode.EXPORT_FAILED)
    except Exception as error:  # noqa: BLE001 - adapter errors must not cross the UI boundary
        return _failed_export_result(
            error,
            _error_code_for(
                error,
                OperationErrorCode.EXPORT_FAILED,
                file_not_found_code=OperationErrorCode.IO_ERROR,
            ),
        )


execute_analysis = run_analysis
execute_export = run_export


def _require_asset_reader(asset_reader: AssetReader) -> None:
    if not isinstance(asset_reader, AssetReader):
        raise InvalidMetadataError("asset_reader must implement AssetReader")


def _require_asset_transaction(transaction: AssetTransaction) -> None:
    if not isinstance(transaction, AssetTransaction):
        raise RepositoryError(
            "transaction must implement AssetTransaction",
            OperationErrorCode.INVALID_METADATA,
        )


def _require_project_repository(repository: ProjectRepository) -> None:
    if not isinstance(repository, ProjectRepository):
        raise RepositoryError(
            "repository must implement ProjectRepository",
            OperationErrorCode.INVALID_METADATA,
        )


def _expected_image_mime_types(project: ConversionProject) -> dict[str, str]:
    expected: dict[str, str] = {}
    for page in project.page_analyses:
        for block in page.image_blocks:
            if not isinstance(block, ImageBlock):
                continue
            previous = expected.get(block.asset_id)
            if previous is not None and previous != block.mime_type:
                raise InvalidAssetMetadataError(
                    project.project_id,
                    block.asset_id,
                    "project references the same asset with conflicting MIME types",
                )
            expected[block.asset_id] = block.mime_type
    return expected


def _cover_mime_type(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("cover MIME type must be image/jpeg or image/png")
    normalized = value.strip().lower()
    if normalized not in SUPPORTED_COVER_MIME_TYPES:
        raise ValueError("cover MIME type must be image/jpeg or image/png")
    return normalized


def _validate_cover_payload(data: object, mime_type: str) -> None:
    """Validate cheap JPEG/PNG structure and dimensions without decoding pixels."""

    if type(data) is not bytes or not data:
        raise ValueError("cover asset data must be non-empty bytes")
    normalized_mime = _cover_mime_type(mime_type)
    if normalized_mime == "image/png":
        _validate_png_header(data)
    else:
        _validate_jpeg_header(data)


def _validate_png_header(data: bytes) -> None:
    signature = b"\x89PNG\r\n\x1a\n"
    if len(data) < 33 or not data.startswith(signature):
        raise ValueError("cover asset is not a valid PNG")
    offset = len(signature)
    saw_ihdr = False
    saw_idat = False
    saw_iend = False
    while offset < len(data):
        if offset + 12 > len(data):
            raise ValueError("cover asset is a truncated PNG")
        chunk_length = struct.unpack(">I", data[offset : offset + 4])[0]
        chunk_end = offset + 12 + chunk_length
        if chunk_end > len(data):
            raise ValueError("cover asset is a truncated PNG")
        chunk_type = data[offset + 4 : offset + 8]
        chunk_data = data[offset + 8 : offset + 8 + chunk_length]
        expected_crc = struct.unpack(">I", data[offset + 8 + chunk_length : chunk_end])[0]
        if zlib.crc32(chunk_type + chunk_data) & 0xFFFFFFFF != expected_crc:
            raise ValueError("cover asset has an invalid PNG checksum")
        if not saw_ihdr:
            if chunk_type != b"IHDR" or chunk_length != 13:
                raise ValueError("cover asset has an invalid PNG header")
            width, height = struct.unpack(">II", chunk_data[:8])
            _validate_cover_dimensions(width, height)
            saw_ihdr = True
        elif chunk_type == b"IHDR":
            raise ValueError("cover asset has more than one PNG header")

        if chunk_type == b"IDAT":
            saw_idat = True
        elif chunk_type == b"IEND":
            if chunk_length != 0:
                raise ValueError("cover asset has an invalid PNG end marker")
            saw_iend = True
            if chunk_end != len(data):
                raise ValueError("cover asset has data after the PNG end marker")
            break
        offset = chunk_end

    if not saw_ihdr or not saw_idat or not saw_iend:
        raise ValueError("cover asset is not a complete PNG")


def _validate_jpeg_header(data: bytes) -> None:
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        raise ValueError("cover asset is not a valid JPEG")

    # JPEG dimensions live in a Start Of Frame segment.  Walking marker
    # lengths avoids decoding attacker-controlled pixel buffers at this
    # domain boundary while still rejecting truncated or unbounded headers.
    offset = 2
    sof_markers = frozenset(
        (
            0xC0,
            0xC1,
            0xC2,
            0xC3,
            0xC5,
            0xC6,
            0xC7,
            0xC9,
            0xCA,
            0xCB,
            0xCD,
            0xCE,
            0xCF,
        )
    )
    saw_dimensions = False
    saw_scan = False
    while offset < len(data):
        if data[offset] != 0xFF:
            raise ValueError("cover asset is not a valid JPEG")
        while offset < len(data) and data[offset] == 0xFF:
            offset += 1
        if offset >= len(data):
            break
        marker = data[offset]
        offset += 1
        if marker == 0x00:
            raise ValueError("cover asset is not a valid JPEG")
        if marker == 0xD9:
            if saw_dimensions and saw_scan:
                return
            raise ValueError("cover JPEG has no complete image scan")
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:
            continue
        if offset + 2 > len(data):
            raise ValueError("cover asset is a truncated JPEG")
        segment_length = struct.unpack(">H", data[offset : offset + 2])[0]
        if segment_length < 2 or offset + segment_length > len(data):
            raise ValueError("cover asset is a truncated JPEG")
        if marker in sof_markers:
            if segment_length < 7:
                raise ValueError("cover JPEG has invalid image dimensions")
            height, width = struct.unpack(">HH", data[offset + 3 : offset + 7])
            _validate_cover_dimensions(width, height)
            saw_dimensions = True
            offset += segment_length
            continue
        if marker == 0xDA:
            if not saw_dimensions:
                raise ValueError("cover JPEG has no image dimensions")
            saw_scan = True
            offset += segment_length
            while offset < len(data):
                if data[offset] != 0xFF:
                    offset += 1
                    continue
                marker_start = offset
                offset += 1
                while offset < len(data) and data[offset] == 0xFF:
                    offset += 1
                if offset >= len(data):
                    raise ValueError("cover asset is a truncated JPEG")
                scan_marker = data[offset]
                offset += 1
                if scan_marker == 0x00 or 0xD0 <= scan_marker <= 0xD7:
                    continue
                if scan_marker == 0xD9:
                    return
                offset = marker_start
                break
            continue
        offset += segment_length
    raise ValueError("cover JPEG has no image dimensions")


def _validate_cover_dimensions(width: int, height: int) -> None:
    if (
        width <= 0
        or height <= 0
        or width > MAX_IMAGE_WIDTH
        or height > MAX_IMAGE_HEIGHT
        or width * height > MAX_IMAGE_PIXELS
    ):
        raise ValueError(
            "cover image dimensions exceed the configured image limits "
            f"({MAX_IMAGE_WIDTH}x{MAX_IMAGE_HEIGHT}, {MAX_IMAGE_PIXELS} pixels)"
        )


def _same_asset_metadata(left: AssetMetadata, right: AssetMetadata) -> bool:
    return (
        left.asset_id == right.asset_id
        and left.mime_type == right.mime_type
        and left.sha256.lower() == right.sha256.lower()
        and left.size_bytes == right.size_bytes
    )


def _validate_revision_token(value: int | None, field_name: str) -> None:
    if value is not None and (type(value) is not int or value < 0):
        raise RepositoryError(
            f"{field_name} must be None or a non-negative integer",
            OperationErrorCode.INVALID_METADATA,
        )


def _abort_quietly(
    transaction: AssetTransaction,
    *,
    original_error: BaseException,
) -> None:
    """Best-effort rollback that always preserves an active primary failure."""

    try:
        transaction.abort()
    except BaseException as cleanup_error:  # noqa: BLE001 - rollback cannot mask primary failure
        BaseException.add_note(
            original_error,
            f"transaction abort failed with {type(cleanup_error).__name__}",
        )


def _raise_if_cancelled(cancellation: CancellationToken | None) -> None:
    if cancellation is None:
        return
    if cancellation.is_cancelled:
        raise CancellationRequested()
    cancellation.raise_if_cancelled()


def _normalize_validation_issues(
    issues: Sequence[ValidationIssue],
) -> tuple[ValidationIssue, ...]:
    if isinstance(issues, (str, bytes)):
        raise TypeError("validator must return a sequence of ValidationIssue values")
    normalized = tuple(issues)
    if not all(isinstance(issue, ValidationIssue) for issue in normalized):
        raise TypeError("validator must return only ValidationIssue values")
    return normalized


def _failed_export_result(error: Exception, fallback: OperationErrorCode) -> ExportResult:
    error_code = _error_code_for(error, fallback)
    validation_errors: tuple[ValidationIssue, ...] = ()
    if isinstance(error, ValidationFailedError):
        validation_errors = error.issues
    elif error_code is OperationErrorCode.VALIDATION_FAILED:
        validation_errors = (ValidationIssue("validation_required", _error_message(error)),)
    return ExportResult(
        status=OperationStatus.FAILED,
        validation_errors=validation_errors,
        error_code=error_code,
        error_message=_error_message(error),
    )


def _error_message(error: Exception) -> str:
    message = str(error).strip()
    return message or error.__class__.__name__


def _error_code_for(
    error: Exception,
    fallback: OperationErrorCode,
    *,
    file_not_found_code: OperationErrorCode | None = None,
) -> OperationErrorCode:
    """Map errors with operation context; never infer source from every ENOENT."""

    if isinstance(error, DomainOperationError):
        return error.error_code
    if isinstance(error, FileNotFoundError):
        return file_not_found_code or fallback
    if isinstance(error, OSError):
        return OperationErrorCode.IO_ERROR
    return fallback
