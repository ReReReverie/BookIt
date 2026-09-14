"""Focused synthetic coverage for the PDF analysis adapter."""

from __future__ import annotations

from dataclasses import dataclass, field
from io import BytesIO
from math import ceil
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from reportlab.lib.pdfencrypt import StandardEncryption
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from pdf_to_epub_converter.analysis import (
    COVER_THUMBNAIL_MAX_HEIGHT,
    COVER_THUMBNAIL_MAX_PIXELS,
    COVER_THUMBNAIL_MAX_WIDTH,
    CROSS_PAGE_CONTINUATION_MARKER,
    CoverValidationError,
    PdfAnalysisArtifact,
    PdfCorruptError,
    PdfEncryptedError,
    PdfProjectAnalyzer,
    create_cover_thumbnail,
    validate_custom_cover,
)
from pdf_to_epub_converter.analysis import pdf_analyzer as pdf_analyzer_module
from pdf_to_epub_converter.analysis.rendering import render_bounded_page
from pdf_to_epub_converter.domain import (
    AnalysisOptions,
    AnalysisResult,
    CancellationRequested,
    OperationErrorCode,
    OperationStatus,
    PageClassification,
    ProgressStage,
    run_analysis,
)

PAGE_WIDTH = 612.0
PAGE_HEIGHT = 792.0


@dataclass
class RecordingProgress:
    updates: list[Any] = field(default_factory=list)

    def report(self, update: Any) -> None:
        self.updates.append(update)


@dataclass
class CancelAfterChecks:
    allowed_checks: int
    checks: int = 0

    @property
    def is_cancelled(self) -> bool:
        return False

    def raise_if_cancelled(self) -> None:
        self.checks += 1
        if self.checks > self.allowed_checks:
            raise CancellationRequested()


@dataclass
class MutableCancellation:
    cancelled: bool = False

    @property
    def is_cancelled(self) -> bool:
        return self.cancelled

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise CancellationRequested()


@dataclass
class IdentityCancellation:
    error: CancellationRequested
    cancelled: bool = False

    @property
    def is_cancelled(self) -> bool:
        return self.cancelled

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise self.error


@dataclass
class RaisingProgress:
    error: RuntimeError

    def report(self, update: Any) -> None:
        del update
        raise self.error


class _SyntheticBitmap:
    def __init__(self, image: Image.Image) -> None:
        self._image = image

    def to_pil(self) -> Image.Image:
        return self._image

    def close(self) -> None:
        self._image.close()


class _RendererWithWiderPageGeometry:
    """Mimic PDFium reporting a slightly wider page than pdfplumber."""

    def get_size(self) -> tuple[float, float]:
        return 1003.2, 1.0

    def render(self, *, scale: float) -> _SyntheticBitmap:
        width, height = self.get_size()
        image = Image.new("RGB", (ceil(width * scale), ceil(height * scale)), "white")
        return _SyntheticBitmap(image)


def _image_bytes(color: tuple[int, int, int], size: tuple[int, int] = (120, 90)) -> bytes:
    image = Image.new("RGB", size, color)
    output = BytesIO()
    image.save(output, format="PNG")
    image.close()
    return output.getvalue()


