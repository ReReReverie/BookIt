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
    THUMBNAIL_MAX_HEIGHT,
    THUMBNAIL_MAX_PIXELS,
    THUMBNAIL_MAX_WIDTH,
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
    "CROSS_PAGE_CONTINUATION_MARKER",
    "FULL_PAGE_IMAGE_COVERAGE_RATIO",
    "HEADING_SIZE_RATIO",
    "MIN_IMAGE_COVERAGE_RATIO",
    "MIN_TEXT_VOLUME_RATIO",
    "THUMBNAIL_MAX_HEIGHT",
    "THUMBNAIL_MAX_PIXELS",
    "THUMBNAIL_MAX_WIDTH",
    "AnalysisAsset",
    "CorruptPdfError",
    "EncryptedPdfError",
    "PdfAnalysisArtifact",
    "PdfAnalysisError",
    "PdfCorruptError",
    "PdfDependencyError",
    "PdfEncryptedError",
    "PdfPageArtifact",
    "PdfProjectAnalyzer",
    "stage_analysis_assets",
]
