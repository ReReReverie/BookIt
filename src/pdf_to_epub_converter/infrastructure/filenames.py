"""Windows-safe EPUB filename suggestions and collision handling."""

from __future__ import annotations

import ntpath
import os
import re
from collections.abc import Iterable
from pathlib import Path

DEFAULT_EPUB_BASENAME = "book"
DEFAULT_MAX_FILENAME_LENGTH = 180
_INVALID_WINDOWS_CHARACTERS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_WINDOWS_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
    *(f"COM{superscript}" for superscript in "¹²³"),
    *(f"LPT{superscript}" for superscript in "¹²³"),
}


class FilenameError(ValueError):
    """Raised when a filename or destination directory is not usable."""


def is_windows_reserved_name(filename: str | os.PathLike[str]) -> bool:
    """Return whether a basename uses a Windows device name."""

    raw_name = os.fspath(filename)
    if not isinstance(raw_name, str):
        raise FilenameError("filename must be a string or path-like value")
    basename = ntpath.basename(raw_name).rstrip(" .")
    stem, _separator, _extension = basename.partition(".")
    stem = stem.rstrip(" ")
    return stem.upper() in _RESERVED_WINDOWS_NAMES


def sanitize_filename(
    filename: str | os.PathLike[str],
    *,
    fallback: str = DEFAULT_EPUB_BASENAME,
    max_length: int = DEFAULT_MAX_FILENAME_LENGTH,
) -> str:
    """Return a single safe Windows filename while preserving its extension.

    Path separators are replaced rather than interpreted, so a source title
    cannot turn a suggested output into a path traversal.  Reserved device
    names receive a trailing underscore before their extension.
    """

    if not isinstance(max_length, int) or isinstance(max_length, bool) or max_length < 12:
        raise FilenameError("max_length must be an integer of at least 12")
    if not isinstance(fallback, str) or not fallback.strip():
        raise FilenameError("fallback must be a non-empty string")

    raw_name = os.fspath(filename)
    if not isinstance(raw_name, str):
        raise FilenameError("filename must be a string or path-like value")
    fallback_name = _normalize_filename(fallback)
    name = _normalize_filename(raw_name)
    if name in {"", ".", ".."}:
        name = fallback_name
    if not name:
        name = DEFAULT_EPUB_BASENAME

    name = _protect_reserved_basename(name)
    if len(name) <= max_length:
        return name

    stem, extension = _split_extension(name)
    shortened_name = _fit_name_with_extension(stem, extension, max_length)
    if shortened_name is not None:
        return shortened_name
    return _bounded_fallback_name(fallback_name, max_length)


def suggested_epub_filename(
    source_name: str | os.PathLike[str],
    *,
    destination_dir: str | os.PathLike[str] | None = None,
    existing_names: Iterable[str | os.PathLike[str]] | None = None,
    max_length: int = DEFAULT_MAX_FILENAME_LENGTH,
) -> str:
    """Suggest a collision-free ``.epub`` name derived from a PDF filename.

    Existing names are compared case-insensitively, matching Windows file
    lookup.  If ``destination_dir`` is provided it must exist and be a
    directory; its current entries are included in conflict detection.
    """

    source_basename = ntpath.basename(os.fspath(source_name))
    if not source_basename:
        raise FilenameError("source_name must include a filename")
    source_stem, source_extension = _split_extension(source_basename)
    if source_extension.casefold() == ".pdf":
        source_basename = source_stem
    else:
        source_basename = source_stem or source_basename

    initial_name = sanitize_filename(source_basename, max_length=max_length)
    initial_stem, _ = _split_extension(initial_name)
    candidate = sanitize_filename(f"{initial_stem}.epub", max_length=max_length)

    conflicting_names = _collect_conflicting_names(destination_dir, existing_names)
    if _windows_filename_key(candidate) not in conflicting_names:
        return candidate

    for suffix in range(1, 10_000):
        suffix_text = f" ({suffix})"
        available_length = max_length - len(suffix_text) - len(".epub")
        truncated_stem = initial_stem[:available_length].rstrip(" .") or DEFAULT_EPUB_BASENAME
        candidate = sanitize_filename(
            f"{truncated_stem}{suffix_text}.epub",
            max_length=max_length,
        )
        if _windows_filename_key(candidate) not in conflicting_names:
            return candidate

    raise FilenameError("could not find an unused EPUB filename")


