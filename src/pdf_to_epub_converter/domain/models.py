"""Pure domain values for the PDF-to-EPUB conversion pipeline.

The domain deliberately has no dependency on PDF libraries, Qt, or the
filesystem.  Binary image data is owned by a project-scoped asset repository
and is represented here by stable asset identifiers and metadata only.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from math import isfinite
from typing import Any, NoReturn, TypeAlias

_IDENTIFIER_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_MIME_TYPE_PATTERN = re.compile(r"[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+")
_SHA256_PATTERN = re.compile(r"[0-9a-fA-F]{64}")

# Covers are deliberately narrower than general image blocks.  A cover may be
# a standalone asset, so callers cannot infer its format from a page block.
SUPPORTED_COVER_MIME_TYPES = frozenset(("image/jpeg", "image/png"))

MIN_RENDER_DPI = 36
MAX_RENDER_DPI = 600
# These limits are deliberately conservative.  Adapters must apply them before
# allocating image buffers, even when a source PDF advertises larger dimensions.
MAX_IMAGE_WIDTH = 10_000
MAX_IMAGE_HEIGHT = 10_000
MAX_IMAGE_PIXELS = 40_000_000
DEFAULT_MAX_IMAGE_WIDTH = MAX_IMAGE_WIDTH
DEFAULT_MAX_IMAGE_HEIGHT = MAX_IMAGE_HEIGHT
DEFAULT_MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS


def _require_non_empty_string(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value


def _raise_invalid_type(message: str) -> NoReturn:
    """Keep the domain's established ``ValueError`` contract for bad types."""

    raise ValueError(message)


def _immutable_tuple[ItemT](values: Sequence[ItemT], field_name: str) -> tuple[ItemT, ...]:
    """Copy a public sequence input into immutable snapshot storage."""

    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        _raise_invalid_type(f"{field_name} must be a non-string sequence")
    return tuple(values)


def _require_identifier(value: object, field_name: str) -> None:
    identifier = _require_non_empty_string(value, field_name)
    if _IDENTIFIER_PATTERN.fullmatch(identifier) is None:
        raise ValueError(
            f"{field_name} must contain only letters, digits, dots, underscores, or hyphens"
        )


def _normalise_mime_type(value: object, field_name: str = "mime_type") -> str:
    if not isinstance(value, str):
        _raise_invalid_type(f"{field_name} must be a valid MIME type")
    normalised = value.strip().lower()
    if _MIME_TYPE_PATTERN.fullmatch(normalised) is None:
        raise ValueError(f"{field_name} must be a valid MIME type")
    return normalised


def _normalise_image_mime_type(value: object, field_name: str = "mime_type") -> str:
    normalised = _normalise_mime_type(value, field_name)
    if not normalised.startswith("image/"):
        raise ValueError(f"{field_name} must be an image MIME type")
    return normalised


def _require_non_negative_integer(value: object, field_name: str) -> None:
    if type(value) is not int or value < 0:
        raise ValueError(f"{field_name} must be a non-negative integer")


def _require_positive_integer(value: object, field_name: str) -> None:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer")


