"""Positioned PDF text normalization and document-wide text heuristics."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, replace
from math import ceil, isfinite
from statistics import median as statistics_median
from typing import Any

from ..domain.models import BoundingBox, TextBlockKind

# Classification constants are intentionally named and documented so changes
# to the detector policy are reviewable instead of hidden in conditionals.
MIN_TEXT_VOLUME_RATIO = 0.005
"""Minimum union-of-line-boxes/page-area ratio for usable positioned text."""

MIN_IMAGE_COVERAGE_RATIO = 0.02
"""Minimum embedded-image union/page-area ratio for an image signal."""

AMBIGUOUS_TEXT_IMAGE_OVERLAP_RATIO = 0.20
"""Text-area fraction covered by an image that makes the page ambiguous."""

FULL_PAGE_IMAGE_COVERAGE_RATIO = 0.90
"""Coverage at which an image is treated as a page-like background."""

HEADING_SIZE_RATIO = 1.20
"""Minimum heading/body font-size ratio for a size-based heading candidate."""

PARAGRAPH_GAP_RATIO = 1.55
"""Line-height multiple above which adjacent lines start a new paragraph."""

CROSS_PAGE_CONTINUATION_MARKER = "↪"
"""Visible marker prefixed to a paragraph continued from the previous page."""

_COMMON_HEADING_LABELS = re.compile(
    r"^(?:chapter|part|section|book|volume|prologue|epilogue|appendix|"
    r"preface|introduction|contents|dedication)\b",
    flags=re.IGNORECASE,
)
_PAGE_NUMBER_PATTERN = re.compile(
    r"^[\s\W]*(?:page\s*)?\d+(?:\s*(?:of|/)\s*\d+)?[\s\W]*$",
    flags=re.IGNORECASE,
)
_NON_WORD = re.compile(r"[^\w]+", flags=re.UNICODE)
_TERMINAL_PUNCTUATION = ".!?;:。！？；：…"


@dataclass(frozen=True, slots=True)
class TextLine:
    """One positioned line normalized from pdfplumber output."""

    text: str
    left: float
    top: float
    right: float
    bottom: float
    font_size: float
    font_name: str = ""

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise ValueError("text line must contain non-whitespace text")
        if self.right <= self.left or self.bottom <= self.top:
            raise ValueError("text line bounds must be non-empty")
        if not isfinite(self.font_size) or self.font_size < 0:
            raise ValueError("font_size must be finite and non-negative")

    @property
    def bounds(self) -> BoundingBox:
        return BoundingBox(self.left, self.top, self.right, self.bottom)

    @property
    def height(self) -> float:
        return self.bottom - self.top

    @property
    def character_count(self) -> int:
        return len(self.text)


@dataclass(frozen=True, slots=True)
class TextDraft:
    """A text block candidate before page reading-order assignment."""

    text: str
    bounds: BoundingBox
    top: float
    left: float
    kind: TextBlockKind

    def with_text(self, text: str) -> TextDraft:
        return replace(self, text=text)


def extract_positioned_lines(page: Any) -> tuple[TextLine, ...]:
    """Extract Unicode-preserving positioned lines from one pdfplumber page.

    ``extract_words`` is preferred because it handles ligatures and reading
    order.  Character grouping is a fallback for synthetic or unusual PDFs;
    plain ``extract_text`` is the final fallback and receives page-sized
    bounds rather than fabricated glyph positions.
    """

    words: list[dict[str, Any]] = []
    try:
        extracted = page.extract_words(
            use_text_flow=False,
            keep_blank_chars=False,
            extra_attrs=["size", "fontname"],
        )
        words = [word for word in extracted if isinstance(word, dict)]
    except Exception as error:  # noqa: BLE001 - third-party extraction boundary
        del error
        try:
            extracted = page.extract_words(use_text_flow=False, keep_blank_chars=False)
            words = [word for word in extracted if isinstance(word, dict)]
        except Exception as error:  # noqa: BLE001 - third-party extraction boundary
            del error
            words = []

    if words:
        grouped = _group_words(words)
        if grouped:
            return grouped

    chars = _get_chars(page)
    if chars:
        grouped_chars = _group_chars(chars)
        if grouped_chars:
            return grouped_chars

    try:
        raw_text = page.extract_text() or ""
    except Exception as error:  # noqa: BLE001 - third-party extraction boundary
        del error
        raw_text = ""
    page_width = _finite_float(getattr(page, "width", 1.0), 1.0)
    page_height = _finite_float(getattr(page, "height", 1.0), 1.0)
    if raw_text.strip() and page_width > 0 and page_height > 0:
        return tuple(
            TextLine(
                text=normalize_text(line),
                left=0.0,
                top=min(index * 12.0, max(page_height - 1.0, 0.0)),
                right=page_width,
                bottom=min(index * 12.0 + 10.0, page_height),
                font_size=0.0,
            )
            for index, line in enumerate(raw_text.splitlines())
            if line.strip()
        )
    return ()


def extract_image_regions(
    page: Any, page_width: float, page_height: float
) -> tuple[BoundingBox, ...]:
    """Return clipped, non-empty embedded-image rectangles in page coordinates."""

    regions: list[BoundingBox] = []
    try:
        images = page.images
    except Exception as error:  # noqa: BLE001 - third-party extraction boundary
        del error
        return ()

    for image in images:
        if not isinstance(image, dict):
            continue
        left = _finite_float(image.get("x0"), 0.0)
        right = _finite_float(image.get("x1"), 0.0)
        top = _finite_float(image.get("top"), 0.0)
        bottom = _finite_float(image.get("bottom"), 0.0)
        left = max(0.0, min(left, page_width))
        right = max(0.0, min(right, page_width))
        top = max(0.0, min(top, page_height))
        bottom = max(0.0, min(bottom, page_height))
        if right > left and bottom > top:
            regions.append(BoundingBox(left, top, right, bottom))
    return tuple(regions)


def identify_margin_lines(
    pages: Sequence[tuple[float, float, Sequence[TextLine]]],
) -> dict[tuple[int, int], str]:
    """Find repeated headers, footers, and page-number lines document-wide.

    A line is eligible only in the outer 12 percent of a page.  Repeated
    signatures must occur on at least half of a multi-page document and on at
    least two pages. Conventional page numbers are detected separately so
    numeric content in otherwise valid prose remains significant.
    """

    if len(pages) < 2:
        return {}

    candidates: list[tuple[int, int, str, str]] = []
    for page_index, (page_width, page_height, lines) in enumerate(pages):
        del page_width
        for line_index, line in enumerate(lines):
            if not _is_margin_line(line, page_height):
                continue
            signature = line_signature(line.text)
            if signature:
                location = "header" if line.top <= page_height * 0.12 else "footer"
                candidates.append((page_index, line_index, signature, location))

    occurrences: dict[str, set[int]] = {}
    for page_index, _, signature, _ in candidates:
        occurrences.setdefault(signature, set()).add(page_index)

    minimum_pages = max(2, ceil(len(pages) * 0.5))
    removals: dict[tuple[int, int], str] = {}
    for page_index, line_index, signature, location in candidates:
        text = pages[page_index][2][line_index].text
        if is_page_number_line(text):
            removals[(page_index, line_index)] = "page_number_removed"
        elif len(occurrences.get(signature, ())) >= minimum_pages:
            removals[(page_index, line_index)] = f"repeated_{location}"
    return removals


def line_signature(text: str) -> str:
    """Normalize a margin line while preserving Unicode word characters."""

    normalized = normalize_text(text).casefold()
    normalized = _NON_WORD.sub(" ", normalized)
    return " ".join(normalized.split())


def is_page_number_line(text: str) -> bool:
    """Return whether a short line is a conventional printed page number."""

    candidate = normalize_text(text)
    return len(candidate) <= 40 and _PAGE_NUMBER_PATTERN.fullmatch(candidate) is not None


def build_text_drafts(lines: Sequence[TextLine], page_height: float) -> tuple[TextDraft, ...]:
    """Classify heading lines and reconstruct the remaining lines into paragraphs."""

    if not lines:
        return ()
    heading_indices = detect_heading_indices(lines, page_height)
    drafts: list[TextDraft] = []
    body_lines: list[TextLine] = []

    def flush_body() -> None:
        if not body_lines:
            return
        drafts.append(_paragraph_draft(body_lines))
        body_lines.clear()

    for index, line in enumerate(lines):
        if index in heading_indices:
            flush_body()
            drafts.append(
                TextDraft(
                    text=line.text,
                    bounds=line.bounds,
                    top=line.top,
                    left=line.left,
                    kind=TextBlockKind.HEADING,
                )
            )
            continue

        if body_lines and _starts_new_paragraph(body_lines[-1], line, body_lines[0]):
            flush_body()
        body_lines.append(line)
    flush_body()
    return tuple(drafts)


def detect_heading_indices(lines: Sequence[TextLine], page_height: float) -> frozenset[int]:
    """Detect heading candidates from font size, position, spacing, and labels."""

    sizes = [line.font_size for line in lines if line.font_size > 0]
    body_size = statistics_median(sizes) if sizes else 0.0
    heights = [line.height for line in lines]
    typical_height = statistics_median(heights) if heights else 10.0
    heading_indices: set[int] = set()

    for index, line in enumerate(lines):
        text = line.text.strip()
        if len(text) > 180:
            continue
        common_label = _COMMON_HEADING_LABELS.match(text) is not None
        near_top = line.top <= page_height * 0.35
        size_signal = body_size > 0 and line.font_size >= body_size * HEADING_SIZE_RATIO
        all_caps_signal = (
            len(text) <= 100
            and any(character.isalpha() for character in text)
            and text == text.upper()
            and line.font_size >= body_size * 1.08
        )
        previous_gap = _gap(lines[index - 1], line) if index else typical_height
        next_gap = _gap(line, lines[index + 1]) if index + 1 < len(lines) else typical_height
        spacing_signal = max(previous_gap, next_gap) >= typical_height * 1.8

        if common_label or (near_top and (size_signal or (all_caps_signal and spacing_signal))):
            heading_indices.add(index)
    return frozenset(heading_indices)


def mark_cross_page_continuation(
    previous: Sequence[TextDraft], current: Sequence[TextDraft]
) -> tuple[tuple[TextDraft, ...], bool]:
    """Prefix a visible marker when a page begins a likely continued paragraph."""

    if not previous or not current:
        return tuple(current), False
    previous_last = previous[-1]
    current_first = current[0]
    if previous_last.kind is not TextBlockKind.PARAGRAPH:
        return tuple(current), False
    if current_first.kind is not TextBlockKind.PARAGRAPH:
        return tuple(current), False
    if not _looks_like_continuation(previous_last.text, current_first.text):
        return tuple(current), False

    marked = current_first.with_text(
        f"{CROSS_PAGE_CONTINUATION_MARKER} {current_first.text.lstrip()}"
    )
    return (marked, *current[1:]), True


def normalize_text(value: str) -> str:
    """Normalize line endings and Unicode composition without ASCII loss."""

    return unicodedata.normalize("NFC", value.replace("\r\n", "\n").replace("\r", "\n"))


def _group_words(words: Sequence[dict[str, Any]]) -> tuple[TextLine, ...]:
    ordered = sorted(
        (word for word in words if str(word.get("text", "")).strip()),
        key=lambda word: (
            _finite_float(word.get("top"), 0.0),
            _finite_float(word.get("x0"), 0.0),
        ),
    )
    groups: list[list[dict[str, Any]]] = []
    for word in ordered:
        top = _finite_float(word.get("top"), 0.0)
        size = _finite_float(word.get("size"), 0.0)
        tolerance = max(1.5, size * 0.35)
        if groups:
            previous_top = _finite_float(groups[-1][0].get("top"), top)
            previous_size = _finite_float(groups[-1][0].get("size"), size)
            tolerance = max(tolerance, previous_size * 0.35, 1.5)
            if abs(top - previous_top) <= tolerance:
                groups[-1].append(word)
                continue
        groups.append([word])

    lines: list[TextLine] = []
    for group in groups:
        group.sort(key=lambda word: _finite_float(word.get("x0"), 0.0))
        text_parts = [normalize_text(str(word.get("text", ""))) for word in group]
        text = " ".join(part.strip() for part in text_parts if part.strip()).strip()
        if not text:
            continue
        left = min(_finite_float(word.get("x0"), 0.0) for word in group)
        right = max(_finite_float(word.get("x1"), left + 1.0) for word in group)
        top = min(_finite_float(word.get("top"), 0.0) for word in group)
        bottom = max(_finite_float(word.get("bottom"), top + 1.0) for word in group)
        if right <= left:
            right = left + 1.0
        if bottom <= top:
            bottom = top + max(_finite_float(group[0].get("size"), 1.0), 1.0)
        font_size = max(_finite_float(word.get("size"), 0.0) for word in group)
        font_name = str(group[0].get("fontname", ""))
        lines.append(TextLine(text, left, top, right, bottom, font_size, font_name))
    return tuple(lines)


def _get_chars(page: Any) -> list[dict[str, Any]]:
    try:
        chars = page.chars
    except Exception as error:  # noqa: BLE001 - third-party extraction boundary
        del error
        return []
    return [char for char in chars if isinstance(char, dict) and str(char.get("text", ""))]


def _group_chars(chars: Sequence[dict[str, Any]]) -> tuple[TextLine, ...]:
    ordered = sorted(
        chars,
        key=lambda char: (
            _finite_float(char.get("top"), 0.0),
            _finite_float(char.get("x0"), 0.0),
        ),
    )
    groups: list[list[dict[str, Any]]] = []
    for char in ordered:
        top = _finite_float(char.get("top"), 0.0)
        size = _finite_float(char.get("size"), 0.0)
        tolerance = max(1.5, size * 0.35)
        if groups and abs(top - _finite_float(groups[-1][0].get("top"), top)) <= tolerance:
            groups[-1].append(char)
        else:
            groups.append([char])

    lines: list[TextLine] = []
    for group in groups:
        group.sort(key=lambda char: _finite_float(char.get("x0"), 0.0))
        text_parts: list[str] = []
        previous_right: float | None = None
        for char in group:
            text = normalize_text(str(char.get("text", "")))
            left = _finite_float(char.get("x0"), 0.0)
            if previous_right is not None and left - previous_right > max(
                _finite_float(char.get("size"), 1.0) * 0.35, 2.0
            ):
                text_parts.append(" ")
            text_parts.append(text)
            previous_right = _finite_float(char.get("x1"), left + 1.0)
        text = "".join(text_parts).strip()
        if not text:
            continue
        left = min(_finite_float(char.get("x0"), 0.0) for char in group)
        right = max(_finite_float(char.get("x1"), left + 1.0) for char in group)
        top = min(_finite_float(char.get("top"), 0.0) for char in group)
        bottom = max(_finite_float(char.get("bottom"), top + 1.0) for char in group)
        size = statistics_median([_finite_float(char.get("size"), 0.0) for char in group])
        lines.append(TextLine(text, left, top, right, bottom, size))
    return tuple(lines)


def _paragraph_draft(lines: Sequence[TextLine]) -> TextDraft:
    text = join_line_text([line.text for line in lines])
    bounds = BoundingBox(
        min(line.left for line in lines),
        min(line.top for line in lines),
        max(line.right for line in lines),
        max(line.bottom for line in lines),
    )
    return TextDraft(
        text, bounds, lines[0].top, min(line.left for line in lines), TextBlockKind.PARAGRAPH
    )


def join_line_text(lines: Sequence[str]) -> str:
    """Join lines with line-break dehyphenation and Unicode preservation."""

    if not lines:
        return ""
    result = normalize_text(lines[0]).strip()
    for line in lines[1:]:
        result = _join_fragments(result, normalize_text(line).strip())
    return result.strip()


def _join_fragments(previous: str, current: str) -> str:
    if not previous:
        return current
    if not current:
        return previous
    if previous.endswith("\u00ad"):
        return previous[:-1] + current
    if previous.endswith("-") and current[0].islower():
        return previous[:-1] + current
    if previous[-1] in '([{"“‘' or current[0] in '.,;:!?)]}"”’':
        return previous + current
    return f"{previous} {current}"


def _starts_new_paragraph(previous: TextLine, current: TextLine, first: TextLine) -> bool:
    gap = _gap(previous, current)
    typical_height = max(previous.height, current.height, 1.0)
    if gap > max(4.0, typical_height * PARAGRAPH_GAP_RATIO):
        return True
    indent_shift = abs(current.left - first.left)
    return gap > typical_height * 0.8 and indent_shift > max(8.0, current.font_size * 1.2)


def _looks_like_continuation(previous: str, current: str) -> bool:
    previous = previous.rstrip()
    current = current.lstrip()
    if not previous or not current:
        return False
    if previous.endswith(("-", "\u00ad")):
        return current[0].islower()
    if previous[-1] in _TERMINAL_PUNCTUATION:
        return False
    return current[0].islower() or current[0] in '([{"“‘'


def _is_margin_line(line: TextLine, page_height: float) -> bool:
    return line.top <= page_height * 0.12 or line.bottom >= page_height * 0.88


def _gap(previous: TextLine, current: TextLine) -> float:
    return max(0.0, current.top - previous.bottom)


def _finite_float(value: Any, default: float) -> float:
    try:
        candidate = float(value)
    except (TypeError, ValueError):
        return default
    return candidate if isfinite(candidate) else default
