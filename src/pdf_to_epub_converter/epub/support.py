"""Small shared helpers for EPUB generation and validation.

The EPUB adapter deliberately keeps these helpers independent from the PDF
and Qt layers.  They provide the few rules that must be identical in the
writer and in the structural validator: cancellation checks, safe ZIP paths,
and namespace handling for XML documents.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Mapping
from datetime import date
from pathlib import PurePosixPath
from urllib.parse import SplitResult, urlsplit

from pdf_to_epub_converter.domain.contracts import CancellationRequested

EPUB_PACKAGE_NAMESPACE = "http://www.idpf.org/2007/opf"
EPUB_CONTAINER_NAMESPACE = "urn:oasis:names:tc:opendocument:xmlns:container"
EPUB_XHTML_NAMESPACE = "http://www.w3.org/1999/xhtml"
EPUB_NAMESPACE = "http://www.idpf.org/2007/ops"
DC_NAMESPACE = "http://purl.org/dc/elements/1.1/"
DCTERMS_NAMESPACE = "http://purl.org/dc/terms/"
XML_NAMESPACE = "http://www.w3.org/XML/1998/namespace"

_SAFE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_PUBLICATION_DATE_PATTERN = re.compile(
    r"^(?P<year>[0-9]{4})(?:-(?P<month>[0-9]{1,2})(?:-(?P<day>[0-9]{1,2}))?)?$"
)


def normalize_publication_date(value: str) -> str:
    """Normalize a publication date using the EPUB-compatible calendar subset.

    Year, year-month, and complete calendar dates are accepted. Calendar
    components are validated and emitted with zero-padded month and day.
    """

    if not isinstance(value, str):
        raise TypeError("publication date must be a string")
    match = _PUBLICATION_DATE_PATTERN.fullmatch(value.strip())
    if match is None:
        raise ValueError(f"publication date is invalid: {value!r}")

    year = int(match.group("year"))
    month_text = match.group("month")
    day_text = match.group("day")
    if year == 0:
        raise ValueError(f"publication date is invalid: {value!r}")
    if month_text is None:
        return f"{year:04d}"

    month = int(month_text)
    day = int(day_text) if day_text is not None else 1
    try:
        date(year, month, day)
    except ValueError as error:
        raise ValueError(f"publication date is invalid: {value!r}") from error

    if day_text is None:
        return f"{year:04d}-{month:02d}"
    return f"{year:04d}-{month:02d}-{day:02d}"


def normalize_language_tag(value: str) -> str:
    """Return a normalized tag after validating common BCP 47 structure.

    The parser checks subtag ordering and extension/private-use completeness.
    It deliberately does not reproduce the IANA registry or grandfathered-tag
    catalog, so this is structural validation rather than full BCP 47 lookup.
    """

    if not isinstance(value, str):
        raise TypeError("language must be a string")
    stripped = value.strip()
    subtags = stripped.split("-")
    if not stripped or any(not _is_language_subtag(subtag) for subtag in subtags):
        raise _invalid_language_tag(value)

    if subtags[0].lower() == "x":
        if len(subtags) == 1:
            raise _invalid_language_tag(value)
        return "-".join(subtag.lower() for subtag in subtags)

    primary_language = subtags[0]
    if not _is_ascii_alpha(primary_language) or not 2 <= len(primary_language) <= 8:
        raise _invalid_language_tag(value)

    normalized = [primary_language.lower()]
    subtag_index = 1

    if len(primary_language) <= 3:
        extlang_count = 0
        while (
            subtag_index < len(subtags)
            and extlang_count < 3
            and len(subtags[subtag_index]) == 3
            and _is_ascii_alpha(subtags[subtag_index])
        ):
            normalized.append(subtags[subtag_index].lower())
            subtag_index += 1
            extlang_count += 1

    if (
        subtag_index < len(subtags)
        and len(subtags[subtag_index]) == 4
        and _is_ascii_alpha(subtags[subtag_index])
    ):
        normalized.append(subtags[subtag_index].title())
        subtag_index += 1

    if subtag_index < len(subtags) and _is_region_subtag(subtags[subtag_index]):
        region = subtags[subtag_index]
        normalized.append(region.upper() if region.isalpha() else region)
        subtag_index += 1

    seen_variants: set[str] = set()
    while subtag_index < len(subtags) and _is_variant_subtag(subtags[subtag_index]):
        variant = subtags[subtag_index].lower()
        if variant in seen_variants:
            raise _invalid_language_tag(value)
        seen_variants.add(variant)
        normalized.append(variant)
        subtag_index += 1

    seen_extensions: set[str] = set()
    while subtag_index < len(subtags) and _is_extension_singleton(subtags[subtag_index]):
        singleton = subtags[subtag_index].lower()
        if singleton in seen_extensions:
            raise _invalid_language_tag(value)
        seen_extensions.add(singleton)
        normalized.append(singleton)
        subtag_index += 1

        extension_start = subtag_index
        while subtag_index < len(subtags) and 2 <= len(subtags[subtag_index]) <= 8:
            normalized.append(subtags[subtag_index].lower())
            subtag_index += 1
        if subtag_index == extension_start:
            raise _invalid_language_tag(value)

    if subtag_index < len(subtags) and subtags[subtag_index].lower() == "x":
        normalized.append("x")
        subtag_index += 1
        if subtag_index == len(subtags):
            raise _invalid_language_tag(value)
        normalized.extend(subtag.lower() for subtag in subtags[subtag_index:])
        subtag_index = len(subtags)

    if subtag_index != len(subtags):
        raise _invalid_language_tag(value)
    return "-".join(normalized)


def _is_language_subtag(subtag: str) -> bool:
    return 1 <= len(subtag) <= 8 and subtag.isascii() and subtag.isalnum()


def _is_ascii_alpha(subtag: str) -> bool:
    return subtag.isascii() and subtag.isalpha()


def _is_region_subtag(subtag: str) -> bool:
    return (
        len(subtag) == 2
        and _is_ascii_alpha(subtag)
        or len(subtag) == 3
        and subtag.isascii()
        and subtag.isdigit()
    )


def _is_variant_subtag(subtag: str) -> bool:
    return 5 <= len(subtag) <= 8 or (
        len(subtag) == 4 and subtag[0].isascii() and subtag[0].isdigit()
    )


def _is_extension_singleton(subtag: str) -> bool:
    return len(subtag) == 1 and subtag.lower() != "x"


def _invalid_language_tag(value: str) -> ValueError:
    return ValueError(f"language is not a well-formed BCP 47-style tag: {value!r}")


def check_cancellation(cancellation: object | None) -> None:
    """Raise the domain cancellation exception when a token requests it."""

    if cancellation is None:
        return

    raise_if_cancelled = getattr(cancellation, "raise_if_cancelled", None)
    if callable(raise_if_cancelled):
        raise_if_cancelled()
    if bool(getattr(cancellation, "is_cancelled", False)):
        raise CancellationRequested()


def report_progress(progress: object | None, update: object) -> None:
    """Send one progress update when a caller supplied a reporter."""

    if progress is None:
        return
    reporter = getattr(progress, "report", None)
    if not callable(reporter):
        raise TypeError("progress must provide a report(update) method")
    reporter(update)


def qualified_name(namespace: str, local_name: str) -> str:
    """Return an ElementTree qualified name."""

    return f"{{{namespace}}}{local_name}"


def local_name(tag: object) -> str:
    """Return an XML tag's local name, or an empty string for non-elements."""

    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def namespace_name(tag: object) -> str | None:
    """Return an XML tag's namespace, if one is present."""

    if not isinstance(tag, str) or not tag.startswith("{"):
        return None
    separator = tag.find("}")
    if separator <= 1:
        return None
    return tag[1:separator]