def _require_non_negative_number(value: object, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _raise_invalid_type(f"{field_name} must be a finite number")
    if not isfinite(float(value)) or float(value) < 0:
        raise ValueError(f"{field_name} must be a finite, non-negative number")


def _require_bool(value: object, field_name: str) -> None:
    if type(value) is not bool:
        raise ValueError(f"{field_name} must be a boolean")


def _validate_optional_string(value: object, field_name: str) -> None:
    if value is not None:
        _require_non_empty_string(value, field_name)


class PageClassification(StrEnum):
    """The detected or user-selected content shape of a PDF page."""

    TEXT = "text"
    IMAGE = "image"
    MIXED = "mixed"


class ContentBlockType(StrEnum):
    """Serialized discriminator for a page content block."""

    TEXT = "text"
    IMAGE = "image"
    PAGEBREAK = "pagebreak"


class TextBlockKind(StrEnum):
    """Semantic text role retained by the EPUB adapter."""

    HEADING = "heading"
    PARAGRAPH = "paragraph"


class WarningSeverity(StrEnum):
    """How prominently a warning should be presented to the user."""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class RelinkOutcome(StrEnum):
    """Result of comparing a selected source with the analyzed source."""

    MATCHED = "matched"
    MOVED_SAME_CONTENT = "moved_same_content"
    MISSING = "missing"
    CHANGED_REQUIRES_REANALYSIS = "changed_requires_reanalysis"


class OperationStatus(StrEnum):
    """Terminal state shared by analysis and export results."""

    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class OperationErrorCode(StrEnum):
    """Stable error categories returned by application-service boundaries."""

    CANCELLED = "cancelled"
    ANALYSIS_FAILED = "analysis_failed"
    EXPORT_FAILED = "export_failed"
    SOURCE_MISSING = "source_missing"
    SOURCE_CHANGED = "source_changed"
    MISSING_ASSET = "missing_asset"
    INVALID_METADATA = "invalid_metadata"
    VALIDATION_FAILED = "validation_failed"
    IO_ERROR = "io_error"
    OUTPUT_REPLACE_FAILED = "output_replace_failed"
    SERIALIZATION_ERROR = "serialization_error"
    UNSUPPORTED_SCHEMA = "unsupported_schema"
    REVISION_CONFLICT = "revision_conflict"


@dataclass(frozen=True, slots=True)
class AssetMetadata:
    """Integrity metadata for one asset owned by a project snapshot."""

    asset_id: str
    mime_type: str
    sha256: str
    size_bytes: int

    def __post_init__(self) -> None:
        _require_identifier(self.asset_id, "asset_id")
        object.__setattr__(self, "mime_type", _normalise_mime_type(self.mime_type))
        if not isinstance(self.sha256, str) or _SHA256_PATTERN.fullmatch(self.sha256) is None:
            raise ValueError("sha256 must be a 64-character hexadecimal digest")
        object.__setattr__(self, "sha256", self.sha256.lower())
        _require_non_negative_integer(self.size_bytes, "size_bytes")

    @property
    def digest(self) -> str:
        """Alias used by adapters that call the content hash a digest."""

        return self.sha256

    @property
    def size(self) -> int:
        """Alias used by adapters that call the byte count a size."""

        return self.size_bytes


AssetDescriptor = AssetMetadata


@dataclass(frozen=True, slots=True)
class BoundingBox:
    """A non-empty page rectangle in normalized PDF points.

    Coordinates use a top-left origin.  The PDF adapter converts from the
    coordinate system used by its source PDF library.
    """

    left: float
    top: float
    right: float
    bottom: float

    def __post_init__(self) -> None:
        for value, field_name in (
            (self.left, "left"),
            (self.top, "top"),
            (self.right, "right"),
            (self.bottom, "bottom"),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                _raise_invalid_type(f"{field_name} must be a finite number")
            if not isfinite(float(value)):
                raise ValueError(f"{field_name} must be a finite number")

        if self.right <= self.left:
            raise ValueError("right must be greater than left")
        if self.bottom <= self.top:
            raise ValueError("bottom must be greater than top")

    @property
    def width(self) -> float:
        return self.right - self.left

    @property
    def height(self) -> float:
        return self.bottom - self.top

    @property
    def area(self) -> float:
        return self.width * self.height


@dataclass(frozen=True, slots=True)
class TextBlock:
    """A selectable heading or paragraph in reading order."""

    text: str
    bounds: BoundingBox | None = None
    reading_order: int = 0
    block_id: str | None = None
    kind: TextBlockKind = TextBlockKind.PARAGRAPH

    @property
    def block_type(self) -> ContentBlockType:
        return ContentBlockType.TEXT

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text.strip():
            raise ValueError("text must be a non-empty string")
        _require_non_negative_integer(self.reading_order, "reading_order")
        _validate_optional_string(self.block_id, "block_id")
        if self.bounds is not None and not isinstance(self.bounds, BoundingBox):
            raise ValueError("bounds must be a BoundingBox or None")
        if not isinstance(self.kind, TextBlockKind):
            _raise_invalid_type("kind must be a TextBlockKind")


@dataclass(frozen=True, slots=True)
class HeadingBlock(TextBlock):
    """Convenience block that always has the heading role."""

    kind: TextBlockKind = field(default=TextBlockKind.HEADING, init=False)


@dataclass(frozen=True, slots=True)
class ParagraphBlock(TextBlock):
    """Convenience block that always has the paragraph role."""

    kind: TextBlockKind = field(default=TextBlockKind.PARAGRAPH, init=False)


@dataclass(frozen=True, slots=True)
class ImageBlock:
    """An illustration or rendered page represented by an external asset."""

    asset_id: str
    bounds: BoundingBox | None = None
    is_full_page: bool = False
    mime_type: str = "image/jpeg"
    alt_text: str | None = None
    reading_order: int = 0
    block_id: str | None = None

    @property
    def block_type(self) -> ContentBlockType:
        return ContentBlockType.IMAGE

    def __post_init__(self) -> None:
        _require_identifier(self.asset_id, "asset_id")
        object.__setattr__(self, "mime_type", _normalise_image_mime_type(self.mime_type))
        _require_bool(self.is_full_page, "is_full_page")
        _require_non_negative_integer(self.reading_order, "reading_order")
        _validate_optional_string(self.alt_text, "alt_text")
        _validate_optional_string(self.block_id, "block_id")
        if self.bounds is not None and not isinstance(self.bounds, BoundingBox):
            raise ValueError("bounds must be a BoundingBox or None")


@dataclass(frozen=True, slots=True)
class PageBreakBlock:
    """A page boundary retained in the EPUB block stream."""

    reading_order: int = 0
    block_id: str | None = None

    @property
    def block_type(self) -> ContentBlockType:
        return ContentBlockType.PAGEBREAK

    def __post_init__(self) -> None:
        _require_non_negative_integer(self.reading_order, "reading_order")
        _validate_optional_string(self.block_id, "block_id")


ContentBlock: TypeAlias = (  # noqa: UP040 - retain the public runtime alias shape
    TextBlock | ImageBlock | PageBreakBlock
)


@dataclass(frozen=True, slots=True)
class ProjectWarning:
    """A user-facing, machine-identifiable issue attached to a project."""

    code: str
    message: str
    page_index: int | None = None
    severity: WarningSeverity = WarningSeverity.WARNING
    block_id: str | None = None

    def __post_init__(self) -> None:
        _require_identifier(self.code, "code")
        _require_non_empty_string(self.message, "message")
        if self.page_index is not None:
            _require_non_negative_integer(self.page_index, "page_index")
        if not isinstance(self.severity, WarningSeverity):
            _raise_invalid_type("severity must be a WarningSeverity")
        _validate_optional_string(self.block_id, "block_id")


@dataclass(frozen=True, slots=True)
class PageAnalysis:
    """Validated, immutable analysis output for one PDF page.

    ``list`` inputs remain accepted for the serializer and adapter boundary,
    but are copied to tuples before the instance becomes observable.  Use
    :func:`dataclasses.replace` or :meth:`with_classification_override` for an
    edited snapshot; the replacement is validated by ``__post_init__``.
    """

    page_index: int
    classification: PageClassification
    content_blocks: Sequence[ContentBlock] = field(default_factory=tuple)
    classification_override: PageClassification | None = None
    warnings: Sequence[ProjectWarning] = field(default_factory=tuple)
    page_width: float | None = None
    page_height: float | None = None
    has_text_layer: bool = True
    text_character_count: int = 0

    def __post_init__(self) -> None:
        _require_non_negative_integer(self.page_index, "page_index")
        if not isinstance(self.classification, PageClassification):
            _raise_invalid_type("classification must be a PageClassification")
        if self.classification_override is not None and not isinstance(
            self.classification_override, PageClassification
        ):
            _raise_invalid_type("classification_override must be a PageClassification or None")

        content_blocks = _immutable_tuple(self.content_blocks, "content_blocks")
        object.__setattr__(self, "content_blocks", content_blocks)
        if not all(
            isinstance(block, (TextBlock, ImageBlock, PageBreakBlock)) for block in content_blocks
        ):
            raise ValueError(
                "content_blocks must contain only TextBlock, ImageBlock, or PageBreakBlock values"
            )

        warnings = _immutable_tuple(self.warnings, "warnings")
        object.__setattr__(self, "warnings", warnings)
        if not all(isinstance(warning, ProjectWarning) for warning in warnings):
            raise ValueError("warnings must contain only ProjectWarning values")
        if self.page_width is not None:
            _require_non_negative_number(self.page_width, "page_width")
            if self.page_width == 0:
                raise ValueError("page_width must be greater than zero")
        if self.page_height is not None:
            _require_non_negative_number(self.page_height, "page_height")
            if self.page_height == 0:
                raise ValueError("page_height must be greater than zero")
        _require_bool(self.has_text_layer, "has_text_layer")
        _require_non_negative_integer(self.text_character_count, "text_character_count")
        self._validate_block_identity()
        self._validate_warning_locations()
        self._validate_image_mime_consistency()
        self._validate_effective_classification()

    def _validate_block_identity(self) -> None:
        reading_orders = [block.reading_order for block in self.content_blocks]
        if len(reading_orders) != len(set(reading_orders)):
            raise ValueError("content_blocks must have unique reading_order values")

        block_ids = [block.block_id for block in self.content_blocks if block.block_id is not None]
        if len(block_ids) != len(set(block_ids)):
            raise ValueError("content_blocks must have unique block_id values")

    def _validate_warning_locations(self) -> None:
        block_ids = {block.block_id for block in self.content_blocks}
        for warning in self.warnings:
            if warning.page_index is not None and warning.page_index != self.page_index:
                raise ValueError("page warning page_index must match the containing page")
            if warning.block_id is not None and warning.block_id not in block_ids:
                raise ValueError("page warning block_id must refer to a block on the page")

    def _validate_image_mime_consistency(self) -> None:
        mime_by_asset: dict[str, str] = {}
        for block in self.image_blocks:
            previous_mime = mime_by_asset.setdefault(block.asset_id, block.mime_type)
            if previous_mime != block.mime_type:
                raise ValueError(
                    "an asset_id must use one consistent image MIME type within a page"
                )

    def _validate_effective_classification(self) -> None:
        effective = self.effective_classification
        text_blocks = [block for block in self.content_blocks if isinstance(block, TextBlock)]
        image_blocks = [block for block in self.content_blocks if isinstance(block, ImageBlock)]
        page_breaks = [block for block in self.content_blocks if isinstance(block, PageBreakBlock)]

        if effective is PageClassification.TEXT:
            if image_blocks:
                raise ValueError("TEXT pages may contain only text and pagebreak blocks")
        elif effective is PageClassification.IMAGE:
            if len(image_blocks) != 1 or not image_blocks[0].is_full_page:
                raise ValueError("IMAGE pages require exactly one full-page image block")
            if len(page_breaks) != 1:
                raise ValueError("IMAGE pages require exactly one pagebreak block")
            if text_blocks:
                raise ValueError("IMAGE pages may not contain text blocks")
            if image_blocks[0].reading_order >= page_breaks[0].reading_order:
                raise ValueError("the IMAGE pagebreak must follow the full-page image")
        else:
            if not text_blocks or not image_blocks:
                raise ValueError("MIXED pages require at least one text block and one image block")

        if not self.has_text_layer:
            if effective is not PageClassification.IMAGE:
                raise ValueError("pages without a text layer must use IMAGE classification")
            no_text_warnings = [
                warning for warning in self.warnings if warning.code == "no_text_layer"
            ]
            if len(no_text_warnings) != 1:
                raise ValueError("pages without a text layer require a no_text_layer warning")

    @property
    def detected_classification(self) -> PageClassification:
        """Alias that makes detector state explicit."""

        return self.classification

    def with_detected_classification(self, value: PageClassification) -> PageAnalysis:
        """Return a validated snapshot with a new detector classification."""

        if not isinstance(value, PageClassification):
            _raise_invalid_type("detected_classification must be a PageClassification")
        return replace(self, classification=value)

    def with_classification_override(self, value: PageClassification | None) -> PageAnalysis:
        """Return a validated snapshot with a new user classification override."""

        if value is not None and not isinstance(value, PageClassification):
            raise ValueError("classification_override must be a PageClassification or None")
        return replace(self, classification_override=value)

    @property
    def effective_classification(self) -> PageClassification:
        """The classification used by downstream conversion."""

        return self.classification_override or self.classification

    @property
    def is_overridden(self) -> bool:
        return self.classification_override is not None

    @property
    def ordered_blocks(self) -> tuple[ContentBlock, ...]:
        """Return blocks in deterministic reading order."""

        return tuple(sorted(self.content_blocks, key=lambda block: block.reading_order))

    @property
    def text_blocks(self) -> tuple[TextBlock, ...]:
        return tuple(block for block in self.ordered_blocks if isinstance(block, TextBlock))

    @property
    def image_blocks(self) -> tuple[ImageBlock, ...]:
        return tuple(block for block in self.ordered_blocks if isinstance(block, ImageBlock))

    @property
    def asset_ids(self) -> tuple[str, ...]:
        """Return referenced asset IDs without duplicates, in block order."""

        return tuple(dict.fromkeys(block.asset_id for block in self.image_blocks))


@dataclass(frozen=True, slots=True)
class BookMetadata:
    """Immutable EPUB package metadata snapshot."""

    title: str = ""
    authors: Sequence[str] = field(default_factory=tuple)
    language: str = "en"
    identifier: str | None = None
    publisher: str | None = None
    description: str | None = None
    subjects: Sequence[str] = field(default_factory=tuple)
    rights: str | None = None
    published_date: str | None = None
    cover_asset_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.title, str):
            _raise_invalid_type("title must be a string")
        authors = _immutable_tuple(self.authors, "authors")
        object.__setattr__(self, "authors", authors)
        if not all(isinstance(author, str) and author.strip() for author in authors):
            raise ValueError("authors must contain only non-empty strings")
        _require_non_empty_string(self.language, "language")
        subjects = _immutable_tuple(self.subjects, "subjects")
        object.__setattr__(self, "subjects", subjects)
        if not all(isinstance(subject, str) and subject.strip() for subject in subjects):
            raise ValueError("subjects must contain only non-empty strings")
        for value, field_name in (
            (self.identifier, "identifier"),
            (self.publisher, "publisher"),
            (self.description, "description"),
            (self.rights, "rights"),
            (self.published_date, "published_date"),
        ):
            _validate_optional_string(value, field_name)
        if self.cover_asset_id is not None:
            _require_identifier(self.cover_asset_id, "cover_asset_id")


@dataclass(frozen=True, slots=True)
class SourceFingerprint:
    """Identity and quick-change metadata for the analyzed source PDF."""

    source_path: str
    size_bytes: int
    modified_time_ns: int
    sha256: str

    def __post_init__(self) -> None:
        _require_non_empty_string(self.source_path, "source_path")
        _require_non_negative_integer(self.size_bytes, "size_bytes")
        _require_non_negative_integer(self.modified_time_ns, "modified_time_ns")
        if not isinstance(self.sha256, str) or _SHA256_PATTERN.fullmatch(self.sha256) is None:
            raise ValueError("sha256 must be a 64-character hexadecimal digest")
        object.__setattr__(self, "sha256", self.sha256.lower())

    @property
    def path(self) -> str:
        return self.source_path

    def has_same_content_as(self, other: SourceFingerprint) -> bool:
        """Compare content identity, deliberately ignoring path and timestamps."""

        if not isinstance(other, SourceFingerprint):
            raise TypeError("other must be a SourceFingerprint")
        return self.size_bytes == other.size_bytes and self.sha256 == other.sha256


@dataclass(frozen=True, slots=True)
class SourceRelinkResult:
    """Outcome returned by a source relink comparison."""

    outcome: RelinkOutcome
    fingerprint: SourceFingerprint | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.outcome, RelinkOutcome):
            _raise_invalid_type("outcome must be a RelinkOutcome")
        if self.outcome is RelinkOutcome.MISSING and self.fingerprint is not None:
            raise ValueError("a missing source cannot have a fingerprint")
        if self.outcome is not RelinkOutcome.MISSING and self.fingerprint is None:
            raise ValueError("a non-missing source outcome requires a fingerprint")