def _build_fixture(path: Path) -> None:
    illustration = ImageReader(BytesIO(_image_bytes((230, 90, 80))))
    full_page = ImageReader(BytesIO(_image_bytes((80, 120, 220), (500, 700))))
    background = ImageReader(BytesIO(_image_bytes((210, 210, 210), (500, 700))))

    document = canvas.Canvas(str(path), pagesize=(PAGE_WIDTH, PAGE_HEIGHT))
    document.setTitle("Synthetic Café Book")
    document.setAuthor("Ada Lovelace")
    document.setSubject("Synthetic analysis fixture")

    document.setFont("Helvetica", 9)
    document.drawString(72, 780, "Shared Header")
    document.drawString(290, 20, "Page 1")
    document.setFont("Helvetica-Bold", 18)
    document.drawString(72, 700, "Chapter 1: Café")
    document.setFont("Helvetica", 12)
    document.drawString(72, 665, "A Unicode paragraph with naïve text and an unfinished")
    document.drawString(72, 650, "thought that continues")
    document.showPage()

    document.setFont("Helvetica", 9)
    document.drawString(72, 780, "Shared Header")
    document.drawString(290, 20, "Page 2")
    document.setFont("Helvetica-Bold", 18)
    document.drawString(72, 700, "Chapter 2: Images")
    document.setFont("Helvetica", 12)
    document.drawString(72, 665, "The inter-")
    document.drawString(72, 650, "national illustration continues here")
    document.drawImage(illustration, 350, 430, width=180, height=135, mask="auto")
    document.showPage()

    document.drawImage(full_page, 56, 46, width=500, height=700, mask="auto")
    document.showPage()

    document.drawImage(background, 56, 46, width=500, height=700, mask="auto")
    document.setFillColorRGB(0, 0, 0)
    document.setFont("Helvetica", 16)
    document.drawString(72, 700, "Text over a page-scale image")
    document.showPage()
    document.save()


def _build_two_illustration_fixture(path: Path) -> None:
    first = ImageReader(BytesIO(_image_bytes((230, 90, 80))))
    second = ImageReader(BytesIO(_image_bytes((80, 120, 220))))
    document = canvas.Canvas(str(path), pagesize=(PAGE_WIDTH, PAGE_HEIGHT))
    document.setFont("Helvetica", 12)
    document.drawString(72, 700, "Selectable text above two independent illustrations.")
    document.drawImage(first, 72, 420, width=180, height=135, mask="auto")
    document.drawImage(second, 330, 420, width=180, height=135, mask="auto")
    document.save()


def test_pdf_analysis_extracts_metadata_text_images_chapters_and_warnings(tmp_path: Path) -> None:
    source = tmp_path / "synthetic-book.pdf"
    _build_fixture(source)

    progress = RecordingProgress()
    artifact = PdfProjectAnalyzer().analyze_artifact(
        str(source),
        AnalysisOptions(render_dpi=72),
        progress=progress,
    )

    assert isinstance(artifact, PdfAnalysisArtifact)
    assert artifact.project.analysis_complete
    assert artifact.project.metadata.title == "Synthetic Café Book"
    assert artifact.project.metadata.authors == ("Ada Lovelace",)
    assert artifact.project.source_fingerprint is not None
    assert artifact.project.source_fingerprint.size_bytes == source.stat().st_size
    assert artifact.project.page_count == 4

    first_page = artifact.project.page_analyses[0]
    second_page = artifact.project.page_analyses[1]
    image_page = artifact.project.page_analyses[2]
    ambiguous_page = artifact.project.page_analyses[3]

    assert first_page.classification is PageClassification.TEXT
    assert second_page.classification is PageClassification.MIXED
    assert image_page.classification is PageClassification.IMAGE
    assert ambiguous_page.classification is PageClassification.IMAGE
    assert image_page.has_text_layer is False
    assert any(warning.code == "no_text_layer" for warning in image_page.warnings)
    assert any(warning.code == "ambiguous_image_overlap" for warning in ambiguous_page.warnings)

    first_text = " ".join(block.text for block in first_page.text_blocks)
    second_text = " ".join(block.text for block in second_page.text_blocks)
    assert "Shared Header" not in first_text
    assert "Page 1" not in first_text
    assert "inter-national" not in second_text
    assert "international" in second_text
    assert "Café" in first_text

    assert len(second_page.image_blocks) == 1
    assert second_page.image_blocks[0].is_full_page is False
    assert image_page.image_blocks[0].is_full_page is True
    assert all(asset.data.startswith(b"\x89PNG") for asset in artifact.assets)
    assert artifact.project.cover_asset_id == "cover-page-0"
    assert artifact.read_cover_asset() is not None
    assert all(not hasattr(page, "thumbnail") for page in artifact.page_artifacts)
    assert any(chapter.title.startswith("Chapter 1") for chapter in artifact.project.chapters)
    assert any(chapter.title.startswith("Chapter 2") for chapter in artifact.project.chapters)

    assert progress.updates
    assert all(update.stage is ProgressStage.ANALYSIS for update in progress.updates)
    completed_values = [update.completed for update in progress.updates]
    assert completed_values == sorted(completed_values)
    assert progress.updates[-1].completed == progress.updates[-1].total


