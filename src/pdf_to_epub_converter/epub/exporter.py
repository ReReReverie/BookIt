"""Cancellation-safe EPUB 3 export transaction."""

from __future__ import annotations

import os
import shutil
import zipfile
from pathlib import Path
from tempfile import mkdtemp

from pdf_to_epub_converter.domain.contracts import (
    AssetReader,
    CancellationRequested,
    CancellationToken,
    DomainOperationError,
    EpubValidator,
    InvalidMetadataError,
    OutputReplacementError,
    OutputWriteError,
    ProgressReporter,
    ValidationConfigurationError,
    ValidationFailedError,
    ensure_project_exportable,
    validate_project_asset_closure,
)
from pdf_to_epub_converter.domain.models import (
    ConversionProject,
    ExportOptions,
    ExportResult,
    OperationErrorCode,
    OperationStatus,
    ProgressStage,
    ProgressUpdate,
    ValidationIssue,
)

from .generator import EpubPackage, build_epub_package
from .support import (
    check_cancellation,
    normalize_language_tag,
    normalize_publication_date,
    report_progress,
)


class EpubExporter:
    """Generate, validate, and atomically publish one EPUB archive.

    The destination is never opened for writing.  A unique temporary archive
    is built beside it, validated through the injected validator, and then
    replaced with :func:`os.replace` only after the final cancellation check.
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
        """Return a strict domain result for the complete export transaction."""

        temporary_directory: Path | None = None
        try:
            self._validate_inputs(project, options, asset_reader, validator)
            check_cancellation(cancellation)
            ensure_project_exportable(project)
            validate_project_asset_closure(project, asset_reader)
            _validate_project_for_epub(project)

            destination = Path(options.output_path)
            if destination.exists() and destination.is_dir():
                raise OutputReplacementError(f"output destination is a directory: {destination}")
            destination.parent.mkdir(parents=True, exist_ok=True)
            temporary_directory = Path(mkdtemp(prefix=".pdf-to-epub-", dir=str(destination.parent)))
            temporary_archive = temporary_directory / "book.epub"

            package = build_epub_package(
                project,
                asset_reader,
                cancellation=cancellation,
                progress=progress,
            )
            _write_archive(package, temporary_archive, cancellation=cancellation)
            check_cancellation(cancellation)

            issues = _validate_temporary_archive(
                validator,
                temporary_archive,
                progress=progress,
                cancellation=cancellation,
            )
            if issues:
                raise ValidationFailedError(issues)

            check_cancellation(cancellation)
            try:
                os.replace(temporary_archive, destination)
            except OSError as error:
                raise OutputReplacementError(
                    f"could not replace output destination {destination}: {error}"
                ) from error
            return ExportResult(
                status=OperationStatus.COMPLETED,
                output_path=options.output_path,
                output_committed=True,
            )
        except CancellationRequested:
            return ExportResult(
                status=OperationStatus.CANCELLED,
                error_code=OperationErrorCode.CANCELLED,
            )
        except ValidationFailedError as error:
            return ExportResult(
                status=OperationStatus.FAILED,
                error_code=OperationErrorCode.VALIDATION_FAILED,
                error_message=str(error),
                validation_errors=error.issues,
            )
        except DomainOperationError as error:
            return _failed_result(error)
        except (TypeError, ValueError) as error:
            return _failed_result(InvalidMetadataError(str(error)))
        except OSError as error:
            return _failed_result(OutputWriteError(str(error)))
        except Exception as error:  # noqa: BLE001 - adapter boundary normalizes unexpected failures
            return _failed_result(
                DomainOperationError(str(error), OperationErrorCode.EXPORT_FAILED)
            )
        finally:
            if temporary_directory is not None:
                shutil.rmtree(temporary_directory, ignore_errors=True)

    @staticmethod
    def _validate_inputs(
        project: ConversionProject,
        options: ExportOptions,
        asset_reader: AssetReader,
        validator: EpubValidator,
    ) -> None:
        if not isinstance(project, ConversionProject):
            raise InvalidMetadataError("project must be a ConversionProject")
        if not isinstance(options, ExportOptions):
            raise InvalidMetadataError("options must be ExportOptions")
        if not isinstance(asset_reader, AssetReader):
            raise InvalidMetadataError("asset_reader must implement AssetReader")
        if not isinstance(validator, EpubValidator):
            raise ValidationConfigurationError("an EpubValidator is required for export")
        if not options.validate_epub:
            raise ValidationConfigurationError("EPUB validation is mandatory")


def _validate_project_for_epub(project: ConversionProject) -> None:
    if project.page_count == 0:
        raise InvalidMetadataError("EPUB export requires at least one analyzed page")

    metadata = project.metadata
    if not metadata.title.strip():
        raise InvalidMetadataError("EPUB title must be a non-empty string")
    if not metadata.authors:
        raise InvalidMetadataError("EPUB metadata requires at least one author")
    try:
        normalize_language_tag(metadata.language)
    except (TypeError, ValueError) as error:
        raise InvalidMetadataError(f"EPUB language is invalid: {metadata.language!r}") from error
    if metadata.published_date is not None:
        try:
            normalize_publication_date(metadata.published_date)
        except (TypeError, ValueError) as error:
            raise InvalidMetadataError(
                f"EPUB publication date is invalid: {metadata.published_date!r}"
            ) from error
    if project.source_path is None or not project.source_path.strip():
        raise InvalidMetadataError("EPUB source metadata requires a source path")


def _write_archive(
    package: EpubPackage,
    archive_path: Path,
    *,
    cancellation: CancellationToken | None = None,
) -> None:
    """Write package members with an uncompressed first mimetype entry."""

    seen_paths: set[str] = set()
    try:
        with zipfile.ZipFile(
            archive_path,
            mode="w",
            compression=zipfile.ZIP_DEFLATED,
            compresslevel=9,
            strict_timestamps=False,
        ) as archive:
            for member_index, generated_file in enumerate(package.files, start=1):
                # The generator checks between assets/documents and the outer
                # transaction checks before replacement.  A coarse archive
                # cadence also keeps a large ZIP write interruptible without
                # changing the established cancellation call pattern for
                # small packages.
                if member_index % 32 == 0:
                    check_cancellation(cancellation)
                if generated_file.path in seen_paths:
                    raise OutputWriteError(
                        f"generated EPUB member path is duplicated: {generated_file.path}"
                    )
                seen_paths.add(generated_file.path)
                info = zipfile.ZipInfo(generated_file.path)
                info.date_time = (1980, 1, 1, 0, 0, 0)
                info.create_system = 0
                info.external_attr = 0o600 << 16
                info.compress_type = (
                    zipfile.ZIP_STORED if generated_file.stored else zipfile.ZIP_DEFLATED
                )
                archive.writestr(info, generated_file.data)
    except OutputWriteError:
        raise
    except (OSError, zipfile.BadZipFile) as error:
        raise OutputWriteError(f"could not write temporary EPUB archive: {error}") from error


def _validate_temporary_archive(
    validator: EpubValidator,
    archive_path: Path,
    *,
    progress: ProgressReporter | None,
    cancellation: CancellationToken | None,
) -> tuple[ValidationIssue, ...]:
    check_cancellation(cancellation)
    try:
        raw_issues = validator.validate(
            str(archive_path),
            progress=progress,
            cancellation=cancellation,
        )
    except CancellationRequested:
        raise
    except DomainOperationError:
        raise
    except OSError as error:
        raise OutputWriteError(
            f"EPUB validator could not read the temporary archive: {error}"
        ) from error

    if isinstance(raw_issues, (str, bytes)):
        raise ValidationConfigurationError("EPUB validator must return ValidationIssue values")
    try:
        issues = tuple(raw_issues)
    except TypeError as error:
        raise ValidationConfigurationError("EPUB validator must return a sequence") from error
    if not all(isinstance(issue, ValidationIssue) for issue in issues):
        raise ValidationConfigurationError("EPUB validator must return only ValidationIssue values")
    report_progress(
        progress,
        ProgressUpdate(
            stage=ProgressStage.VALIDATION,
            completed=1,
            total=1,
            message="EPUB structure validated",
        ),
    )
    return issues


def _failed_result(error: DomainOperationError) -> ExportResult:
    error_code = error.error_code
    if error_code is OperationErrorCode.CANCELLED:
        return ExportResult(
            status=OperationStatus.CANCELLED,
            error_code=OperationErrorCode.CANCELLED,
        )
    if isinstance(error, ValidationConfigurationError):
        issue = ValidationIssue("validation_required", str(error))
        return ExportResult(
            status=OperationStatus.FAILED,
            error_code=OperationErrorCode.VALIDATION_FAILED,
            error_message=str(error),
            validation_errors=(issue,),
        )
    return ExportResult(
        status=OperationStatus.FAILED,
        error_code=error_code,
        error_message=str(error) or error.__class__.__name__,
    )


# Descriptive aliases keep integration code independent from the concrete
# adapter class name while preserving one implementation.
EpubExporterAdapter = EpubExporter
EPUBExporter = EpubExporter