@dataclass(frozen=True, slots=True)
class _SourceLinkTransition:
    """Validated values to install for one source relink transition."""

    result: SourceRelinkResult
    source_path: str | None
    source_fingerprint: SourceFingerprint | None


def compare_source_fingerprint(
    analyzed: SourceFingerprint, candidate: SourceFingerprint | None
) -> SourceRelinkResult:
    """Classify a selected source path against the analyzed source."""

    if candidate is None:
        return SourceRelinkResult(RelinkOutcome.MISSING)
    if not analyzed.has_same_content_as(candidate):
        return SourceRelinkResult(RelinkOutcome.CHANGED_REQUIRES_REANALYSIS, candidate)
    if analyzed.source_path == candidate.source_path:
        return SourceRelinkResult(RelinkOutcome.MATCHED, candidate)
    return SourceRelinkResult(RelinkOutcome.MOVED_SAME_CONTENT, candidate)


@dataclass(frozen=True, slots=True)
class ChapterDefinition:
    """An ordered TOC entry covering a resolved inclusive page range."""

    title: str
    start_page_index: int
    end_page_index: int
    chapter_id: str | None = None
    level: int = 1

    def __post_init__(self) -> None:
        _require_non_empty_string(self.title, "title")
        _require_non_negative_integer(self.start_page_index, "start_page_index")
        _require_non_negative_integer(self.end_page_index, "end_page_index")
        if self.end_page_index < self.start_page_index:
            raise ValueError("end_page_index must not precede start_page_index")
        if self.chapter_id is not None:
            _require_identifier(self.chapter_id, "chapter_id")
        _require_positive_integer(self.level, "level")


