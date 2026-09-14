"""Focused contract tests for the immutable domain snapshots."""

from dataclasses import FrozenInstanceError, replace
from typing import Any, cast

import pytest

from pdf_to_epub_converter.domain.models import (
    MAX_IMAGE_HEIGHT,
    MAX_IMAGE_PIXELS,
    MAX_IMAGE_WIDTH,
    MAX_RENDER_DPI,
    MIN_RENDER_DPI,
    AnalysisOptions,
    AnalysisResult,
    AssetMetadata,
    BookMetadata,
    ChapterDefinition,
    ConversionProject,
    ExportResult,
    HeadingBlock,
    ImageBlock,
    OperationErrorCode,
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

CONTENT_DIGEST = "a" * 64
CHANGED_DIGEST = "b" * 64


def fingerprint(
    path: str = "book.pdf",
    *,
    digest: str = CONTENT_DIGEST,
    modified_time_ns: int = 10,
) -> SourceFingerprint:
    """Create a valid source fingerprint for a test fixture."""

    return SourceFingerprint(
        source_path=path,
        size_bytes=128,
        modified_time_ns=modified_time_ns,
        sha256=digest,
    )


def text_page(page_index: int, *, block_id: str | None = None) -> PageAnalysis:
    """Create a valid text page with deterministic block order."""

    return PageAnalysis(
        page_index=page_index,
        classification=PageClassification.TEXT,
        content_blocks=[
            ParagraphBlock(
                text=f"Page {page_index}",
                reading_order=0,
                block_id=block_id or f"paragraph-{page_index}",
            )
        ],
    )


def image_page(
    page_index: int = 0,
    *,
    asset_id: str = "page-image",
    mime_type: str = "image/png",
    has_text_layer: bool = True,
    warnings: list[ProjectWarning] | None = None,
) -> PageAnalysis:
    """Create a valid full-page image fallback fixture."""

    return PageAnalysis(
        page_index=page_index,
        classification=PageClassification.IMAGE,
        content_blocks=[
            ImageBlock(
                asset_id=asset_id,
                is_full_page=True,
                mime_type=mime_type,
                reading_order=0,
                block_id=f"image-{page_index}",
            ),
            PageBreakBlock(reading_order=1, block_id=f"break-{page_index}"),
        ],
        warnings=warnings or [],
        has_text_layer=has_text_layer,
    )


def complete_project(
    *,
    pages: tuple[PageAnalysis, ...] = (text_page(0),),
    source: SourceFingerprint | None = None,
    source_link_status: RelinkOutcome = RelinkOutcome.MATCHED,
    metadata: BookMetadata | None = None,
    chapters: tuple[ChapterDefinition, ...] = (),
) -> ConversionProject:
    """Create a complete project with a coherent current source state."""

    analyzed_source = source or fingerprint()
    return ConversionProject(
        project_id="project-1",
        source_path=analyzed_source.source_path,
        source_fingerprint=analyzed_source,
        metadata=metadata or BookMetadata(),
        page_analyses=pages,
        chapters=chapters,
        analysis_complete=True,
        source_link_status=source_link_status,
    )


def assign_frozen_attribute(instance: object, attribute_name: str, value: object) -> None:
    """Attempt mutation without making static type checking reject the test itself."""

    setattr(instance, attribute_name, value)


def assert_source_link_status(project: ConversionProject, expected: RelinkOutcome) -> None:
    """Assert mutable relink state without stale type narrowing between calls."""

    assert project.source_link_status is expected


def test_nested_snapshots_and_collections_are_immutable() -> None:
    page = text_page(0)
    metadata = BookMetadata(authors=["Author"], subjects=["Subject"])
    project = ConversionProject(
        project_id="project-1",
        metadata=metadata,
        page_analyses=[page],
    )

    assert isinstance(page.content_blocks, tuple)
    assert isinstance(page.warnings, tuple)
    assert isinstance(metadata.authors, tuple)
    assert isinstance(metadata.subjects, tuple)
    assert isinstance(project.page_analyses, tuple)
    assert isinstance(project.chapters, tuple)
    assert isinstance(project.warnings, tuple)

    with pytest.raises(FrozenInstanceError):
        assign_frozen_attribute(page, "content_blocks", ())
    with pytest.raises(FrozenInstanceError):
        assign_frozen_attribute(page.content_blocks[0], "text", "edited")
    with pytest.raises(FrozenInstanceError):
        assign_frozen_attribute(metadata, "authors", (*metadata.authors, "Another author"))

    with pytest.raises(FrozenInstanceError):
        assign_frozen_attribute(project, "page_analyses", (*project.page_analyses, page))


def test_replacement_api_revalidates_classification_and_page_order() -> None:
    page = text_page(0)
    edited_page = page.with_classification_override(PageClassification.TEXT)

    assert edited_page is not page
    assert edited_page.effective_classification is PageClassification.TEXT

    with pytest.raises(ValueError, match="MIXED pages"):
        replace(page, classification_override=PageClassification.MIXED)

    project = ConversionProject(project_id="project-1", page_analyses=[page])
    with pytest.raises(ValueError, match="contiguous ordered"):
        project.replace(page_analyses=(text_page(1),))


def test_project_assignment_is_blocked_for_frozen_snapshots() -> None:
    project = complete_project()

    with pytest.raises(FrozenInstanceError):
        assign_frozen_attribute(project, "source_path", None)
    assert project.source_path == "book.pdf"
    assert project.can_export

    with pytest.raises(FrozenInstanceError):
        assign_frozen_attribute(project, "analysis_complete", False)
    assert project.analysis_complete is True


def test_no_text_page_requires_exact_fallback_shape_and_warning() -> None:
    warning = ProjectWarning(
        code="no_text_layer",
        message="No usable text layer; retained the rendered page image.",
        page_index=0,
    )
    page = image_page(has_text_layer=False, warnings=[warning])

    assert page.effective_classification is PageClassification.IMAGE
    assert len(page.image_blocks) == 1
    assert page.image_blocks[0].is_full_page
    assert page.ordered_blocks[-1].block_type.value == "pagebreak"

    with pytest.raises(ValueError, match="no_text_layer warning"):
        image_page(has_text_layer=False)

    with pytest.raises(ValueError, match="IMAGE classification"):
        PageAnalysis(
            page_index=0,
            classification=PageClassification.TEXT,
            content_blocks=[ParagraphBlock("text", block_id="paragraph")],
            has_text_layer=False,
            warnings=[warning],
        )

    with pytest.raises(ValueError, match="exactly one full-page image"):
        PageAnalysis(
            page_index=0,
            classification=PageClassification.IMAGE,
            content_blocks=[
                ImageBlock("one", reading_order=0, block_id="one"),
                ImageBlock("two", reading_order=1, block_id="two"),
                PageBreakBlock(reading_order=2, block_id="break"),
            ],
            has_text_layer=False,
            warnings=[warning],
        )


def test_page_classification_and_block_order_invariants_are_deterministic() -> None:
    first = ParagraphBlock("first", reading_order=1, block_id="first")
    second = HeadingBlock("second", reading_order=0, block_id="second")
    page = PageAnalysis(
        page_index=0,
        classification=PageClassification.TEXT,
        content_blocks=[first, second],
    )

    assert [block.block_id for block in page.ordered_blocks] == ["second", "first"]
    assert [block.text for block in page.text_blocks] == ["second", "first"]

    with pytest.raises(ValueError, match="unique reading_order"):
        PageAnalysis(
            page_index=0,
            classification=PageClassification.TEXT,
            content_blocks=[
                ParagraphBlock("one", reading_order=0),
                ParagraphBlock("two", reading_order=0),
            ],
        )

    with pytest.raises(ValueError, match="unique block_id"):
        PageAnalysis(
            page_index=0,
            classification=PageClassification.TEXT,
            content_blocks=[
                ParagraphBlock("one", reading_order=0, block_id="same"),
                ParagraphBlock("two", reading_order=1, block_id="same"),
            ],
        )

    with pytest.raises(ValueError, match="may contain only text"):
        PageAnalysis(
            page_index=0,
            classification=PageClassification.TEXT,
            content_blocks=[
                ParagraphBlock("text", reading_order=0),
                ImageBlock("image", reading_order=1),
            ],
        )

    with pytest.raises(ValueError, match="at least one text block"):
        PageAnalysis(
            page_index=0,
            classification=PageClassification.MIXED,
            content_blocks=[ImageBlock("image", reading_order=0)],
        )


def test_image_asset_references_require_image_mime_and_consistency() -> None:
    assert ImageBlock("asset", mime_type=" IMAGE/PNG ").mime_type == "image/png"
    assert AssetMetadata("asset", "IMAGE/PNG", CONTENT_DIGEST, 12).mime_type == "image/png"

    with pytest.raises(ValueError, match="image MIME type"):
        ImageBlock("asset", mime_type="text/plain")

    first_page = image_page(asset_id="shared", mime_type="image/png")
    second_page = image_page(page_index=1, asset_id="shared", mime_type="image/jpeg")
    with pytest.raises(ValueError, match="consistent image MIME type"):
        ConversionProject(project_id="project-1", page_analyses=[first_page, second_page])

    standalone_cover = ConversionProject(
        project_id="project-1",
        metadata=BookMetadata(cover_asset_id="standalone-cover"),
        page_analyses=[first_page],
    )
    assert standalone_cover.cover_asset_id == "standalone-cover"
    assert standalone_cover.asset_ids == ("shared", "standalone-cover")

    project = ConversionProject(
        project_id="project-1",
        metadata=BookMetadata(cover_asset_id="shared"),
        page_analyses=[first_page],
    )
    assert project.asset_ids == ("shared",)


def test_project_pages_chapters_and_sections_are_ordered_and_bounded() -> None:
    pages = tuple(text_page(index) for index in range(5))
    chapters = (
        ChapterDefinition("First", 1, 1, chapter_id="first", level=1),
        ChapterDefinition("Second", 3, 3, chapter_id="second", level=2),
    )
    project = complete_project(pages=pages, chapters=chapters)

    section_ranges = [
        (section.title, section.start_page_index, section.end_page_index)
        for section in project.export_sections()
    ]
    assert section_ranges == [
        ("Untitled", 0, 0),
        ("First", 1, 1),
        ("Untitled", 2, 2),
        ("Second", 3, 3),
        ("Untitled", 4, 4),
    ]
    assert [section.automatic for section in project.export_sections()] == [
        True,
        False,
        True,
        False,
        True,
    ]

    no_chapter_project = complete_project(pages=pages, chapters=())
    sections = no_chapter_project.export_sections()
    assert sections[0].automatic
    assert (sections[0].start_page_index, sections[0].end_page_index) == (0, 4)

    with pytest.raises(ValueError, match="contiguous ordered"):
        ConversionProject(project_id="project-1", page_analyses=[text_page(1)])

    with pytest.raises(ValueError, match="outside"):
        complete_project(pages=pages, chapters=(ChapterDefinition("Too late", 0, 5),))

    with pytest.raises(ValueError, match="non-overlapping"):
        complete_project(
            pages=pages,
            chapters=(
                ChapterDefinition("First", 0, 2),
                ChapterDefinition("Overlaps", 2, 3),
            ),
        )

    with pytest.raises(ValueError, match="first chapter level"):
        complete_project(pages=pages, chapters=(ChapterDefinition("Nested", 0, 0, level=2),))

    with pytest.raises(ValueError, match="jump"):
        complete_project(
            pages=pages,
            chapters=(
                ChapterDefinition("First", 0, 0, chapter_id="one"),
                ChapterDefinition("Deep", 1, 1, chapter_id="three", level=3),
            ),
        )

    with pytest.raises(ValueError, match="chapter_id"):
        complete_project(
            pages=pages,
            chapters=(
                ChapterDefinition("One", 0, 0, chapter_id="duplicate"),
                ChapterDefinition("Two", 1, 1, chapter_id="duplicate"),
            ),
        )


def test_source_link_matrix_and_relinking_preserve_stale_identity() -> None:
    empty_project = ConversionProject(project_id="project-1")
    assert not empty_project.can_export

    with pytest.raises(FrozenInstanceError):
        assign_frozen_attribute(empty_project, "analysis_complete", True)
    with pytest.raises(ValueError, match="complete project requires"):
        replace(empty_project, analysis_complete=True)

    with pytest.raises(ValueError, match="moved source"):
        ConversionProject(
            project_id="project-1",
            source_link_status=RelinkOutcome.MOVED_SAME_CONTENT,
        )

    source = fingerprint()
    project = complete_project(source=source)
    changed_candidate = fingerprint(
        "replacement.pdf",
        digest=CHANGED_DIGEST,
        modified_time_ns=11,
    )
    result = project.relink(changed_candidate)

    assert result.outcome is RelinkOutcome.CHANGED_REQUIRES_REANALYSIS
    assert_source_link_status(project, RelinkOutcome.CHANGED_REQUIRES_REANALYSIS)
    assert project.source_path == changed_candidate.source_path
    assert project.source_fingerprint == source
    assert not project.can_export

    missing_after_change = project.relink(None)
    assert missing_after_change.outcome is RelinkOutcome.MISSING
    assert_source_link_status(project, missing_after_change.outcome)
    assert project.source_path == source.source_path
    assert project.source_fingerprint == source
    assert not project.can_export

    moved_candidate = fingerprint("moved-book.pdf")
    moved_result = project.relink(moved_candidate)
    assert moved_result.outcome is RelinkOutcome.MOVED_SAME_CONTENT
    assert_source_link_status(project, moved_result.outcome)
    assert project.source_path == "moved-book.pdf"
    assert project.can_export

    missing_result = project.relink(None)
    assert missing_result.outcome is RelinkOutcome.MISSING
    assert project.source_fingerprint == moved_candidate
    assert not project.can_export


def test_complete_project_requires_source_identity_and_contentful_text_pages() -> None:
    with pytest.raises(ValueError, match="complete project requires source_path"):
        ConversionProject(
            project_id="project-1",
            analysis_complete=True,
            source_link_status=RelinkOutcome.MISSING,
        )

    source = fingerprint()
    with pytest.raises(ValueError, match="at least one analyzed page"):
        ConversionProject(
            project_id="project-1",
            source_path=source.source_path,
            source_fingerprint=source,
            analysis_complete=True,
        )

    empty_text_page = PageAnalysis(
        page_index=0,
        classification=PageClassification.TEXT,
    )
    with pytest.raises(ValueError, match="requires at least one text block"):
        complete_project(pages=(empty_text_page,), source=source)

    stale_project = complete_project(
        source=source,
        source_link_status=RelinkOutcome.MISSING,
    )
    assert stale_project.source_fingerprint == source
    assert not stale_project.can_export


def test_image_resource_settings_have_conservative_upper_bounds() -> None:
    options = AnalysisOptions(
        render_dpi=MIN_RENDER_DPI,
        max_image_width=MAX_IMAGE_WIDTH,
        max_image_height=MAX_IMAGE_HEIGHT,
        max_image_pixels=MAX_IMAGE_PIXELS,
    )
    assert options.render_dpi == MIN_RENDER_DPI

    with pytest.raises(ValueError, match="render_dpi"):
        AnalysisOptions(render_dpi=MIN_RENDER_DPI - 1)
    with pytest.raises(ValueError, match="render_dpi"):
        AnalysisOptions(render_dpi=MAX_RENDER_DPI + 1)
    with pytest.raises(ValueError, match="max_image_width"):
        AnalysisOptions(max_image_width=MAX_IMAGE_WIDTH + 1)
    with pytest.raises(ValueError, match="max_image_height"):
        AnalysisOptions(max_image_height=MAX_IMAGE_HEIGHT + 1)
    with pytest.raises(ValueError, match="max_image_pixels"):
        AnalysisOptions(max_image_pixels=MAX_IMAGE_PIXELS + 1)


def test_analysis_result_state_matrix_is_strict_and_immutable() -> None:
    project = complete_project()
    incomplete_project = ConversionProject(project_id="project-1")

    completed = AnalysisResult(status=OperationStatus.COMPLETED, project=project)
    assert completed.succeeded
    assert completed.warnings == ()

    cancelled = AnalysisResult(
        status=OperationStatus.CANCELLED,
        project=incomplete_project,
        error_code=OperationErrorCode.CANCELLED,
    )
    assert cancelled.cancelled

    failed = AnalysisResult(
        status=OperationStatus.FAILED,
        error_code=OperationErrorCode.ANALYSIS_FAILED,
        error_message="parser failed",
    )
    assert failed.failed

    with pytest.raises(ValueError, match="complete project"):
        AnalysisResult(status=OperationStatus.COMPLETED, project=incomplete_project)

    stale_project = complete_project()
    stale_project.relink(None)
    with pytest.raises(ValueError, match="resolved source"):
        AnalysisResult(status=OperationStatus.COMPLETED, project=stale_project)

    with pytest.raises(ValueError, match="incomplete project"):
        AnalysisResult(
            status=OperationStatus.CANCELLED,
            project=project,
            error_code=OperationErrorCode.CANCELLED,
        )
    with pytest.raises(ValueError, match="cancelled error code"):
        AnalysisResult(status=OperationStatus.CANCELLED)
    with pytest.raises(ValueError, match="error_message"):
        AnalysisResult(status=OperationStatus.FAILED, error_code=OperationErrorCode.ANALYSIS_FAILED)


def test_export_result_preserves_coded_validation_issues() -> None:
    issue = ValidationIssue("missing-resource", "resource is missing", path="OEBPS/book.xhtml")
    completed = ExportResult(
        status=OperationStatus.COMPLETED,
        output_path="book.epub",
        output_committed=True,
    )
    failed = ExportResult(
        status=OperationStatus.FAILED,
        error_code=OperationErrorCode.VALIDATION_FAILED,
        error_message="EPUB validation failed",
        validation_errors=[issue],
    )

    assert completed.succeeded
    assert failed.failed
    assert failed.validation_errors == (issue,)
    assert issue.format() == "missing-resource (OEBPS/book.xhtml): resource is missing"

    with pytest.raises(ValueError, match="ValidationIssue"):
        ExportResult(
            status=OperationStatus.FAILED,
            error_code=OperationErrorCode.VALIDATION_FAILED,
            error_message="EPUB validation failed",
            validation_errors=cast(Any, ["missing resource"]),
        )
    with pytest.raises(ValueError, match="must include validation_errors"):
        ExportResult(
            status=OperationStatus.FAILED,
            error_code=OperationErrorCode.VALIDATION_FAILED,
            error_message="EPUB validation failed",
        )
    with pytest.raises(ValueError, match="validation_errors require"):
        ExportResult(
            status=OperationStatus.FAILED,
            error_code=OperationErrorCode.EXPORT_FAILED,
            error_message="EPUB validation failed",
            validation_errors=[issue],
        )
    with pytest.raises(ValueError, match="cancelled error code"):
        ExportResult(status=OperationStatus.CANCELLED)