def test_cross_page_continuation_gets_a_visible_marker(tmp_path: Path) -> None:
    source = tmp_path / "continuation.pdf"
    document = canvas.Canvas(str(source), pagesize=(PAGE_WIDTH, PAGE_HEIGHT))
    document.setFont("Helvetica", 12)
    document.drawString(72, 700, "This paragraph has a sufficiently long inter-")
    document.showPage()
    document.drawString(
        72,
        700,
        "national continuation that carries enough selectable text for the detector.",
    )
    document.save()

    artifact = PdfProjectAnalyzer().analyze_artifact(
        str(source),
        AnalysisOptions(render_dpi=72),
    )

    second_page_text = " ".join(
        block.text for block in artifact.project.page_analyses[1].text_blocks
    )
    assert CROSS_PAGE_CONTINUATION_MARKER in second_page_text
    assert "inter-" not in " ".join(
        block.text for block in artifact.project.page_analyses[0].text_blocks
    )


def test_short_selectable_text_remains_text_when_no_image_is_present(tmp_path: Path) -> None:
    source = tmp_path / "short-text.pdf"
    document = canvas.Canvas(str(source), pagesize=(PAGE_WIDTH, PAGE_HEIGHT))
    document.drawString(72, 700, "Hi")
    document.save()

    artifact = PdfProjectAnalyzer().analyze_artifact(
        str(source),
        AnalysisOptions(render_dpi=72),
    )

    page = artifact.project.page_analyses[0]
    assert page.classification is PageClassification.TEXT
    assert page.has_text_layer
    assert page.text_blocks[0].text == "Hi"


def test_no_text_fallback_is_retained_when_optional_images_are_disabled(tmp_path: Path) -> None:
    source = tmp_path / "image-only.pdf"
    _build_fixture(source)

    artifact = PdfProjectAnalyzer().analyze_artifact(
        str(source),
        AnalysisOptions(render_dpi=72, include_images=False),
    )

    assert artifact.project.page_analyses[1].classification is PageClassification.TEXT
    fallback_page = artifact.project.page_analyses[2]
    assert fallback_page.classification is PageClassification.IMAGE
    assert fallback_page.image_blocks[0].is_full_page
    assert fallback_page.image_blocks[0].asset_id in artifact.project.asset_ids
    assert artifact.project.page_analyses[3].classification is PageClassification.IMAGE


def test_analyzer_implements_sync_contract_and_run_analysis_normalizes_results(
    tmp_path: Path,
) -> None:
    source = tmp_path / "cancel.pdf"
    _build_fixture(source)
    analyzer = PdfProjectAnalyzer()

    result = analyzer.analyze(str(source), AnalysisOptions(render_dpi=72))
    assert isinstance(result, AnalysisResult)
    assert result.status is OperationStatus.COMPLETED
    assert result.project is not None

    cancelled = run_analysis(
        analyzer,
        str(source),
        AnalysisOptions(render_dpi=72),
        cancellation=CancelAfterChecks(allowed_checks=1),
    )
    assert cancelled.status is OperationStatus.CANCELLED
    assert cancelled.error_code is OperationErrorCode.CANCELLED