@dataclass(frozen=True, slots=True)
class ExportSection:
    """A deterministic EPUB document section with an inclusive page range."""

    title: str
    start_page_index: int
    end_page_index: int
    level: int = 1
    chapter_id: str | None = None
    automatic: bool = False

    def __post_init__(self) -> None:
        _require_non_empty_string(self.title, "title")
        _require_non_negative_integer(self.start_page_index, "start_page_index")
        _require_non_negative_integer(self.end_page_index, "end_page_index")
        if self.end_page_index < self.start_page_index:
            raise ValueError("end_page_index must not precede start_page_index")
        _require_positive_integer(self.level, "level")
        if self.chapter_id is not None:
            _require_identifier(self.chapter_id, "chapter_id")
        _require_bool(self.automatic, "automatic")


@dataclass(frozen=True, slots=True)
class ConversionProject:
    """An immutable, validated project snapshot with controlled relinking.

    Child values and aggregate collections are immutable after construction.
    ``dataclasses.replace`` is the preferred way to create an edited project
    snapshot.  The existing :meth:`relink` workflow is the one deliberate
    controlled mutation and validates/rolls back the complete source state.
    """

    project_id: str
    source_path: str | None = None
    source_fingerprint: SourceFingerprint | None = None
    metadata: BookMetadata = field(default_factory=BookMetadata)
    page_analyses: Sequence[PageAnalysis] = field(default_factory=tuple)
    chapters: Sequence[ChapterDefinition] = field(default_factory=tuple)
    warnings: Sequence[ProjectWarning] = field(default_factory=tuple)
    analysis_complete: bool = False
    source_link_status: RelinkOutcome = RelinkOutcome.MATCHED

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "page_analyses",
            _immutable_tuple(self.page_analyses, "page_analyses"),
        )
        object.__setattr__(self, "chapters", _immutable_tuple(self.chapters, "chapters"))
        object.__setattr__(self, "warnings", _immutable_tuple(self.warnings, "warnings"))
        self._validate_snapshot()

    def _validate_snapshot(self) -> None:
        _require_identifier(self.project_id, "project_id")
        _validate_optional_string(self.source_path, "source_path")
        if not isinstance(self.metadata, BookMetadata):
            _raise_invalid_type("metadata must be a BookMetadata")
        if self.source_fingerprint is not None and not isinstance(
            self.source_fingerprint, SourceFingerprint
        ):
            _raise_invalid_type("source_fingerprint must be a SourceFingerprint or None")
        if not isinstance(self.source_link_status, RelinkOutcome):
            _raise_invalid_type("source_link_status must be a RelinkOutcome")
        if not isinstance(self.page_analyses, tuple):
            _raise_invalid_type("page_analyses must be a tuple")
        if not all(isinstance(page, PageAnalysis) for page in self.page_analyses):
            raise ValueError("page_analyses must contain only PageAnalysis values")
        page_indexes = [page.page_index for page in self.page_analyses]
        if page_indexes != list(range(len(page_indexes))):
            raise ValueError("page_analyses must have zero-based contiguous ordered page indexes")
        if not isinstance(self.chapters, tuple):
            _raise_invalid_type("chapters must be a tuple")
        if not all(isinstance(chapter, ChapterDefinition) for chapter in self.chapters):
            raise ValueError("chapters must contain only ChapterDefinition values")
        if not isinstance(self.warnings, tuple):
            _raise_invalid_type("warnings must be a tuple")
        if not all(isinstance(warning, ProjectWarning) for warning in self.warnings):
            raise ValueError("warnings must contain only ProjectWarning values")
        _require_bool(self.analysis_complete, "analysis_complete")
        self._validate_source_link_state()
        self._validate_completed_analysis()
        self._validate_image_asset_consistency()
        self._validate_chapters()
        self._validate_warning_locations()

    def _validate_source_link_state(self) -> None:
        has_path = self.source_path is not None
        has_fingerprint = self.source_fingerprint is not None
        if has_path != has_fingerprint:
            raise ValueError("source_path and source_fingerprint must be supplied together")
        if self.analysis_complete and not has_path:
            raise ValueError("a complete project requires source_path and source_fingerprint")

        if self.source_link_status is RelinkOutcome.MATCHED:
            if not has_path:
                return
            if (
                self.source_fingerprint is None
                or self.source_path != self.source_fingerprint.source_path
            ):
                raise ValueError(
                    "a matched source requires source_path to match its fingerprint path"
                )
        elif self.source_link_status is RelinkOutcome.MOVED_SAME_CONTENT:
            if not has_path:
                raise ValueError("a moved source requires source_path and source_fingerprint")
            if (
                self.source_fingerprint is None
                or self.source_path != self.source_fingerprint.source_path
            ):
                raise ValueError(
                    "a moved source requires source_path to match its fingerprint path"
                )
        elif self.source_link_status is RelinkOutcome.CHANGED_REQUIRES_REANALYSIS:
            if not has_path:
                raise ValueError(
                    "a changed source requires the candidate path and analyzed fingerprint"
                )
        elif self.source_link_status is RelinkOutcome.MISSING:
            # A missing relink keeps the last analyzed path and fingerprint when
            # available; a new empty draft has neither value.
            if has_path:
                assert self.source_fingerprint is not None
                if self.source_path != self.source_fingerprint.source_path:
                    raise ValueError("a missing source must retain the analyzed fingerprint path")

    def _validate_completed_analysis(self) -> None:
        """Require analyzed pages and usable content for complete snapshots."""

        if not self.analysis_complete:
            return
        if not self.page_analyses:
            raise ValueError("a complete project requires at least one analyzed page")
        for page in self.page_analyses:
            if page.effective_classification is PageClassification.TEXT and not page.text_blocks:
                raise ValueError(
                    f"complete TEXT page {page.page_index} requires at least one text block"
                )

    def _validate_image_asset_consistency(self) -> None:
        mime_by_asset: dict[str, str] = {}
        for page in self.page_analyses:
            for image in page.image_blocks:
                previous_mime = mime_by_asset.setdefault(image.asset_id, image.mime_type)
                if previous_mime != image.mime_type:
                    raise ValueError(
                        "an asset_id must use one consistent image MIME type across the project"
                    )

        cover_asset_id = self.metadata.cover_asset_id
        if cover_asset_id is None:
            return
        # A selected cover can be a page image, or a standalone custom/default
        # asset that is intentionally not part of any page body.  Page image
        # blocks already enforce image/*; the asset-reader closure validates the
        # standalone asset's concrete JPEG/PNG MIME type and payload.
        if cover_asset_id in mime_by_asset and not mime_by_asset[cover_asset_id].startswith(
            "image/"
        ):
            raise ValueError("cover_asset_id must reference an image asset")

    def _validate_chapters(self) -> None:
        if not self.chapters:
            return
        if self.page_count == 0:
            raise ValueError("chapters require at least one analyzed page")

        chapter_ids = [
            chapter.chapter_id for chapter in self.chapters if chapter.chapter_id is not None
        ]
        if len(chapter_ids) != len(set(chapter_ids)):
            raise ValueError("chapter_id values must be unique")

        previous: ChapterDefinition | None = None
        for index, chapter in enumerate(self.chapters):
            if chapter.end_page_index >= self.page_count:
                raise ValueError(f"chapter {index} is outside the analyzed page range")
            if previous is not None:
                if chapter.start_page_index <= previous.end_page_index:
                    raise ValueError("chapters must be ordered and non-overlapping")
                if chapter.level > previous.level + 1:
                    raise ValueError("chapter levels must not jump by more than one")
            elif chapter.level != 1:
                raise ValueError("the first chapter level must be 1")
            previous = chapter

    def _validate_warning_locations(self) -> None:
        for warning in self.warnings:
            page_index = warning.page_index
            if page_index is None:
                continue
            if page_index >= self.page_count:
                raise ValueError("project warning page_index must refer to an analyzed page")
            if warning.block_id is not None:
                page = self.page_analyses[page_index]
                block_ids = {block.block_id for block in page.content_blocks}
                if warning.block_id not in block_ids:
                    raise ValueError("project warning block_id must refer to its page block")

    @property
    def page_count(self) -> int:
        return len(self.page_analyses)

    @property
    def cover_asset_id(self) -> str | None:
        return self.metadata.cover_asset_id

    def with_cover_asset(self, value: str | None) -> ConversionProject:
        """Return a validated snapshot with a replacement cover reference."""

        replacement_metadata = replace(self.metadata, cover_asset_id=value)
        return replace(self, metadata=replacement_metadata)

    @property
    def can_export(self) -> bool:
        """Whether this snapshot has complete analysis and a usable source link."""

        return (
            self.analysis_complete
            and bool(self.page_analyses)
            and self.source_link_status in (RelinkOutcome.MATCHED, RelinkOutcome.MOVED_SAME_CONTENT)
            and self.source_path is not None
            and self.source_fingerprint is not None
            and self.source_path == self.source_fingerprint.source_path
        )

    @property
    def asset_ids(self) -> tuple[str, ...]:
        """Return all referenced page and cover assets in stable order."""

        identifiers: list[str] = []
        for page in self.page_analyses:
            identifiers.extend(page.asset_ids)
        if self.cover_asset_id is not None:
            identifiers.append(self.cover_asset_id)
        return tuple(dict.fromkeys(identifiers))

    def relink(self, candidate: SourceFingerprint | None) -> SourceRelinkResult:
        """Apply the source transition matrix after fingerprint comparison.

        Removing a candidate always produces ``MISSING``.  Projects that have
        been analyzed retain the analyzed fingerprint and its original path;
        empty drafts retain neither.  A changed candidate keeps only its path
        so a later removal cannot combine that path with a stale fingerprint.
        """

        transition = self._source_link_transition(candidate)
        self._set_source_state(
            transition.source_path,
            transition.source_fingerprint,
            transition.result.outcome,
        )
        return transition.result

    def _source_link_transition(self, candidate: SourceFingerprint | None) -> _SourceLinkTransition:
        analyzed_fingerprint = self.source_fingerprint
        if analyzed_fingerprint is None:
            if candidate is None:
                result = SourceRelinkResult(RelinkOutcome.MISSING)
                return _SourceLinkTransition(result, None, None)
            result = SourceRelinkResult(RelinkOutcome.MATCHED, candidate)
            return _SourceLinkTransition(result, candidate.source_path, candidate)

        result = compare_source_fingerprint(analyzed_fingerprint, candidate)
        if candidate is None:
            return _SourceLinkTransition(
                result,
                analyzed_fingerprint.source_path,
                analyzed_fingerprint,
            )
        if result.outcome is RelinkOutcome.CHANGED_REQUIRES_REANALYSIS:
            return _SourceLinkTransition(result, candidate.source_path, analyzed_fingerprint)
        return _SourceLinkTransition(result, candidate.source_path, candidate)

    def _set_source_state(
        self,
        source_path: str | None,
        source_fingerprint: SourceFingerprint | None,
        source_link_status: RelinkOutcome,
    ) -> None:
        previous_state = (
            self.source_path,
            self.source_fingerprint,
            self.source_link_status,
        )
        object.__setattr__(self, "source_path", source_path)
        object.__setattr__(self, "source_fingerprint", source_fingerprint)
        object.__setattr__(self, "source_link_status", source_link_status)
        try:
            self._validate_snapshot()
        except (TypeError, ValueError):
            object.__setattr__(self, "source_path", previous_state[0])
            object.__setattr__(self, "source_fingerprint", previous_state[1])
            object.__setattr__(self, "source_link_status", previous_state[2])
            raise

    def replace(self, **changes: Any) -> ConversionProject:
        """Return a validated project snapshot with selected fields replaced."""

        return replace(self, **changes)

    def export_sections(self) -> tuple[ExportSection, ...]:
        """Resolve chapters and permitted gaps into deterministic EPUB sections."""

        if self.page_count == 0:
            return ()
        if not self.chapters:
            return (ExportSection("Untitled", 0, self.page_count - 1, automatic=True),)

        sections: list[ExportSection] = []
        next_page = 0
        for chapter in self.chapters:
            if next_page < chapter.start_page_index:
                sections.append(
                    ExportSection(
                        "Untitled",
                        next_page,
                        chapter.start_page_index - 1,
                        automatic=True,
                    )
                )
            sections.append(
                ExportSection(
                    chapter.title,
                    chapter.start_page_index,
                    chapter.end_page_index,
                    level=chapter.level,
                    chapter_id=chapter.chapter_id,
                )
            )
            next_page = chapter.end_page_index + 1
        if next_page < self.page_count:
            sections.append(
                ExportSection(
                    "Untitled",
                    next_page,
                    self.page_count - 1,
                    automatic=True,
                )
            )
        return tuple(sections)


