"""PDF inspection, extraction, classification, and bounded rendering."""

from .artifact import AnalysisAsset, PdfAnalysisArtifact, PdfPageArtifact, stage_analysis_assets
from .pdf_analyzer import (
    CorruptPdfError,
    EncryptedPdfError,
    PdfAnalysisError,
    PdfCorruptError,
    PdfDependencyError,
    PdfEncryptedError,
    PdfProjectAnalyzer,
)
from .rendering import (
    COVER_THUMBNAIL_MAX_HEIGHT,
    COVER_THUMBNAIL_MAX_PIXELS,
    COVER_THUMBNAIL_MAX_WIDTH,
    CoverValidationError,
    create_cover_thumbnail,
    validate_custom_cover,
)
from .text import (
    AMBIGUOUS_TEXT_IMAGE_OVERLAP_RATIO,
    CROSS_PAGE_CONTINUATION_MARKER,
    FULL_PAGE_IMAGE_COVERAGE_RATIO,
    HEADING_SIZE_RATIO,
    MIN_IMAGE_COVERAGE_RATIO,
    MIN_TEXT_VOLUME_RATIO,
)

__all__ = [
    "AMBIGUOUS_TEXT_IMAGE_OVERLAP_RATIO",
    "COVER_THUMBNAIL_MAX_HEIGHT",
    "COVER_THUMBNAIL_MAX_PIXELS",
    "COVER_THUMBNAIL_MAX_WIDTH",
    "CROSS_PAGE_CONTINUATION_MARKER",
    "FULL_PAGE_IMAGE_COVERAGE_RATIO",
    "HEADING_SIZE_RATIO",
    "MIN_IMAGE_COVERAGE_RATIO",
    "MIN_TEXT_VOLUME_RATIO",
    "AnalysisAsset",
    "CorruptPdfError",
    "CoverValidationError",
    "EncryptedPdfError",
    "PdfAnalysisArtifact",
    "PdfAnalysisError",
    "PdfCorruptError",
    "PdfDependencyError",
    "PdfEncryptedError",
    "PdfPageArtifact",
    "PdfProjectAnalyzer",
    "create_cover_thumbnail",
    "stage_analysis_assets",
    "validate_custom_cover",
]
