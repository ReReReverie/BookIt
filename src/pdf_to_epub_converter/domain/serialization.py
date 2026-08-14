"""Strict, versioned JSON conversion for :class:`ConversionProject`.

The current v1 payload has an explicit field set at every object level.  A
reader migrates supported older payloads before constructing domain models,
rejects future/too-old versions, rejects non-finite JSON numbers, and reports
all malformed-input failures with a path-bearing
:class:`ProjectSerializationError`.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Mapping
from math import isfinite
from typing import Any

from .models import (
    BookMetadata,
    BoundingBox,
    ChapterDefinition,
    ContentBlock,
    ContentBlockType,
    ConversionProject,
    HeadingBlock,
    ImageBlock,
    PageAnalysis,
    PageBreakBlock,
    PageClassification,
    ParagraphBlock,
    ProjectWarning,
    RelinkOutcome,
    SourceFingerprint,
    TextBlock,
    TextBlockKind,
    WarningSeverity,
)

CURRENT_PROJECT_SCHEMA_VERSION = 1
MIN_SUPPORTED_PROJECT_SCHEMA_VERSION = 0


class ProjectSerializationError(ValueError):
    """Raised when a project payload is missing, malformed, or non-canonical."""


class UnsupportedProjectSchemaError(ProjectSerializationError):
    """Raised when a payload is too old or too new for the migration registry."""


Migration = Callable[[Mapping[str, Any]], Mapping[str, Any]]


def _error_with_path(path: str, message: object) -> ProjectSerializationError:
    """Create a serialization error whose message starts with ``path``."""

    detail = str(message).strip() or "invalid value"
    if detail == path or detail.startswith((f"{path}.", f"{path}[", f"{path}:", f"{path} ")):
        return ProjectSerializationError(detail)
    return ProjectSerializationError(f"{path}: {detail}")


def _error_has_path(error: ProjectSerializationError, path: str) -> bool:
    """Return whether an existing error message is already path-qualified."""

    message = str(error)
    return message == path or message.startswith((f"{path}.", f"{path}[", f"{path}:", f"{path} "))


def _mapping(value: object, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise _error_with_path(path, "must be an object")
    return value


def _ensure_keys(
    payload: Mapping[str, Any],
    *,
    required: set[str],
    allowed: set[str],
    path: str,
) -> None:
    for key in payload:
        if not isinstance(key, str):
            raise _error_with_path(path, "object keys must be strings")
    missing = sorted(required.difference(payload))
    if missing:
        raise _error_with_path(f"{path}.{missing[0]}", "is required")
    unknown = sorted((key for key in payload if key not in allowed), key=str)
    if unknown:
        raise _error_with_path(f"{path}.{unknown[0]}", "is an unknown key")


def _required(payload: Mapping[str, Any], key: str, path: str) -> Any:
    if key not in payload:
        raise _error_with_path(f"{path}.{key}", "is required")
    return payload[key]


def _string(value: object, path: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        suffix = "" if allow_empty else " and non-empty"
        raise _error_with_path(path, f"must be a string{suffix}")
    return value


def _optional_string(value: object, path: str) -> str | None:
    if value is None:
        return None
    return _string(value, path)


def _integer(value: object, path: str, *, allow_negative: bool = False) -> int:
    if type(value) is not int or (not allow_negative and value < 0):
        requirement = "an integer" if allow_negative else "a non-negative integer"
        raise _error_with_path(path, f"must be {requirement}")
    return value


def _optional_integer(value: object, path: str) -> int | None:
    if value is None:
        return None
    return _integer(value, path)


def _number(value: object, path: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _error_with_path(path, "must be a number")
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError) as error:
        raise _error_with_path(path, f"must be a finite number: {error}") from error
    if not isfinite(number):
        raise _error_with_path(path, "must be finite")
    return number


def _optional_number(value: object, path: str) -> float | None:
    if value is None:
        return None
    return _number(value, path)


def _boolean(value: object, path: str) -> bool:
    if type(value) is not bool:
        raise _error_with_path(path, "must be a boolean")
    return value


def _list(value: object, path: str) -> list[Any]:
    if type(value) is not list:
        raise _error_with_path(path, "must be an array")
    return value


def _enum_value(enum_value: object, enum_type: type[Any], path: str) -> Any:
    if not isinstance(enum_value, str):
        raise _error_with_path(path, "must be a string enum value")
    try:
        return enum_type(enum_value)
    except ValueError as error:
        allowed_values = ", ".join(member.value for member in enum_type)
        raise _error_with_path(
            path,
            f"has unsupported value {enum_value!r}; expected one of {allowed_values}",
        ) from error


def _construct[ConstructedT](path: str, constructor: Callable[[], ConstructedT]) -> ConstructedT:
    try:
        return constructor()
    except ProjectSerializationError:
        raise
    except Exception as error:
        raise _error_with_path(path, error) from error


def _box_to_dict(box: BoundingBox | None, path: str = "bounds") -> dict[str, float] | None:
    if box is None:
        return None
    return {
        "left": _number(box.left, f"{path}.left"),
        "top": _number(box.top, f"{path}.top"),
        "right": _number(box.right, f"{path}.right"),
        "bottom": _number(box.bottom, f"{path}.bottom"),
    }


def _box_from_dict(value: object, path: str) -> BoundingBox | None:
    if value is None:
        return None
    payload = _mapping(value, path)
    _ensure_keys(
        payload,
        required={"left", "top", "right", "bottom"},
        allowed={"left", "top", "right", "bottom"},
        path=path,
    )
    return _construct(
        path,
        lambda: BoundingBox(
            left=_number(_required(payload, "left", path), f"{path}.left"),
            top=_number(_required(payload, "top", path), f"{path}.top"),
            right=_number(_required(payload, "right", path), f"{path}.right"),
            bottom=_number(_required(payload, "bottom", path), f"{path}.bottom"),
        ),
    )


def _warning_to_dict(warning: ProjectWarning) -> dict[str, Any]:
    return {
        "code": warning.code,
        "message": warning.message,
        "page_index": warning.page_index,
        "severity": warning.severity.value,
        "block_id": warning.block_id,
    }


def _warning_from_dict(value: object, path: str) -> ProjectWarning:
    payload = _mapping(value, path)
    _ensure_keys(
        payload,
        required={"code", "message", "page_index", "severity", "block_id"},
        allowed={"code", "message", "page_index", "severity", "block_id"},
        path=path,
    )
    return _construct(
        path,
        lambda: ProjectWarning(
            code=_string(_required(payload, "code", path), f"{path}.code"),
            message=_string(_required(payload, "message", path), f"{path}.message"),
            page_index=_optional_integer(
                _required(payload, "page_index", path), f"{path}.page_index"
            ),
            severity=_enum_value(
                _required(payload, "severity", path), WarningSeverity, f"{path}.severity"
            ),
            block_id=_optional_string(_required(payload, "block_id", path), f"{path}.block_id"),
        ),
    )


def _metadata_to_dict(metadata: BookMetadata) -> dict[str, Any]:
    return {
        "title": metadata.title,
        "authors": list(metadata.authors),
        "language": metadata.language,
        "identifier": metadata.identifier,
        "publisher": metadata.publisher,
        "description": metadata.description,
        "subjects": list(metadata.subjects),
        "rights": metadata.rights,
        "published_date": metadata.published_date,
        "cover_asset_id": metadata.cover_asset_id,
    }


def _metadata_from_dict(value: object, path: str) -> BookMetadata:
    payload = _mapping(value, path)
    fields = {
        "title",
        "authors",
        "language",
        "identifier",
        "publisher",
        "description",
        "subjects",
        "rights",
        "published_date",
        "cover_asset_id",
    }
    _ensure_keys(payload, required=fields, allowed=fields, path=path)
    authors = _list(_required(payload, "authors", path), f"{path}.authors")
    subjects = _list(_required(payload, "subjects", path), f"{path}.subjects")
    return _construct(
        path,
        lambda: BookMetadata(
            title=_string(_required(payload, "title", path), f"{path}.title", allow_empty=True),
            authors=tuple(
                _string(author, f"{path}.authors[{index}]") for index, author in enumerate(authors)
            ),
            language=_string(_required(payload, "language", path), f"{path}.language"),
            identifier=_optional_string(
                _required(payload, "identifier", path), f"{path}.identifier"
            ),
            publisher=_optional_string(_required(payload, "publisher", path), f"{path}.publisher"),
            description=_optional_string(
                _required(payload, "description", path), f"{path}.description"
            ),
            subjects=tuple(
                _string(subject, f"{path}.subjects[{index}]")
                for index, subject in enumerate(subjects)
            ),
            rights=_optional_string(_required(payload, "rights", path), f"{path}.rights"),
            published_date=_optional_string(
                _required(payload, "published_date", path), f"{path}.published_date"
            ),
            cover_asset_id=_optional_string(
                _required(payload, "cover_asset_id", path), f"{path}.cover_asset_id"
            ),
        ),
    )


def _fingerprint_to_dict(fingerprint: SourceFingerprint | None) -> dict[str, Any] | None:
    if fingerprint is None:
        return None
    return {
        "source_path": fingerprint.source_path,
        "size_bytes": fingerprint.size_bytes,
        "modified_time_ns": fingerprint.modified_time_ns,
        "sha256": fingerprint.sha256,
    }


def _fingerprint_from_dict(value: object, path: str) -> SourceFingerprint | None:
    if value is None:
        return None
    payload = _mapping(value, path)
    fields = {"source_path", "size_bytes", "modified_time_ns", "sha256"}
    _ensure_keys(payload, required=fields, allowed=fields, path=path)
    return _construct(
        path,
        lambda: SourceFingerprint(
            source_path=_string(_required(payload, "source_path", path), f"{path}.source_path"),
            size_bytes=_integer(_required(payload, "size_bytes", path), f"{path}.size_bytes"),
            modified_time_ns=_integer(
                _required(payload, "modified_time_ns", path), f"{path}.modified_time_ns"
            ),
            sha256=_string(_required(payload, "sha256", path), f"{path}.sha256"),
        ),
    )


def _chapter_to_dict(chapter: ChapterDefinition) -> dict[str, Any]:
    return {
        "title": chapter.title,
        "start_page_index": chapter.start_page_index,
        "end_page_index": chapter.end_page_index,
        "chapter_id": chapter.chapter_id,
        "level": chapter.level,
    }


def _chapter_from_dict(value: object, path: str) -> ChapterDefinition:
    payload = _mapping(value, path)
    fields = {"title", "start_page_index", "end_page_index", "chapter_id", "level"}
    _ensure_keys(payload, required=fields, allowed=fields, path=path)
    return _construct(
        path,
        lambda: ChapterDefinition(
            title=_string(_required(payload, "title", path), f"{path}.title"),
            start_page_index=_integer(
                _required(payload, "start_page_index", path), f"{path}.start_page_index"
            ),
            end_page_index=_integer(
                _required(payload, "end_page_index", path), f"{path}.end_page_index"
            ),
            chapter_id=_optional_string(
                _required(payload, "chapter_id", path), f"{path}.chapter_id"
            ),
            level=_integer(_required(payload, "level", path), f"{path}.level"),
        ),
    )


def _block_to_dict(block: ContentBlock, path: str = "block") -> dict[str, Any]:
    if isinstance(block, TextBlock):
        return {
            "type": ContentBlockType.TEXT.value,
            "text": block.text,
            "kind": block.kind.value,
            "bounds": _box_to_dict(block.bounds, f"{path}.bounds"),
            "reading_order": block.reading_order,
            "block_id": block.block_id,
        }
    if isinstance(block, ImageBlock):
        return {
            "type": ContentBlockType.IMAGE.value,
            "asset_id": block.asset_id,
            "bounds": _box_to_dict(block.bounds, f"{path}.bounds"),
            "is_full_page": block.is_full_page,
            "mime_type": block.mime_type,
            "alt_text": block.alt_text,
            "reading_order": block.reading_order,
            "block_id": block.block_id,
        }
    if isinstance(block, PageBreakBlock):
        return {
            "type": ContentBlockType.PAGEBREAK.value,
            "reading_order": block.reading_order,
            "block_id": block.block_id,
        }
    raise _error_with_path(path, f"unsupported content block type: {type(block).__name__}")


def _block_from_dict(value: object, path: str) -> ContentBlock:
    payload = _mapping(value, path)
    block_type = _enum_value(_required(payload, "type", path), ContentBlockType, f"{path}.type")
    if block_type is ContentBlockType.TEXT:
        fields = {"type", "text", "kind", "bounds", "reading_order", "block_id"}
        _ensure_keys(payload, required=fields, allowed=fields, path=path)
        text = _string(_required(payload, "text", path), f"{path}.text")
        kind = _enum_value(_required(payload, "kind", path), TextBlockKind, f"{path}.kind")
        constructor = HeadingBlock if kind is TextBlockKind.HEADING else ParagraphBlock
        return _construct(
            path,
            lambda: constructor(
                text=text,
                bounds=_box_from_dict(_required(payload, "bounds", path), f"{path}.bounds"),
                reading_order=_integer(
                    _required(payload, "reading_order", path), f"{path}.reading_order"
                ),
                block_id=_optional_string(_required(payload, "block_id", path), f"{path}.block_id"),
            ),
        )
    if block_type is ContentBlockType.PAGEBREAK:
        fields = {"type", "reading_order", "block_id"}
        _ensure_keys(payload, required=fields, allowed=fields, path=path)
        return _construct(
            path,
            lambda: PageBreakBlock(
                reading_order=_integer(
                    _required(payload, "reading_order", path), f"{path}.reading_order"
                ),
                block_id=_optional_string(_required(payload, "block_id", path), f"{path}.block_id"),
            ),
        )

    fields = {
        "type",
        "asset_id",
        "bounds",
        "is_full_page",
        "mime_type",
        "alt_text",
        "reading_order",
        "block_id",
    }
    _ensure_keys(payload, required=fields, allowed=fields, path=path)
    return _construct(
        path,
        lambda: ImageBlock(
            asset_id=_string(_required(payload, "asset_id", path), f"{path}.asset_id"),
            bounds=_box_from_dict(_required(payload, "bounds", path), f"{path}.bounds"),
            is_full_page=_boolean(_required(payload, "is_full_page", path), f"{path}.is_full_page"),
            mime_type=_string(_required(payload, "mime_type", path), f"{path}.mime_type"),
            alt_text=_optional_string(_required(payload, "alt_text", path), f"{path}.alt_text"),
            reading_order=_integer(
                _required(payload, "reading_order", path), f"{path}.reading_order"
            ),
            block_id=_optional_string(_required(payload, "block_id", path), f"{path}.block_id"),
        ),
    )


def _page_to_dict(page: PageAnalysis, path: str = "page") -> dict[str, Any]:
    return {
        "page_index": page.page_index,
        "classification": page.classification.value,
        "classification_override": (
            page.classification_override.value if page.classification_override is not None else None
        ),
        "content_blocks": [
            _block_to_dict(block, f"{path}.content_blocks[{index}]")
            for index, block in enumerate(page.content_blocks)
        ],
        "warnings": [_warning_to_dict(warning) for warning in page.warnings],
        "page_width": (
            _number(page.page_width, f"{path}.page_width") if page.page_width is not None else None
        ),
        "page_height": (
            _number(page.page_height, f"{path}.page_height")
            if page.page_height is not None
            else None
        ),
        "has_text_layer": page.has_text_layer,
        "text_character_count": page.text_character_count,
    }


def _page_from_dict(value: object, path: str) -> PageAnalysis:
    payload = _mapping(value, path)
    fields = {
        "page_index",
        "classification",
        "classification_override",
        "content_blocks",
        "warnings",
        "page_width",
        "page_height",
        "has_text_layer",
        "text_character_count",
    }
    _ensure_keys(payload, required=fields, allowed=fields, path=path)
    blocks = _list(_required(payload, "content_blocks", path), f"{path}.content_blocks")
    warnings = _list(_required(payload, "warnings", path), f"{path}.warnings")
    classification = _enum_value(
        _required(payload, "classification", path), PageClassification, f"{path}.classification"
    )
    override_value = _required(payload, "classification_override", path)
    classification_override = None
    if override_value is not None:
        classification_override = _enum_value(
            override_value, PageClassification, f"{path}.classification_override"
        )
    return _construct(
        path,
        lambda: PageAnalysis(
            page_index=_integer(_required(payload, "page_index", path), f"{path}.page_index"),
            classification=classification,
            content_blocks=tuple(
                _block_from_dict(block, f"{path}.content_blocks[{index}]")
                for index, block in enumerate(blocks)
            ),
            classification_override=classification_override,
            warnings=tuple(
                _warning_from_dict(warning, f"{path}.warnings[{index}]")
                for index, warning in enumerate(warnings)
            ),
            page_width=_optional_number(
                _required(payload, "page_width", path), f"{path}.page_width"
            ),
            page_height=_optional_number(
                _required(payload, "page_height", path), f"{path}.page_height"
            ),
            has_text_layer=_boolean(
                _required(payload, "has_text_layer", path), f"{path}.has_text_layer"
            ),
            text_character_count=_integer(
                _required(payload, "text_character_count", path), f"{path}.text_character_count"
            ),
        ),
    )


def _project_to_dict(project: ConversionProject, path: str = "root.project") -> dict[str, Any]:
    return {
        "project_id": project.project_id,
        "source_path": project.source_path,
        "source_fingerprint": _fingerprint_to_dict(project.source_fingerprint),
        "source_link_status": project.source_link_status.value,
        "metadata": _metadata_to_dict(project.metadata),
        "page_analyses": [
            _page_to_dict(page, f"{path}.page_analyses[{index}]")
            for index, page in enumerate(project.page_analyses)
        ],
        "chapters": [_chapter_to_dict(chapter) for chapter in project.chapters],
        "warnings": [_warning_to_dict(warning) for warning in project.warnings],
        "analysis_complete": project.analysis_complete,
    }


def _project_from_dict(value: object, path: str) -> ConversionProject:
    payload = _mapping(value, path)
    fields = {
        "project_id",
        "source_path",
        "source_fingerprint",
        "source_link_status",
        "metadata",
        "page_analyses",
        "chapters",
        "warnings",
        "analysis_complete",
    }
    _ensure_keys(payload, required=fields, allowed=fields, path=path)
    pages = _list(_required(payload, "page_analyses", path), f"{path}.page_analyses")
    chapters = _list(_required(payload, "chapters", path), f"{path}.chapters")
    warnings = _list(_required(payload, "warnings", path), f"{path}.warnings")
    return _construct(
        path,
        lambda: ConversionProject(
            project_id=_string(_required(payload, "project_id", path), f"{path}.project_id"),
            source_path=_optional_string(
                _required(payload, "source_path", path), f"{path}.source_path"
            ),
            source_fingerprint=_fingerprint_from_dict(
                _required(payload, "source_fingerprint", path), f"{path}.source_fingerprint"
            ),
            source_link_status=_enum_value(
                _required(payload, "source_link_status", path),
                RelinkOutcome,
                f"{path}.source_link_status",
            ),
            metadata=_metadata_from_dict(_required(payload, "metadata", path), f"{path}.metadata"),
            page_analyses=tuple(
                _page_from_dict(page, f"{path}.page_analyses[{index}]")
                for index, page in enumerate(pages)
            ),
            chapters=tuple(
                _chapter_from_dict(chapter, f"{path}.chapters[{index}]")
                for index, chapter in enumerate(chapters)
            ),
            warnings=tuple(
                _warning_from_dict(warning, f"{path}.warnings[{index}]")
                for index, warning in enumerate(warnings)
            ),
            analysis_complete=_boolean(
                _required(payload, "analysis_complete", path), f"{path}.analysis_complete"
            ),
        ),
    )


_ROOT_FIELDS = {"schema_version", "project"}


def _normalize_legacy_zero_page_completion(project: dict[str, Any]) -> None:
    """Convert a v0 zero-page completion into a safe recovery draft.

    Provisional v0 snapshots could mark analysis complete without retaining any
    pages.  Schema v1 has no legacy-completion state, so preserving that flag
    would let unusable data pass save and export guards.  Clearing only the
    completion flag retains all legacy data while making the migrated project
    explicitly incomplete and non-exportable.
    """

    pages = project.get("page_analyses")
    if project.get("analysis_complete") is True and isinstance(pages, list) and not pages:
        project["analysis_complete"] = False


def _migrate_v0_to_v1(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """Migrate the provisional v0 shape to strict v1 fields.

    v0 was never a public persistence format, but a few development snapshots
    used omitted defaults and unresolved chapter ends.  Defaults are applied
    only here; the resulting v1 payload is still validated strictly.
    """

    root = copy.deepcopy(dict(payload))
    if root.get("schema_version") == 1:
        return root
    project_value = root.get("project")
    if not isinstance(project_value, Mapping):
        return root
    project = dict(project_value)
    project.setdefault("source_path", None)
    project.setdefault("source_fingerprint", None)
    project.setdefault("source_link_status", RelinkOutcome.MATCHED.value)
    project.setdefault("metadata", {})
    project.setdefault("page_analyses", [])
    project.setdefault("chapters", [])
    project.setdefault("warnings", [])
    project.setdefault("analysis_complete", False)
    _normalize_legacy_zero_page_completion(project)

    metadata_value = project.get("metadata")
    if isinstance(metadata_value, Mapping):
        metadata = dict(metadata_value)
        metadata.setdefault("title", "")
        metadata.setdefault("authors", [])
        metadata.setdefault("language", "en")
        metadata.setdefault("identifier", None)
        metadata.setdefault("publisher", None)
        metadata.setdefault("description", None)
        metadata.setdefault("subjects", [])
        metadata.setdefault("rights", None)
        metadata.setdefault("published_date", None)
        metadata.setdefault("cover_asset_id", None)
        project["metadata"] = metadata

    pages_value = project.get("page_analyses")
    if isinstance(pages_value, list):
        migrated_pages: list[Any] = []
        for page_value in pages_value:
            if not isinstance(page_value, Mapping):
                migrated_pages.append(page_value)
                continue
            page = dict(page_value)
            page.setdefault("classification_override", None)
            page.setdefault("content_blocks", [])
            page.setdefault("warnings", [])
            page.setdefault("page_width", None)
            page.setdefault("page_height", None)
            page.setdefault("has_text_layer", True)
            page.setdefault("text_character_count", 0)
            blocks_value = page.get("content_blocks")
            if isinstance(blocks_value, list):
                migrated_blocks: list[Any] = []
                for block_value in blocks_value:
                    if not isinstance(block_value, Mapping):
                        migrated_blocks.append(block_value)
                        continue
                    block = dict(block_value)
                    block_type = block.get("type")
                    block.setdefault("reading_order", 0)
                    block.setdefault("block_id", None)
                    if block_type == ContentBlockType.TEXT.value:
                        block.setdefault("kind", TextBlockKind.PARAGRAPH.value)
                        block.setdefault("bounds", None)
                    elif block_type == ContentBlockType.IMAGE.value:
                        block.setdefault("bounds", None)
                        block.setdefault("is_full_page", False)
                        block.setdefault("mime_type", "image/jpeg")
                        block.setdefault("alt_text", None)
                    migrated_blocks.append(block)
                page["content_blocks"] = migrated_blocks
            warnings_value = page.get("warnings")
            if isinstance(warnings_value, list):
                page["warnings"] = [
                    (
                        {
                            **warning,
                            "page_index": warning.get("page_index"),
                            "severity": warning.get("severity", WarningSeverity.WARNING.value),
                            "block_id": warning.get("block_id"),
                        }
                        if isinstance(warning, Mapping)
                        else warning
                    )
                    for warning in warnings_value
                ]
            migrated_pages.append(page)
        project["page_analyses"] = migrated_pages

    chapters_value = project.get("chapters")
    if isinstance(chapters_value, list):
        page_count = len(pages_value) if isinstance(pages_value, list) else 0
        migrated_chapters: list[Any] = []
        for index, chapter_value in enumerate(chapters_value):
            if not isinstance(chapter_value, Mapping):
                migrated_chapters.append(chapter_value)
                continue
            chapter = dict(chapter_value)
            chapter.setdefault("chapter_id", None)
            chapter.setdefault("level", 1)
            end_page_index = chapter.get("end_page_index")
            if end_page_index is None:
                next_start = None
                if index + 1 < len(chapters_value):
                    next_chapter = chapters_value[index + 1]
                    if isinstance(next_chapter, Mapping):
                        next_start = next_chapter.get("start_page_index")
                if isinstance(next_start, int):
                    chapter["end_page_index"] = next_start - 1
                elif page_count:
                    chapter["end_page_index"] = page_count - 1
            migrated_chapters.append(chapter)
        project["chapters"] = migrated_chapters

    root["schema_version"] = 1
    root["project"] = project
    return root


PROJECT_MIGRATIONS: dict[int, Migration] = {0: _migrate_v0_to_v1}


def register_project_migration(from_version: int, migration: Migration) -> None:
    """Register a migration that will be checked as ``from_version`` to next."""

    if type(from_version) is not int or from_version < MIN_SUPPORTED_PROJECT_SCHEMA_VERSION:
        raise ValueError("from_version must be a supported non-negative schema version")
    if from_version >= CURRENT_PROJECT_SCHEMA_VERSION:
        raise ValueError("a migration must target a newer schema version")
    if not callable(migration):
        raise TypeError("migration must be callable")
    PROJECT_MIGRATIONS[from_version] = migration


def _migrate_to_current(root: Mapping[str, Any]) -> Mapping[str, Any]:
    current = copy.deepcopy(dict(root))
    version = _integer(
        _required(current, "schema_version", "root"),
        "root.schema_version",
        allow_negative=True,
    )
    if version > CURRENT_PROJECT_SCHEMA_VERSION:
        raise UnsupportedProjectSchemaError(
            "root.schema_version: Unsupported future project schema version "
            f"{version}; current version is {CURRENT_PROJECT_SCHEMA_VERSION}"
        )
    if version < MIN_SUPPORTED_PROJECT_SCHEMA_VERSION:
        raise UnsupportedProjectSchemaError(
            "root.schema_version: Unsupported old project schema version "
            f"{version}; minimum supported version is {MIN_SUPPORTED_PROJECT_SCHEMA_VERSION}"
        )
    visited_versions: set[int] = set()
    while version < CURRENT_PROJECT_SCHEMA_VERSION:
        if version in visited_versions:
            raise ProjectSerializationError(
                f"root.schema_version: migration cycle detected at version {version}"
            )
        visited_versions.add(version)
        migration = PROJECT_MIGRATIONS.get(version)
        if migration is None:
            raise UnsupportedProjectSchemaError(
                "root.schema_version: No migration is registered for project schema version "
                f"{version}"
            )
        try:
            migrated = migration(current)
        except ProjectSerializationError as error:
            if _error_has_path(error, "root"):
                raise
            raise _error_with_path("root", error) from error
        except Exception as error:
            raise _error_with_path(
                "root",
                f"migration from schema version {version} failed: {error}",
            ) from error
        if not isinstance(migrated, Mapping):
            raise _error_with_path(
                "root",
                f"migration from schema version {version} did not return an object",
            )
        next_version = _integer(
            _required(migrated, "schema_version", "root"), "root.schema_version"
        )
        if next_version > CURRENT_PROJECT_SCHEMA_VERSION:
            raise ProjectSerializationError(
                "root.schema_version: migration from schema version "
                f"{version} produced unsupported future schema version {next_version}; "
                f"current version is {CURRENT_PROJECT_SCHEMA_VERSION}"
            )
        expected_version = version + 1
        if next_version in visited_versions:
            raise ProjectSerializationError(
                f"root.schema_version: migration cycle detected at version {next_version}"
            )
        if next_version != expected_version:
            raise ProjectSerializationError(
                "root.schema_version: migration from schema version "
                f"{version} must advance exactly one version to {expected_version}; "
                f"got {next_version}"
            )
        try:
            current = copy.deepcopy(dict(migrated))
        except Exception as error:
            raise _error_with_path(
                "root",
                f"migration output from schema version {version} could not be copied: {error}",
            ) from error
        version = next_version
    return current


def project_to_dict(project: object) -> dict[str, Any]:
    """Return a JSON-safe, schema-versioned dictionary for ``project``."""

    if not isinstance(project, ConversionProject):
        raise _error_with_path("root.project", "must be a ConversionProject")
    try:
        return {
            "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
            "project": _project_to_dict(project),
        }
    except ProjectSerializationError:
        raise
    except Exception as error:
        raise _error_with_path("root.project", error) from error


def project_from_dict(payload: object) -> ConversionProject:
    """Build a current project from a strict, migrated versioned dictionary."""

    try:
        root = _mapping(payload, "root")
        _ensure_keys(root, required=_ROOT_FIELDS, allowed=_ROOT_FIELDS, path="root")
        migrated = _migrate_to_current(root)
        _ensure_keys(migrated, required=_ROOT_FIELDS, allowed=_ROOT_FIELDS, path="root")
        return _project_from_dict(_required(migrated, "project", "root"), "root.project")
    except ProjectSerializationError:
        raise
    except Exception as error:
        raise _error_with_path("root", f"invalid project payload: {error}") from error


def project_to_json(project: ConversionProject, *, indent: int | None = 2) -> str:
    """Serialize a project with deterministic key ordering and finite numbers only."""

    try:
        separators = (",", ":") if indent is None else None
        return json.dumps(
            project_to_dict(project),
            ensure_ascii=False,
            indent=indent,
            sort_keys=True,
            allow_nan=False,
            separators=separators,
        )
    except ProjectSerializationError:
        raise
    except Exception as error:
        raise _error_with_path("root", f"unable to serialize project: {error}") from error


def canonical_project_json(project: ConversionProject) -> str:
    """Return the compact canonical representation used for comparisons."""

    return project_to_json(project, indent=None)


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _error_with_path("root", f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _reject_non_finite_constant(value: str) -> object:
    raise _error_with_path("root", f"non-finite JSON constant {value!r} is not permitted")


def project_from_json(payload: object) -> ConversionProject:
    """Deserialize JSON text and normalize malformed input to domain errors."""

    if not isinstance(payload, str):
        raise _error_with_path("root", "JSON payload must be a string")
    try:
        decoded = json.loads(
            payload,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_finite_constant,
        )
        return project_from_dict(_mapping(decoded, "root"))
    except ProjectSerializationError as error:
        if _error_has_path(error, "root"):
            raise
        raise _error_with_path("root", error) from error
    except json.JSONDecodeError as error:
        raise _error_with_path("root", f"invalid project JSON: {error.msg}") from error
    except Exception as error:
        raise _error_with_path("root", f"invalid project JSON: {error}") from error


def serialize_project(project: ConversionProject) -> dict[str, Any]:
    """Descriptive alias for :func:`project_to_dict`."""

    return project_to_dict(project)


def deserialize_project(payload: object) -> ConversionProject:
    """Descriptive alias for :func:`project_from_dict`."""

    return project_from_dict(payload)