class ProgressStage(StrEnum):
    """The operation currently represented by a progress update."""

    ANALYSIS = "analysis"
    EXPORT = "export"
    VALIDATION = "validation"


@dataclass(frozen=True, slots=True)
class ProgressUpdate:
    """A unit-based progress event suitable for a Qt signal or worker callback."""

    stage: ProgressStage
    completed: int
    total: int
    message: str = ""
    current_page_index: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.stage, ProgressStage):
            _raise_invalid_type("stage must be a ProgressStage")
        _require_non_negative_integer(self.completed, "completed")
        _require_non_negative_integer(self.total, "total")
        if self.completed > self.total:
            raise ValueError("completed must not exceed total")
        if not isinstance(self.message, str):
            _raise_invalid_type("message must be a string")
        if self.current_page_index is not None:
            _require_non_negative_integer(self.current_page_index, "current_page_index")

    @property
    def fraction(self) -> float | None:
        if self.total == 0:
            return None
        return self.completed / self.total


@dataclass(frozen=True, slots=True)
class AnalysisOptions:
    """Bounded policy knobs for PDF analysis."""

    render_dpi: int = 150
    detect_cropped_images: bool = True
    include_images: bool = True
    minimum_text_characters: int = 1
    minimum_image_area_ratio: float = 0.01
    max_image_width: int = DEFAULT_MAX_IMAGE_WIDTH
    max_image_height: int = DEFAULT_MAX_IMAGE_HEIGHT
    max_image_pixels: int = DEFAULT_MAX_IMAGE_PIXELS

    def __post_init__(self) -> None:
        if (
            type(self.render_dpi) is not int
            or not MIN_RENDER_DPI <= self.render_dpi <= MAX_RENDER_DPI
        ):
            raise ValueError(
                f"render_dpi must be an integer from {MIN_RENDER_DPI} to {MAX_RENDER_DPI}"
            )
        _require_bool(self.detect_cropped_images, "detect_cropped_images")
        _require_bool(self.include_images, "include_images")
        _require_non_negative_integer(self.minimum_text_characters, "minimum_text_characters")
        if isinstance(self.minimum_image_area_ratio, bool) or not isinstance(
            self.minimum_image_area_ratio, (int, float)
        ):
            _raise_invalid_type("minimum_image_area_ratio must be a finite number")
        if (
            not isfinite(float(self.minimum_image_area_ratio))
            or not 0 <= float(self.minimum_image_area_ratio) <= 1
        ):
            raise ValueError("minimum_image_area_ratio must be between 0 and 1")
        if (
            type(self.max_image_width) is not int
            or not 1 <= self.max_image_width <= MAX_IMAGE_WIDTH
        ):
            raise ValueError(f"max_image_width must be an integer from 1 to {MAX_IMAGE_WIDTH}")
        if (
            type(self.max_image_height) is not int
            or not 1 <= self.max_image_height <= MAX_IMAGE_HEIGHT
        ):
            raise ValueError(f"max_image_height must be an integer from 1 to {MAX_IMAGE_HEIGHT}")
        if (
            type(self.max_image_pixels) is not int
            or not 1 <= self.max_image_pixels <= MAX_IMAGE_PIXELS
        ):
            raise ValueError(f"max_image_pixels must be an integer from 1 to {MAX_IMAGE_PIXELS}")


