"""Lexical filesystem checks for Windows reparse-point boundaries."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from pathlib import Path

_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)


def find_existing_reparse_point(path: Path) -> Path | None:
    """Return the first existing reparse component in an absolute path.

    Components are inspected lexically.  Resolving the path first would follow
    the junction or symbolic link that this check is intended to reject.
    """

    for component in _existing_path_components(path):
        if is_reparse_point(component):
            return component
    return None


def is_reparse_point(path: Path) -> bool:
    """Recognize symbolic links, junctions, and other Windows reparse points."""

    try:
        path_status = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False

    file_attributes = getattr(path_status, "st_file_attributes", 0)
    if file_attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
        return True
    if path.is_symlink():
        return True

    is_junction = getattr(path, "is_junction", None)
    return bool(is_junction is not None and is_junction())


def _existing_path_components(path: Path) -> Iterator[Path]:
    if not path.is_absolute():
        raise ValueError("reparse-point inspection requires an absolute path")

    lexical_path = Path(os.path.abspath(path))
    current = Path(lexical_path.anchor)
    if os.path.lexists(current):
        yield current

    for component_name in lexical_path.parts[1:]:
        current /= component_name
        if not os.path.lexists(current):
            break
        yield current