def is_safe_relative_path(value: object) -> bool:
    """Return whether ``value`` is a safe, normalized EPUB member path.

    ZIP member names use POSIX separators even on Windows.  Rejecting
    backslashes and traversal segments prevents one path from being
    interpreted differently by an EPUB reader and by the validator.
    """

    if not isinstance(value, str) or not value or "\x00" in value:
        return False
    if "\\" in value or value.startswith(("/", "//")):
        return False
    if ":" in value.partition("/")[0]:
        return False
    if posixpath.normpath(value) != value:
        return False

    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts:
        return False
    return all(part not in {"", ".", ".."} for part in path.parts)


def split_href(value: object) -> tuple[str, str | None] | None:
    """Split a relative EPUB href into its path and optional fragment."""

    if not isinstance(value, str) or not value:
        return None
    parsed: SplitResult = urlsplit(value)
    if parsed.scheme or parsed.netloc or parsed.query:
        return None
    if not parsed.path and not parsed.fragment:
        return None
    if parsed.path and (
        "\\" in parsed.path
        or "\x00" in parsed.path
        or parsed.path.startswith("/")
        or ":" in parsed.path.partition("/")[0]
    ):
        return None
    return parsed.path, parsed.fragment or None


def resolve_relative_path(base_directory: str, href: object) -> tuple[str, str | None] | None:
    """Resolve a relative href beneath ``base_directory`` safely."""

    split = split_href(href)
    if split is None:
        return None
    relative_path, fragment = split
    if not relative_path:
        return base_directory, fragment

    if not is_safe_relative_path(base_directory):
        return None

    path_parts = list(PurePosixPath(base_directory).parts)
    for part in relative_path.split("/"):
        if part in {"", "."}:
            continue
        if part == "..":
            if not path_parts:
                return None
            path_parts.pop()
            continue
        path_parts.append(part)

    normalized = "/".join(path_parts)
    if not is_safe_relative_path(normalized):
        return None
    return normalized, fragment


def safe_asset_identifier(asset_id: str) -> str:
    """Return an asset ID suitable for a generated filename component."""

    if _SAFE_ID_PATTERN.fullmatch(asset_id) is None:
        raise ValueError(f"asset ID {asset_id!r} is not safe for an EPUB resource name")
    return asset_id


def attributes_without_namespace(attributes: Mapping[str, str]) -> dict[str, str]:
    """Copy XML attributes while dropping namespace declarations if present."""

    return {
        key.rsplit("}", 1)[-1]: value
        for key, value in attributes.items()
        if not key.startswith("xmlns")
    }