def suggested_epub_path(
    source_name: str | os.PathLike[str],
    destination_dir: str | os.PathLike[str],
    *,
    existing_names: Iterable[str | os.PathLike[str]] | None = None,
    max_length: int = DEFAULT_MAX_FILENAME_LENGTH,
) -> Path:
    """Return a collision-free EPUB path inside an existing directory."""

    directory = Path(destination_dir)
    if not directory.exists() or not directory.is_dir():
        raise FilenameError(f"destination directory is not a directory: {directory}")
    return directory / suggested_epub_filename(
        source_name,
        destination_dir=directory,
        existing_names=existing_names,
        max_length=max_length,
    )


def _split_extension(name: str) -> tuple[str, str]:
    stem, extension = ntpath.splitext(name)
    return stem, extension


def _normalize_filename(name: str) -> str:
    normalized = _INVALID_WINDOWS_CHARACTERS.sub("_", name.strip())
    return normalized.rstrip(" .")


def _protect_reserved_basename(name: str) -> str:
    basename, separator, remainder = name.partition(".")
    basename = basename.rstrip(" .") or DEFAULT_EPUB_BASENAME
    if basename.upper() in _RESERVED_WINDOWS_NAMES:
        basename = f"{basename}_"
    if separator:
        return f"{basename}.{remainder}"
    return basename


def _fit_name_with_extension(
    stem: str,
    extension: str,
    max_length: int,
) -> str | None:
    """Shorten a stem while preserving an extension when space permits."""

    available_stem_length = max_length - len(extension)
    if available_stem_length <= 0:
        return None

    shortened_stem = stem[:available_stem_length].rstrip(" .")
    if not shortened_stem:
        return None

    candidate = _protect_reserved_basename(f"{shortened_stem}{extension}")
    if len(candidate) <= max_length:
        return candidate

    overflow = len(candidate) - max_length
    shortened_stem = shortened_stem[:-overflow].rstrip(" .")
    if not shortened_stem:
        return None
    candidate = _protect_reserved_basename(f"{shortened_stem}{extension}")
    if len(candidate) <= max_length:
        return candidate
    return None


def _bounded_fallback_name(fallback: str, max_length: int) -> str:
    """Return a deterministic safe name when an extension cannot be retained."""

    candidate = _protect_reserved_basename(fallback)
    if candidate and len(candidate) <= max_length:
        return candidate

    fallback_basename = candidate.partition(".")[0].rstrip(" .")
    fallback_basename = fallback_basename or DEFAULT_EPUB_BASENAME
    shortened_basename = fallback_basename[:max_length].rstrip(" .")
    shortened_basename = shortened_basename or DEFAULT_EPUB_BASENAME
    protected_basename = _protect_reserved_basename(shortened_basename)
    if len(protected_basename) <= max_length:
        return protected_basename

    available_length = max_length - 1
    shortened_basename = shortened_basename[:available_length].rstrip(" .")
    protected_basename = _protect_reserved_basename(shortened_basename)
    if protected_basename and len(protected_basename) <= max_length:
        return protected_basename
    return DEFAULT_EPUB_BASENAME


def _windows_filename_key(filename: str | os.PathLike[str]) -> str:
    """Normalize a basename for the case-insensitive Windows namespace."""

    raw_name = os.fspath(filename)
    if not isinstance(raw_name, str):
        raise FilenameError("filename must be a string or path-like value")
    return ntpath.basename(raw_name).rstrip(" .").casefold()


def _collect_conflicting_names(
    destination_dir: str | os.PathLike[str] | None,
    existing_names: Iterable[str | os.PathLike[str]] | None,
) -> set[str]:
    conflicts: set[str] = set()
    if destination_dir is not None:
        directory = Path(destination_dir)
        if not directory.exists() or not directory.is_dir():
            raise FilenameError(f"destination directory is not a directory: {directory}")
        try:
            conflicts.update(_windows_filename_key(entry.name) for entry in directory.iterdir())
        except OSError as error:
            raise FilenameError(f"could not inspect destination directory: {directory}") from error

    if existing_names is not None:
        for existing_name in existing_names:
            conflicts.add(_windows_filename_key(existing_name))
    return conflicts


sanitize_filename_for_windows = sanitize_filename
suggest_epub_filename = suggested_epub_filename