@dataclass(frozen=True, slots=True)
class ExportOptions:
    """Policy knobs for EPUB 3.0 generation and validation."""

    output_path: str
    epub_version: str = "3.0"
    validate_epub: bool = True
    image_quality: int = 90

    def __post_init__(self) -> None:
        _require_non_empty_string(self.output_path, "output_path")
        if self.epub_version != "3.0":
            raise ValueError("epub_version must be exactly '3.0'")
        _require_bool(self.validate_epub, "validate_epub")
        if type(self.image_quality) is not int or not 1 <= self.image_quality <= 100:
            raise ValueError("image_quality must be an integer from 1 to 100")


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    """A stable, actionable EPUB validator finding."""

    code: str
    message: str
    path: str | None = None

    def __post_init__(self) -> None:
        _require_identifier(self.code, "code")
        _require_non_empty_string(self.message, "message")
        _validate_optional_string(self.path, "path")

    def format(self) -> str:
        if self.path is None:
            return f"{self.code}: {self.message}"
        return f"{self.code} ({self.path}): {self.message}"


@dataclass(frozen=True, slots=True)
class AnalysisResult:
    """Strict outcome matrix for an analysis worker.

    Completed results contain only a complete project.  Cancelled results may
    carry an incomplete draft, while failed results never carry a project.
    """

    status: OperationStatus
    project: ConversionProject | None = None
    warnings: Sequence[ProjectWarning] = field(default_factory=tuple)
    error_message: str | None = None
    error_code: OperationErrorCode | None = None

    def __post_init__(self) -> None:
        _validate_result_status(self.status)
        warnings = _immutable_tuple(self.warnings, "warnings")
        object.__setattr__(self, "warnings", warnings)
        if not all(isinstance(warning, ProjectWarning) for warning in warnings):
            raise ValueError("warnings must contain only ProjectWarning values")
        if self.project is not None and not isinstance(self.project, ConversionProject):
            raise ValueError("project must be a ConversionProject or None")
        _validate_optional_string(self.error_message, "error_message")
        _validate_optional_error_code(self.error_code)

        if self.status is OperationStatus.COMPLETED:
            if self.project is None or not self.project.analysis_complete:
                raise ValueError("a completed analysis must include a complete project")
            if self.project.page_count == 0:
                raise ValueError("a completed analysis requires at least one analyzed page")
            if not self.project.can_export:
                raise ValueError("a completed analysis requires a resolved source")
            if self.error_message is not None or self.error_code is not None:
                raise ValueError("a completed analysis cannot include an error")
        elif self.status is OperationStatus.CANCELLED:
            if self.project is not None and self.project.analysis_complete:
                raise ValueError("a cancelled analysis may include only an incomplete project")
            if self.error_message is not None:
                raise ValueError("a cancelled analysis cannot include an error message")
            if self.error_code is not OperationErrorCode.CANCELLED:
                raise ValueError("a cancelled analysis must use the cancelled error code")
        else:
            if self.project is not None:
                raise ValueError("a failed analysis must not include a project")
            if self.error_code is None or self.error_code is OperationErrorCode.CANCELLED:
                raise ValueError("a failed analysis must include a non-cancelled error code")
            if self.error_message is None:
                raise ValueError("a failed analysis must include an error_message")

    @property
    def succeeded(self) -> bool:
        return self.status is OperationStatus.COMPLETED

    @property
    def cancelled(self) -> bool:
        return self.status is OperationStatus.CANCELLED

    @property
    def failed(self) -> bool:
        return self.status is OperationStatus.FAILED