def test_missing_corrupt_and_encrypted_sources_are_typed(tmp_path: Path) -> None:
    analyzer = PdfProjectAnalyzer()
    options = AnalysisOptions(render_dpi=72)
    missing = tmp_path / "missing.pdf"

    missing_result = run_analysis(analyzer, str(missing), options)
    assert missing_result.error_code is OperationErrorCode.SOURCE_MISSING

    corrupt = tmp_path / "corrupt.pdf"
    corrupt.write_bytes(b"not a PDF")
    try:
        analyzer.analyze_artifact(str(corrupt), options)
    except PdfCorruptError:
        pass
    else:
        raise AssertionError("corrupt source did not raise PdfCorruptError")

    encrypted = tmp_path / "encrypted.pdf"
    encrypted_document = canvas.Canvas(
        str(encrypted),
        pagesize=(PAGE_WIDTH, PAGE_HEIGHT),
        encrypt=StandardEncryption("secret"),
    )
    encrypted_document.drawString(72, 700, "Encrypted")
    encrypted_document.save()

    try:
        analyzer.analyze_artifact(str(encrypted), options)
    except PdfEncryptedError:
        pass
    else:
        raise AssertionError("encrypted source did not raise PdfEncryptedError")


def test_rendering_uses_pdfium_geometry_to_keep_rounded_width_within_limit() -> None:
    rendered = render_bounded_page(
        _RendererWithWiderPageGeometry(),
        996.8,
        1.0,
        dpi=720,
        max_width=10_000,
        max_height=100,
        max_pixels=1_000_000,
    )

    try:
        assert rendered.width == 10_000
        assert rendered.height <= 100
        assert rendered.width * rendered.height <= 1_000_000
    finally:
        rendered.close()


def test_numbered_top_margin_prose_remains_usable_text(tmp_path: Path) -> None:
    source = tmp_path / "numbered-top-margin-prose.pdf"
    document = canvas.Canvas(str(source), pagesize=(PAGE_WIDTH, PAGE_HEIGHT))
    for page_number in range(1, 26):
        document.drawString(72, 780, f"Page {page_number}: accepted source text")
        document.showPage()
    document.save()

    artifact = PdfProjectAnalyzer().analyze_artifact(
        str(source),
        AnalysisOptions(render_dpi=72),
    )

    assert len(artifact.project.page_analyses) == 25
    for page_number, page in enumerate(artifact.project.page_analyses, start=1):
        assert page.classification is PageClassification.TEXT
        assert page.has_text_layer
        assert not any(warning.code == "no_text_layer" for warning in page.warnings)
        assert f"Page {page_number}: accepted source text" in " ".join(
            block.text for block in page.text_blocks
        )


def test_progress_callback_runtime_error_propagates_unchanged(tmp_path: Path) -> None:
    source = tmp_path / "progress-error.pdf"
    document = canvas.Canvas(str(source), pagesize=(PAGE_WIDTH, PAGE_HEIGHT))
    document.drawString(72, 700, "Readable page")
    document.save()
    expected_error = RuntimeError("progress callback failed")

    with pytest.raises(RuntimeError, match="progress callback failed") as raised:
        PdfProjectAnalyzer().analyze_artifact(
            str(source),
            AnalysisOptions(render_dpi=72),
            progress=RaisingProgress(expected_error),
        )

    assert raised.value is expected_error


def test_only_the_default_cover_is_rendered_for_text_pages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "text-pages.pdf"
    document = canvas.Canvas(str(source), pagesize=(PAGE_WIDTH, PAGE_HEIGHT))
    for page_number in range(3):
        document.drawString(72, 700, f"Readable page {page_number + 1}")
        document.showPage()
    document.save()

    original_render = pdf_analyzer_module.render_bounded_page
    calls = 0

    def tracked_render(*args: Any, **kwargs: Any) -> Image.Image:
        nonlocal calls
        calls += 1
        return original_render(*args, **kwargs)

    monkeypatch.setattr(pdf_analyzer_module, "render_bounded_page", tracked_render)
    artifact = PdfProjectAnalyzer().analyze_artifact(
        str(source),
        AnalysisOptions(render_dpi=72),
    )

    assert calls == 1
    assert artifact.project.cover_asset_id == "cover-page-0"
    assert tuple(asset.asset_id for asset in artifact.assets) == ("cover-page-0",)
    assert all(not asset.asset_id.startswith("thumbnail-page-") for asset in artifact.assets)


