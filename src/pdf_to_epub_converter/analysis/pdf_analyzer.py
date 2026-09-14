"""Synchronous PDF analysis adapter for the PDF-to-EPUB domain."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date
from hashlib import sha256
from itertools import pairwise
from pathlib import Path
from typing import Any, Never

from PIL import Image

from ..domain.contracts import (
    CancellationRequested,
    CancellationToken,
    DomainOperationError,
    ProgressReporter,
    ProjectAnalyzer,
    SourceMissingError,
)
from ..domain.models import (
    AnalysisOptions,
    AnalysisResult,
    BookMetadata,
    BoundingBox,
    ChapterDefinition,
    ConversionProject,
    HeadingBlock,
    ImageBlock,
    OperationErrorCode,
    OperationStatus,
    PageAnalysis,
    PageBreakBlock,
    PageClassification,
    ParagraphBlock,
    ProgressStage,
    ProgressUpdate,
    ProjectWarning,
    SourceFingerprint,
    TextBlockKind,
    WarningSeverity,
)
from .artifact import AnalysisAsset, PdfAnalysisArtifact, PdfPageArtifact
from .rendering import (
    crop_page_image,
    encode_png,
    render_bounded_page,
)
from .text import (
    AMBIGUOUS_TEXT_IMAGE_OVERLAP_RATIO,
    FULL_PAGE_IMAGE_COVERAGE_RATIO,
    MIN_IMAGE_COVERAGE_RATIO,
    MIN_TEXT_VOLUME_RATIO,
    TextDraft,
    TextLine,
    build_text_drafts,
    extract_image_regions,
    extract_positioned_lines,
    identify_margin_lines,
    mark_cross_page_continuation,
    normalize_text,
)

try:
    import pdfplumber
except ImportError as error:  # pragma: no cover - exercised only in broken installs
    pdfplumber = None  # type: ignore[assignment]
    _PDFPLUMBER_IMPORT_ERROR: ImportError | None = error
else:
    _PDFPLUMBER_IMPORT_ERROR = None

try:
    import pypdfium2  # type: ignore[import-untyped]
except ImportError as error:  # pragma: no cover - exercised only in broken installs
    pypdfium2 = None
    _PDFIUM_IMPORT_ERROR: ImportError | None = error
else:
    _PDFIUM_IMPORT_ERROR = None

from pypdf import PdfReader


class PdfAnalysisError(DomainOperationError):
    """Base coded error raised by the PDF analysis adapter."""

    def __init__(self, message: str) -> None:
        super().__init__(message, OperationErrorCode.ANALYSIS_FAILED)


class EncryptedPdfError(PdfAnalysisError):
    """Raised when the source PDF is encrypted and no password contract exists."""


class CorruptPdfError(PdfAnalysisError):
    """Raised when the source cannot be parsed or rendered reliably."""


class PdfDependencyError(PdfAnalysisError):
    """Raised when a declared PDF runtime dependency is unavailable."""


class _ProgressCallbackFailure(BaseException):
    """Carry a callback exception through PDF-library exception boundaries."""

    def __init__(self, error: Exception) -> None:
        super().__init__(str(error))
        self.error = error

    def reraise_original(self) -> Never:
        raise self.error.with_traceback(self.error.__traceback__) from None


# Friendly aliases keep adapter-specific naming unsurprising for callers.
PdfEncryptedError = EncryptedPdfError
PdfCorruptError = CorruptPdfError


@dataclass(frozen=True, slots=True)
class _PageExtraction:
    page_index: int
    width: float
    height: float
    lines: tuple[TextLine, ...]
    image_regions: tuple[BoundingBox, ...]


@dataclass(frozen=True, slots=True)
class _PagePlan:
    page_index: int
    width: float
    height: float
    classification: PageClassification
    has_text_layer: bool
    text_character_count: int
    text_drafts: tuple[TextDraft, ...]
    image_regions: tuple[BoundingBox, ...]
    warnings: tuple[ProjectWarning, ...]
    needs_full_page_render: bool


@dataclass(frozen=True, slots=True)
class _RenderOutput:
    pages: tuple[PageAnalysis, ...]
    assets: tuple[AnalysisAsset, ...]
    page_artifacts: tuple[PdfPageArtifact, ...]
    cover_asset_id: str | None


@dataclass(frozen=True, slots=True)
class _AnalysisOutput:
    project: ConversionProject
    assets: tuple[AnalysisAsset, ...]
    page_artifacts: tuple[PdfPageArtifact, ...]


class PdfProjectAnalyzer(ProjectAnalyzer):
    """Analyze a local PDF synchronously in the caller-owned worker thread.

    ``analyze`` returns the domain result required by :class:`ProjectAnalyzer`.
    Call ``analyze_artifact`` when the composition root also needs the
    in-memory image payloads for explicit transaction staging.  Cover previews
    are generated later, on demand, from the selected cover asset.
    """

    def analyze(
        self,
        source_path: str,
        options: AnalysisOptions,
        *,
        progress: ProgressReporter | None = None,
        cancellation: CancellationToken | None = None,
    ) -> AnalysisResult:
        """Return a completed result or raise a cooperative cancellation error."""

        output = self._analyze(
            source_path,
            options,
            progress=progress,
            cancellation=cancellation,
            collect_assets=False,
        )
        return AnalysisResult(
            status=OperationStatus.COMPLETED,
            project=output.project,
            warnings=output.project.warnings,
        )

    def analyze_artifact(
        self,
        source_path: str,
        options: AnalysisOptions,
        *,
        progress: ProgressReporter | None = None,
        cancellation: CancellationToken | None = None,
    ) -> PdfAnalysisArtifact:
        """Analyze a PDF and retain bounded image bytes without persisting them."""

        output = self._analyze(
            source_path,
            options,
            progress=progress,
            cancellation=cancellation,
            collect_assets=True,
        )
        return PdfAnalysisArtifact(
            project=output.project,
            assets=output.assets,
            page_artifacts=output.page_artifacts,
        )

    def _analyze(
        self,
        source_path: str,
        options: AnalysisOptions,
        *,
        progress: ProgressReporter | None,
        cancellation: CancellationToken | None,
        collect_assets: bool,
    ) -> _AnalysisOutput:
        if not isinstance(options, AnalysisOptions):
            raise TypeError("options must be an AnalysisOptions")
        self._require_dependencies()
        path = _validate_source_path(source_path)
        _check_cancelled(cancellation)

        fingerprint = _fingerprint_source(path, cancellation)
        metadata, declared_page_count = _read_pdf_summary(path, fingerprint)
        _check_cancelled(cancellation)

        extracted_pages = self._extract_pages(
            path,
            declared_page_count,
            options,
            progress=progress,
            cancellation=cancellation,
        )
        page_plans = _make_page_plans(extracted_pages, options)
        page_plans = _mark_document_continuations(page_plans)

        rendered = self._render_pages(
            path,
            page_plans,
            options,
            progress=progress,
            cancellation=cancellation,
            collect_assets=collect_assets,
        )

        chapters = _detect_chapters(page_plans, len(page_plans))
        warnings = tuple(warning for page in rendered.pages for warning in page.warnings)
        project_id = f"pdf-{fingerprint.sha256[:32]}"
        project = ConversionProject(
            project_id=project_id,
            source_path=str(path),
            source_fingerprint=fingerprint,
            metadata=(
                metadata
                if rendered.cover_asset_id is None
                else replace(metadata, cover_asset_id=rendered.cover_asset_id)
            ),
            page_analyses=rendered.pages,
            chapters=chapters,
            warnings=warnings,
            analysis_complete=True,
        )
        return _AnalysisOutput(
            project=project,
            assets=rendered.assets,
            page_artifacts=rendered.page_artifacts,
        )

    def _extract_pages(
        self,
        path: Path,
        declared_page_count: int,
        options: AnalysisOptions,
        *,
        progress: ProgressReporter | None,
        cancellation: CancellationToken | None,
    ) -> tuple[_PageExtraction, ...]:
        if pdfplumber is None:
            raise PdfDependencyError("pdfplumber is required for positioned PDF text extraction")
        try:
            with pdfplumber.open(str(path), unicode_norm="NFC") as pdf:
                pages = pdf.pages
                page_count = len(pages)
                if page_count != declared_page_count:
                    raise CorruptPdfError("PDF page count differs between pypdf and pdfplumber")
                _report(progress, 0, page_count * 2, "Reading PDF page geometry")
                extracted: list[_PageExtraction] = []
                for page_index, page in enumerate(pages):
                    _check_cancelled(cancellation)
                    try:
                        width = _positive_dimension(getattr(page, "width", 0.0), "page width")
                        height = _positive_dimension(getattr(page, "height", 0.0), "page height")
                        lines = extract_positioned_lines(page)
                        image_regions = extract_image_regions(page, width, height)
                        extracted.append(
                            _PageExtraction(page_index, width, height, lines, image_regions)
                        )
                    except (CancellationRequested, DomainOperationError):
                        raise
                    except Exception as error:
                        raise CorruptPdfError(
                            f"could not extract page {page_index + 1}: {error}"
                        ) from error
                    finally:
                        page.close()
                    _report(
                        progress,
                        page_index + 1,
                        page_count * 2,
                        f"Read page {page_index + 1} of {page_count}",
                        current_page_index=page_index,
                    )
                return tuple(extracted)
        except _ProgressCallbackFailure as failure:
            failure.reraise_original()
        except (CancellationRequested, DomainOperationError):
            raise
        except FileNotFoundError as error:
            raise SourceMissingError(str(path)) from error
        except Exception as error:
            raise CorruptPdfError(f"could not read PDF pages: {error}") from error

    def _render_pages(
        self,
        path: Path,
        page_plans: Sequence[_PagePlan],
        options: AnalysisOptions,
        *,
        progress: ProgressReporter | None,
        cancellation: CancellationToken | None,
        collect_assets: bool,
    ) -> _RenderOutput:
        if pypdfium2 is None:
            raise PdfDependencyError("pypdfium2 is required for bounded PDF rendering")
        try:
            with pypdfium2.PdfDocument(str(path)) as document:
                if len(document) != len(page_plans):
                    raise CorruptPdfError(
                        "PDF page count differs between pypdfium2 and extracted page data"
                    )
                pages: list[PageAnalysis] = []
                assets: list[AnalysisAsset] = []
                page_artifacts: list[PdfPageArtifact] = []
                cover_asset_id: str | None = None
                for plan in page_plans:
                    _check_cancelled(cancellation)
                    pdfium_page = document.get_page(plan.page_index)
                    try:
                        page_analysis, page_assets, page_cover_asset_id = _render_page_plan(
                            pdfium_page,
                            plan,
                            options,
                            is_cover_page=collect_assets and plan.page_index == 0,
                            cancellation=cancellation,
                        )
                    except (CancellationRequested, DomainOperationError):
                        raise
                    except Exception as error:
                        raise CorruptPdfError(
                            f"could not render page {plan.page_index + 1}: {error}"
                        ) from error
                    finally:
                        pdfium_page.close()
                    pages.append(page_analysis)
                    if page_cover_asset_id is not None:
                        cover_asset_id = page_cover_asset_id
                    if collect_assets:
                        assets.extend(page_assets)
                        page_artifacts.append(
                            PdfPageArtifact(plan.page_index, page_analysis)
                        )
                    _report(
                        progress,
                        len(page_plans) + plan.page_index + 1,
                        len(page_plans) * 2,
                        f"Rendered page {plan.page_index + 1} of {len(page_plans)}",
                        current_page_index=plan.page_index,
                    )
                return _RenderOutput(
                    tuple(pages),
                    tuple(assets),
                    tuple(page_artifacts),
                    cover_asset_id,
                )
        except _ProgressCallbackFailure as failure:
            failure.reraise_original()
        except (CancellationRequested, DomainOperationError):
            raise
        except FileNotFoundError as error:
            raise SourceMissingError(str(path)) from error
        except Exception as error:
            raise CorruptPdfError(f"could not render PDF pages: {error}") from error

    @staticmethod
    def _require_dependencies() -> None:
        if _PDFPLUMBER_IMPORT_ERROR is not None:
            raise PdfDependencyError(f"pdfplumber is unavailable: {_PDFPLUMBER_IMPORT_ERROR}")
        if _PDFIUM_IMPORT_ERROR is not None:
            raise PdfDependencyError(f"pypdfium2 is unavailable: {_PDFIUM_IMPORT_ERROR}")


def _render_page_plan(
    pdfium_page: Any,
    plan: _PagePlan,
    options: AnalysisOptions,
    *,
    is_cover_page: bool,
    cancellation: CancellationToken | None,
) -> tuple[PageAnalysis, tuple[AnalysisAsset, ...], str | None]:
    needs_full_render = (
        is_cover_page
        or plan.needs_full_page_render
        or plan.classification is PageClassification.MIXED
    )
    if not needs_full_render:
        return _assemble_rendered_page(
            pdfium_page,
            plan,
            options,
            full_render=None,
            is_cover_page=False,
            cancellation=cancellation,
        )

    full_render = render_bounded_page(
        pdfium_page,
        plan.width,
        plan.height,
        dpi=options.render_dpi,
        max_width=options.max_image_width,
        max_height=options.max_image_height,
        max_pixels=options.max_image_pixels,
    )
    with _owned_image(full_render):
        return _assemble_rendered_page(
            pdfium_page,
            plan,
            options,
            full_render=full_render,
            is_cover_page=is_cover_page,
            cancellation=cancellation,
        )


def _assemble_rendered_page(
    pdfium_page: Any,
    plan: _PagePlan,
    options: AnalysisOptions,
    *,
    full_render: Image.Image | None,
    is_cover_page: bool,
    cancellation: CancellationToken | None,
) -> tuple[PageAnalysis, tuple[AnalysisAsset, ...], str | None]:
    warnings = list(plan.warnings)
    assets: list[AnalysisAsset] = []
    cover_asset_id: str | None = None
    content_candidates: list[tuple[float, float, int, Any]] = []
    final_classification = plan.classification
    final_has_text_layer = plan.has_text_layer
    text_character_count = plan.text_character_count

    if plan.classification is PageClassification.IMAGE:
        assert full_render is not None
        full_page_data = encode_png(full_render)
        full_asset = AnalysisAsset(
            asset_id=f"page-{plan.page_index}-full-page",
            mime_type="image/png",
            data=full_page_data,
        )
        assets.append(full_asset)
        if is_cover_page:
            cover_asset = AnalysisAsset(
                asset_id="cover-page-0",
                mime_type="image/png",
                data=full_page_data,
            )
            assets.append(cover_asset)
            cover_asset_id = cover_asset.asset_id
        content_candidates.append(
            (
                0.0,
                0.0,
                0,
                ImageBlock(
                    asset_id=full_asset.asset_id,
                    bounds=BoundingBox(0.0, 0.0, plan.width, plan.height),
                    is_full_page=True,
                    mime_type=full_asset.mime_type,
                    alt_text=f"Full page {plan.page_index + 1}",
                    reading_order=0,
                    block_id=f"page-{plan.page_index}-full-page",
                ),
            )
        )
        blocks = [candidate[3] for candidate in content_candidates]
        blocks.append(
            PageBreakBlock(
                reading_order=1,
                block_id=f"page-{plan.page_index}-pagebreak",
            )
        )
    else:
        if is_cover_page:
            assert full_render is not None
            cover_asset = AnalysisAsset(
                asset_id="cover-page-0",
                mime_type="image/png",
                data=encode_png(full_render),
            )
            assets.append(cover_asset)
            cover_asset_id = cover_asset.asset_id

        for draft_index, draft in enumerate(plan.text_drafts):
            content_candidates.append((draft.top, draft.left, 0, (draft_index, draft)))

        if plan.classification is PageClassification.MIXED:
            assert full_render is not None
            for image_index, region in enumerate(plan.image_regions):
                _check_cancelled(cancellation)
                crop = crop_page_image(full_render, region, plan.width, plan.height)
                if crop is None:
                    warnings.append(
                        ProjectWarning(
                            code="image_crop_failed",
                            message="An illustration could not be cropped from the rendered page.",
                            page_index=plan.page_index,
                            severity=WarningSeverity.WARNING,
                        )
                    )
                    continue
                with _owned_image(crop):
                    asset = AnalysisAsset(
                        asset_id=f"page-{plan.page_index}-image-{image_index}",
                        mime_type="image/png",
                        data=encode_png(crop),
                    )
                assets.append(asset)
                content_candidates.append(
                    (
                        region.top,
                        region.left,
                        1,
                        ImageBlock(
                            asset_id=asset.asset_id,
                            bounds=region,
                            is_full_page=False,
                            mime_type=asset.mime_type,
                            alt_text=f"Illustration on page {plan.page_index + 1}",
                            reading_order=0,
                            block_id=f"page-{plan.page_index}-image-{image_index}",
                        ),
                    )
                )

            if not any(isinstance(candidate[3], ImageBlock) for candidate in content_candidates):
                final_classification = PageClassification.TEXT
                warnings.append(
                    ProjectWarning(
                        code="image_crop_failed",
                        message="Illustrations were detected but no crop asset was produced.",
                        page_index=plan.page_index,
                        severity=WarningSeverity.WARNING,
                    )
                )

        ordered = sorted(content_candidates, key=lambda item: (item[0], item[1], item[2]))
        blocks = []
        for reading_order, (_, _, _, candidate) in enumerate(ordered):
            if isinstance(candidate, tuple):
                draft_index, draft = candidate
                block_id = f"page-{plan.page_index}-{'heading' if draft.kind is TextBlockKind.HEADING else 'paragraph'}-{draft_index}"
                if draft.kind is TextBlockKind.HEADING:
                    resolved_block: Any = HeadingBlock(
                        text=draft.text,
                        bounds=draft.bounds,
                        reading_order=reading_order,
                        block_id=block_id,
                    )
                else:
                    resolved_block = ParagraphBlock(
                        text=draft.text,
                        bounds=draft.bounds,
                        reading_order=reading_order,
                        block_id=block_id,
                    )
            else:
                resolved_block = _with_reading_order(candidate, reading_order)
            blocks.append(resolved_block)
        blocks.append(
            PageBreakBlock(
                reading_order=len(blocks),
                block_id=f"page-{plan.page_index}-pagebreak",
            )
        )

    page = PageAnalysis(
        page_index=plan.page_index,
        classification=final_classification,
        content_blocks=tuple(blocks),
        warnings=tuple(warnings),
        page_width=plan.width,
        page_height=plan.height,
        has_text_layer=final_has_text_layer,
        text_character_count=text_character_count,
    )
    return page, tuple(assets), cover_asset_id


@contextmanager
def _owned_image(image: Image.Image) -> Iterator[Image.Image]:
    """Close an image on every exit without replacing an active exception."""

    active_error: BaseException | None = None
    try:
        yield image
    except BaseException as error:
        active_error = error
        raise
    finally:
        try:
            image.close()
        except Exception:
            if active_error is None:
                raise


def _make_page_plans(
    pages: Sequence[_PageExtraction],
    options: AnalysisOptions,
) -> tuple[_PagePlan, ...]:
    margin_removals = identify_margin_lines(
        tuple((page.width, page.height, page.lines) for page in pages)
    )
    plans: list[_PagePlan] = []
    for page in pages:
        page_warnings = [
            ProjectWarning(
                code=code,
                message=_warning_message(code),
                page_index=page.page_index,
                severity=WarningSeverity.INFO,
            )
            for (page_index, _), code in margin_removals.items()
            if page_index == page.page_index
        ]
        retained_lines = tuple(
            line
            for line_index, line in enumerate(page.lines)
            if (page.page_index, line_index) not in margin_removals
        )
        text_character_count = sum(line.character_count for line in retained_lines)
        text_area = _rectangle_union_area(tuple(line.bounds for line in retained_lines))
        page_area = page.width * page.height
        text_volume_ratio = text_area / page_area if page_area else 0.0
        usable_text = text_character_count >= options.minimum_text_characters and bool(
            retained_lines
        )
        text_drafts = build_text_drafts(retained_lines, page.height) if usable_text else ()
        if not text_drafts:
            usable_text = False

        image_regions = tuple(
            region
            for region in page.image_regions
            if region.area / page_area >= options.minimum_image_area_ratio
        )
        image_area = _rectangle_union_area(image_regions)
        image_coverage_ratio = image_area / page_area if page_area else 0.0
        image_signal = image_coverage_ratio >= max(
            MIN_IMAGE_COVERAGE_RATIO,
            options.minimum_image_area_ratio,
        )
        overlap_ratio = _text_image_overlap_ratio(retained_lines, image_regions, text_area)

        if not usable_text:
            classification = PageClassification.IMAGE
            page_warnings.append(
                ProjectWarning(
                    code="no_text_layer",
                    message="No usable selectable text layer was found; the page is retained as an image.",
                    page_index=page.page_index,
                    severity=WarningSeverity.WARNING,
                )
            )
            needs_full = True
        elif image_signal and (
            overlap_ratio >= AMBIGUOUS_TEXT_IMAGE_OVERLAP_RATIO
            or (image_coverage_ratio >= FULL_PAGE_IMAGE_COVERAGE_RATIO and overlap_ratio > 0.0)
        ):
            classification = PageClassification.IMAGE
            page_warnings.append(
                ProjectWarning(
                    code="ambiguous_image_overlap",
                    message="Text overlaps a page-scale illustration; a full-page image fallback was retained.",
                    page_index=page.page_index,
                    severity=WarningSeverity.WARNING,
                )
            )
            needs_full = True
        elif image_signal and text_volume_ratio < MIN_TEXT_VOLUME_RATIO:
            classification = PageClassification.IMAGE
            page_warnings.append(
                ProjectWarning(
                    code="low_text_volume",
                    message="The selectable text volume is too small to separate confidently from the illustration.",
                    page_index=page.page_index,
                    severity=WarningSeverity.WARNING,
                )
            )
            needs_full = True
        elif image_signal and options.include_images:
            classification = PageClassification.MIXED
            needs_full = True
        else:
            classification = PageClassification.TEXT
            needs_full = False

        if options.detect_cropped_images:
            page_warnings.extend(
                _cropped_image_warnings(page.page_index, image_regions, page.width, page.height)
            )

        plans.append(
            _PagePlan(
                page_index=page.page_index,
                width=page.width,
                height=page.height,
                classification=classification,
                has_text_layer=usable_text,
                text_character_count=text_character_count,
                text_drafts=text_drafts,
                image_regions=image_regions if classification is PageClassification.MIXED else (),
                warnings=tuple(page_warnings),
                needs_full_page_render=needs_full,
            )
        )
    return tuple(plans)


def _mark_document_continuations(plans: Sequence[_PagePlan]) -> tuple[_PagePlan, ...]:
    marked: list[_PagePlan] = []
    previous_drafts: tuple[TextDraft, ...] = ()
    for plan in plans:
        drafts, continued = mark_cross_page_continuation(previous_drafts, plan.text_drafts)
        warnings = list(plan.warnings)
        if continued:
            if previous_drafts[-1].text.endswith(("-", "\u00ad")):
                previous_plan = marked[-1]
                dehyphenated_previous = (
                    *previous_drafts[:-1],
                    previous_drafts[-1].with_text(previous_drafts[-1].text[:-1]),
                )
                marked[-1] = _PagePlan(
                    page_index=previous_plan.page_index,
                    width=previous_plan.width,
                    height=previous_plan.height,
                    classification=previous_plan.classification,
                    has_text_layer=previous_plan.has_text_layer,
                    text_character_count=previous_plan.text_character_count,
                    text_drafts=dehyphenated_previous,
                    image_regions=previous_plan.image_regions,
                    warnings=previous_plan.warnings,
                    needs_full_page_render=previous_plan.needs_full_page_render,
                )
                warnings.append(
                    ProjectWarning(
                        code="cross_page_dehyphenated",
                        message="A line-break hyphen was removed across a page boundary.",
                        page_index=plan.page_index,
                        severity=WarningSeverity.INFO,
                    )
                )
            warnings.append(
                ProjectWarning(
                    code="cross_page_continuation",
                    message="The first paragraph continues from the previous page.",
                    page_index=plan.page_index,
                    severity=WarningSeverity.INFO,
                )
            )
        updated = _PagePlan(
            page_index=plan.page_index,
            width=plan.width,
            height=plan.height,
            classification=plan.classification,
            has_text_layer=plan.has_text_layer,
            text_character_count=plan.text_character_count,
            text_drafts=drafts,
            image_regions=plan.image_regions,
            warnings=tuple(warnings),
            needs_full_page_render=plan.needs_full_page_render,
        )
        marked.append(updated)
        previous_drafts = drafts
    return tuple(marked)


def _detect_chapters(plans: Sequence[_PagePlan], page_count: int) -> tuple[ChapterDefinition, ...]:
    candidates: list[tuple[int, str]] = []
    for plan in plans:
        headings = [draft for draft in plan.text_drafts if draft.kind is TextBlockKind.HEADING]
        if headings:
            candidates.append((plan.page_index, headings[0].text.strip()))
    chapters: list[ChapterDefinition] = []
    for index, (start_page, title) in enumerate(candidates):
        if index and start_page <= candidates[index - 1][0]:
            continue
        end_page = candidates[index + 1][0] - 1 if index + 1 < len(candidates) else page_count - 1
        chapters.append(
            ChapterDefinition(
                title=title,
                start_page_index=start_page,
                end_page_index=end_page,
                chapter_id=f"chapter-{start_page + 1}-{len(chapters) + 1}",
                level=1,
            )
        )
    return tuple(chapters)


def _read_pdf_summary(
    path: Path,
    fingerprint: SourceFingerprint,
) -> tuple[BookMetadata, int]:
    try:
        with path.open("rb") as stream:
            reader = PdfReader(stream, strict=False)
            if reader.is_encrypted:
                raise EncryptedPdfError(
                    "the source PDF is encrypted and cannot be analyzed without a password"
                )
            page_count = len(reader.pages)
            info = reader.metadata
            root = reader.trailer.get("/Root")
            title = _metadata_text(info, "/Title") or path.stem or "Untitled"
            author = _metadata_text(info, "/Author")
            subject = _metadata_text(info, "/Subject")
            keywords = _metadata_text(info, "/Keywords")
            language = _metadata_text(info, "/Lang")
            if not language and root is not None:
                language = _metadata_text(root, "/Lang")
            producer = _metadata_text(info, "/Publisher", "/Producer")
            published_date = _parse_pdf_date(_metadata_text(info, "/CreationDate", "/ModDate"))
            subjects = _split_metadata_list(subject) + _split_metadata_list(keywords)
            metadata = BookMetadata(
                title=normalize_text(title).strip(),
                authors=tuple(_split_authors(author)),
                language=normalize_text(language).strip() if language else "en",
                identifier=f"urn:sha256:{fingerprint.sha256}",
                publisher=producer or None,
                description=subject or None,
                subjects=tuple(dict.fromkeys(subjects)),
                published_date=published_date,
            )
            return metadata, page_count
    except (EncryptedPdfError, CancellationRequested, DomainOperationError):
        raise
    except FileNotFoundError as error:
        raise SourceMissingError(str(path)) from error
    except Exception as error:
        raise CorruptPdfError(f"could not parse PDF metadata: {error}") from error


def _fingerprint_source(path: Path, cancellation: CancellationToken | None) -> SourceFingerprint:
    try:
        initial = path.stat()
        digest = sha256()
        with path.open("rb") as stream:
            while True:
                _check_cancelled(cancellation)
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
        final = path.stat()
    except FileNotFoundError as error:
        raise SourceMissingError(str(path)) from error
    except OSError as error:
        raise DomainOperationError(
            f"could not fingerprint source PDF {path!s}: {error}",
            OperationErrorCode.IO_ERROR,
        ) from error
    if initial.st_size != final.st_size or initial.st_mtime_ns != final.st_mtime_ns:
        raise DomainOperationError(
            f"source PDF {path!s} changed while it was being fingerprinted",
            OperationErrorCode.SOURCE_CHANGED,
        )
    return SourceFingerprint(str(path), final.st_size, final.st_mtime_ns, digest.hexdigest())


def _validate_source_path(source_path: str) -> Path:
    if not isinstance(source_path, str) or not source_path.strip():
        raise SourceMissingError(source_path if isinstance(source_path, str) else None)
    path = Path(source_path)
    try:
        if not path.is_file():
            raise SourceMissingError(source_path)
    except OSError as error:
        raise SourceMissingError(source_path) from error
    return path


def _check_cancelled(cancellation: CancellationToken | None) -> None:
    if cancellation is None:
        return
    if getattr(cancellation, "is_cancelled", False):
        cancellation.raise_if_cancelled()
        raise CancellationRequested()
    cancellation.raise_if_cancelled()


def _report(
    progress: ProgressReporter | None,
    completed: int,
    total: int,
    message: str,
    *,
    current_page_index: int | None = None,
) -> None:
    if progress is None:
        return
    try:
        progress.report(
            ProgressUpdate(
                stage=ProgressStage.ANALYSIS,
                completed=completed,
                total=total,
                message=message,
                current_page_index=current_page_index,
            )
        )
    except Exception as error:  # noqa: BLE001 - callback failures must retain their type
        raise _ProgressCallbackFailure(error) from None


def _metadata_text(metadata: Any, *keys: str) -> str:
    if metadata is None:
        return ""
    for key in keys:
        try:
            value = metadata.get(key)
        except AttributeError:
            try:
                value = metadata[key]
            except (KeyError, TypeError):
                value = None
        if value is not None:
            text = normalize_text(str(value)).strip()
            if text:
                return text
    return ""


def _split_authors(value: str) -> list[str]:
    if not value:
        return []
    separator = ";" if ";" in value else ","
    return [normalize_text(part).strip() for part in value.split(separator) if part.strip()]


def _split_metadata_list(value: str) -> list[str]:
    if not value:
        return []
    return [normalize_text(part).strip() for part in re.split(r"[,;]", value) if part.strip()]


def _parse_pdf_date(value: str) -> str | None:
    if not value:
        return None
    candidate = value.removeprefix("D:")
    match = re.match(r"(\d{4})(\d{2})?(\d{2})?", candidate)
    if match is None:
        return None
    year, month, day = match.groups()
    try:
        return date(int(year), int(month or 1), int(day or 1)).isoformat()
    except ValueError:
        return None


def _positive_dimension(value: Any, name: str) -> float:
    try:
        dimension = float(value)
    except (TypeError, ValueError) as error:
        raise CorruptPdfError(f"{name} is not numeric") from error
    if dimension <= 0:
        raise CorruptPdfError(f"{name} must be greater than zero")
    return dimension


def _warning_message(code: str) -> str:
    messages = {
        "page_number_removed": "A repeated printed page number was omitted from selectable text.",
        "repeated_header": "A repeated header was omitted from selectable text.",
        "repeated_footer": "A repeated footer was omitted from selectable text.",
    }
    return messages.get(code, "A repeated margin line was omitted from selectable text.")


def _cropped_image_warnings(
    page_index: int,
    regions: Sequence[BoundingBox],
    page_width: float,
    page_height: float,
) -> list[ProjectWarning]:
    warnings: list[ProjectWarning] = []
    for region in regions:
        touches_edge = (
            region.left <= 0.0
            or region.top <= 0.0
            or region.right >= page_width
            or region.bottom >= page_height
        )
        if touches_edge:
            warnings.append(
                ProjectWarning(
                    code="cropped_image",
                    message="An illustration touches the page edge and was cropped from the rendered page.",
                    page_index=page_index,
                    severity=WarningSeverity.INFO,
                )
            )
    return warnings


def _text_image_overlap_ratio(
    lines: Sequence[TextLine],
    image_regions: Sequence[BoundingBox],
    text_area: float,
) -> float:
    if text_area <= 0 or not image_regions:
        return 0.0
    overlap_rectangles = [
        intersection
        for line in lines
        for image in image_regions
        if (intersection := _intersection(line.bounds, image)) is not None
    ]
    return min(1.0, _rectangle_union_area(overlap_rectangles) / text_area)


def _rectangle_union_area(rectangles: Sequence[BoundingBox]) -> float:
    if not rectangles:
        return 0.0
    x_edges = sorted(
        {edge for rectangle in rectangles for edge in (rectangle.left, rectangle.right)}
    )
    total = 0.0
    for left, right in pairwise(x_edges):
        if right <= left:
            continue
        y_ranges = [
            (rectangle.top, rectangle.bottom)
            for rectangle in rectangles
            if rectangle.left < right and rectangle.right > left
        ]
        total += (right - left) * _merged_interval_length(y_ranges)
    return total


def _merged_interval_length(ranges: Sequence[tuple[float, float]]) -> float:
    if not ranges:
        return 0.0
    ordered = sorted(ranges)
    start, end = ordered[0]
    total = 0.0
    for next_start, next_end in ordered[1:]:
        if next_start > end:
            total += end - start
            start, end = next_start, next_end
        else:
            end = max(end, next_end)
    return total + end - start


def _intersection(left: BoundingBox, right: BoundingBox) -> BoundingBox | None:
    result_left = max(left.left, right.left)
    result_top = max(left.top, right.top)
    result_right = min(left.right, right.right)
    result_bottom = min(left.bottom, right.bottom)
    if result_right <= result_left or result_bottom <= result_top:
        return None
    return BoundingBox(result_left, result_top, result_right, result_bottom)


def _with_reading_order(block: Any, reading_order: int) -> Any:
    if isinstance(block, ImageBlock):
        return ImageBlock(
            asset_id=block.asset_id,
            bounds=block.bounds,
            is_full_page=block.is_full_page,
            mime_type=block.mime_type,
            alt_text=block.alt_text,
            reading_order=reading_order,
            block_id=block.block_id,
        )
    return block