@dataclass(frozen=True, slots=True)
class ExportResult:
    """Strict outcome matrix for a temporary-archive EPUB export."""

    status: OperationStatus
    output_path: str | None = None
    warnings: Sequence[ProjectWarning] = field(default_factory=tuple)
    validation_errors: Sequence[ValidationIssue] = field(default_factory=tuple)
    error_message: str | None = None
    error_code: OperationErrorCode | None = None
    output_committed: bool = False

    def __post_init__(self) -> None:
        _validate_result_status(self.status)
        _validate_optional_string(self.output_path, "output_path")
        warnings = _immutable_tuple(self.warnings, "warnings")
        object.__setattr__(self, "warnings", warnings)
        if not all(isinstance(warning, ProjectWarning) for warning in warnings):
            raise ValueError("warnings must contain only ProjectWarning values")
        validation_errors = _immutable_tuple(self.validation_errors, "validation_errors")
        object.__setattr__(self, "validation_errors", validation_errors)
        if not all(isinstance(error, ValidationIssue) for error in validation_errors):
            raise ValueError("validation_errors must contain only ValidationIssue values")
        _validate_optional_string(self.error_message, "error_message")
        _validate_optional_error_code(self.error_code)
        _require_bool(self.output_committed, "output_committed")

        if self.status is OperationStatus.COMPLETED:
            if self.output_path is None or not self.output_committed:
                raise ValueError("a completed export must include a committed output_path")
            if (
                self.validation_errors
                or self.error_message is not None
                or self.error_code is not None
            ):
                raise ValueError("a completed export cannot include errors")
        elif self.status is OperationStatus.CANCELLED:
            if self.output_path is not None or self.output_committed:
                raise ValueError("a cancelled export must not commit or report an output")
            if self.validation_errors or self.error_message is not None:
                raise ValueError("a cancelled export cannot include export errors")
            if self.error_code is not OperationErrorCode.CANCELLED:
                raise ValueError("a cancelled export must use the cancelled error code")
        else:
            if self.output_path is not None or self.output_committed:
                raise ValueError("a failed export must not replace or report an output")
            if self.error_code is None or self.error_code is OperationErrorCode.CANCELLED:
                raise ValueError("a failed export must include a non-cancelled error code")
            if self.error_message is None:
                raise ValueError("a failed export must include an error_message")
            if (
                self.validation_errors
                and self.error_code is not OperationErrorCode.VALIDATION_FAILED
            ):
                raise ValueError("validation_errors require the validation_failed error code")
            if (
                self.error_code is OperationErrorCode.VALIDATION_FAILED
                and not self.validation_errors
            ):
                raise ValueError("validation_failed exports must include validation_errors")

    @property
    def succeeded(self) -> bool:
        return self.status is OperationStatus.COMPLETED

    @property
    def cancelled(self) -> bool:
        return self.status is OperationStatus.CANCELLED

    @property
    def failed(self) -> bool:
        return self.status is OperationStatus.FAILED


def _validate_result_status(status: OperationStatus) -> None:
    if not isinstance(status, OperationStatus):
        _raise_invalid_type("status must be an OperationStatus")


def _validate_optional_error_code(error_code: OperationErrorCode | None) -> None:
    if error_code is not None and not isinstance(error_code, OperationErrorCode):
        raise ValueError("error_code must be an OperationErrorCode or None")