def test_cover_preview_is_on_demand_and_does_not_degrade_full_resolution_asset(
    tmp_path: Path,
) -> None:
    source = tmp_path / "cover-preview.pdf"
    document = canvas.Canvas(str(source), pagesize=(PAGE_WIDTH, PAGE_HEIGHT))
    document.drawString(72, 700, "Cover page text")
    document.showPage()
    document.drawString(72, 700, "Second page text")
    document.save()

    artifact = PdfProjectAnalyzer().analyze_artifact(
        str(source),
        AnalysisOptions(render_dpi=72),
    )
    cover = artifact.read_cover_asset()
    assert cover is not None
    original_bytes = cover.data

    preview = create_cover_thumbnail(original_bytes, cover.mime_type)

    assert preview
    assert preview != original_bytes
    assert artifact.read_cover_asset() is not None
    assert artifact.read_cover_asset().data == original_bytes  # type: ignore[union-attr]
    with Image.open(BytesIO(preview)) as image:
        assert image.width <= COVER_THUMBNAIL_MAX_WIDTH
        assert image.height <= COVER_THUMBNAIL_MAX_HEIGHT
        assert image.width * image.height <= COVER_THUMBNAIL_MAX_PIXELS


def test_custom_cover_validation_requires_matching_bounded_jpeg_or_png() -> None:
    valid_png = _image_bytes((30, 60, 90), (32, 48))
    validate_custom_cover(valid_png, "image/png")

    with pytest.raises(CoverValidationError, match="MIME type"):
        validate_custom_cover(valid_png, "image/jpeg")
    with pytest.raises(CoverValidationError, match="valid JPEG"):
        validate_custom_cover(b"not-an-image", "image/jpeg")
    with pytest.raises(CoverValidationError, match="image/jpeg or image/png"):
        validate_custom_cover(valid_png, "image/webp")


def test_cancellation_is_checked_between_mixed_page_image_crops(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "two-illustrations.pdf"
    _build_two_illustration_fixture(source)
    cancellation = MutableCancellation()
    original_crop = pdf_analyzer_module.crop_page_image
    crop_calls = 0

    def cancel_after_first_crop(*args: Any, **kwargs: Any) -> Image.Image | None:
        nonlocal crop_calls
        crop_calls += 1
        crop = original_crop(*args, **kwargs)
        cancellation.cancelled = True
        return crop

    monkeypatch.setattr(pdf_analyzer_module, "crop_page_image", cancel_after_first_crop)

    with pytest.raises(CancellationRequested):
        PdfProjectAnalyzer().analyze_artifact(
            str(source),
            AnalysisOptions(render_dpi=72),
            cancellation=cancellation,
        )

    assert crop_calls == 1


def test_full_render_closes_when_cancelled_before_first_crop_without_masking_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "cancel-before-first-crop.pdf"
    _build_two_illustration_fixture(source)
    expected_error = CancellationRequested()
    cancellation = IdentityCancellation(expected_error)
    full_render = Image.new("RGB", (612, 792), "white")
    original_close = full_render.close
    resource_state = {"closed": False, "crop_calls": 0}

    def tracked_render(*args: Any, **kwargs: Any) -> Image.Image:
        del args, kwargs
        cancellation.cancelled = True
        return full_render

    def unexpected_crop(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        resource_state["crop_calls"] += 1

    def close_with_failure() -> None:
        resource_state["closed"] = True
        original_close()
        raise RuntimeError("simulated full-render close failure")

    full_render.close = close_with_failure  # type: ignore[method-assign]
    monkeypatch.setattr(pdf_analyzer_module, "render_bounded_page", tracked_render)
    monkeypatch.setattr(pdf_analyzer_module, "crop_page_image", unexpected_crop)

    with pytest.raises(CancellationRequested) as raised:
        PdfProjectAnalyzer().analyze_artifact(
            str(source),
            AnalysisOptions(render_dpi=72),
            cancellation=cancellation,
        )

    assert raised.value is expected_error
    assert resource_state == {"closed": True, "crop_calls": 0}
