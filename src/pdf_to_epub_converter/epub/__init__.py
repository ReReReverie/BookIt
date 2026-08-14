"""EPUB 3 generation, structural validation, and atomic export."""

from .exporter import EPUBExporter, EpubExporter, EpubExporterAdapter
from .generator import (
    DEFAULT_OUTPUT_PROFILE,
    EpubPackage,
    GeneratedFile,
    ImageOptimizationPolicy,
    OutputProfile,
    build_epub_package,
    optimize_image,
)
from .validator import (
    EpubStructuralValidator,
    EpubValidator,
    EpubValidatorAdapter,
    StructuralEpubValidator,
)

__all__ = [
    "DEFAULT_OUTPUT_PROFILE",
    "EPUBExporter",
    "EpubExporter",
    "EpubExporterAdapter",
    "EpubPackage",
    "EpubStructuralValidator",
    "EpubValidator",
    "EpubValidatorAdapter",
    "GeneratedFile",
    "ImageOptimizationPolicy",
    "OutputProfile",
    "StructuralEpubValidator",
    "build_epub_package",
    "optimize_image",
]
