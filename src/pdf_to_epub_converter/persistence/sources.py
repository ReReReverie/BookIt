"""Source-file fingerprinting and relink comparison helpers."""

from __future__ import annotations

import os
from hashlib import sha256
from pathlib import Path

from ..domain.contracts import (
    CancellationRequested,
    SourceChangedError,
    SourceMissingError,
)
from ..domain.models import (
    ConversionProject,
    SourceFingerprint,
    SourceRelinkResult,
    compare_source_fingerprint,
)

PathInput = str | os.PathLike[str]
_HASH_CHUNK_SIZE = 1024 * 1024


def _check_cancellation(cancellation: object | None) -> None:
    if cancellation is None:
        return
    if bool(getattr(cancellation, "is_cancelled", False)):
        raise CancellationRequested()
    raise_if_cancelled = getattr(cancellation, "raise_if_cancelled", None)
    if callable(raise_if_cancelled):
        raise_if_cancelled()


def fingerprint_source(
    path: PathInput,
    *,
    cancellation: object | None = None,
) -> SourceFingerprint:
    """Hash a local source file and return its content identity.

    ``modified_time_ns`` is retained as useful change-detection metadata, but
    path and timestamps are not used as content identity.  An unreadable or
    non-regular path becomes :class:`SourceMissingError`, which lets callers
    map the condition to the domain's stable ``source_missing`` result.
    """

    source_path = Path(path).expanduser()
    display_path = os.fspath(path)
    try:
        initial_stat = source_path.stat()
        if not source_path.is_file():
            raise FileNotFoundError(display_path)
        digest = sha256()
        size_bytes = 0
        with source_path.open("rb") as source_file:
            while True:
                _check_cancellation(cancellation)
                chunk = source_file.read(_HASH_CHUNK_SIZE)
                if not chunk:
                    break
                digest.update(chunk)
                size_bytes += len(chunk)
        final_stat = source_path.stat()
    except (FileNotFoundError, NotADirectoryError, PermissionError, OSError) as error:
        raise SourceMissingError(display_path) from error

    # A source that changed while being read must be fingerprinted again by
    # the caller rather than silently associating a mixed read with its old
    # metadata.  The one retry keeps ordinary concurrent writes usable.
    if (
        initial_stat.st_size != final_stat.st_size
        or initial_stat.st_mtime_ns != final_stat.st_mtime_ns
        or size_bytes != final_stat.st_size
    ):
        try:
            return _fingerprint_stable_read(source_path, display_path, cancellation)
        except SourceMissingError:
            raise
        except SourceChangedError:
            raise
        except OSError as error:
            raise SourceMissingError(display_path) from error

    return SourceFingerprint(
        source_path=display_path,
        size_bytes=size_bytes,
        modified_time_ns=final_stat.st_mtime_ns,
        sha256=digest.hexdigest(),
    )


def _fingerprint_stable_read(
    path: Path,
    display_path: str,
    cancellation: object | None,
) -> SourceFingerprint:
    first_stat = path.stat()
    digest = sha256()
    size_bytes = 0
    with path.open("rb") as source_file:
        while True:
            _check_cancellation(cancellation)
            chunk = source_file.read(_HASH_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
            size_bytes += len(chunk)
    final_stat = path.stat()
    if (
        first_stat.st_size != final_stat.st_size
        or first_stat.st_mtime_ns != final_stat.st_mtime_ns
        or size_bytes != final_stat.st_size
    ):
        raise SourceChangedError(display_path)
    return SourceFingerprint(
        source_path=display_path,
        size_bytes=size_bytes,
        modified_time_ns=final_stat.st_mtime_ns,
        sha256=digest.hexdigest(),
    )


def compare_source_path(
    analyzed: SourceFingerprint,
    candidate_path: PathInput | None,
    *,
    cancellation: object | None = None,
) -> SourceRelinkResult:
    """Fingerprint a candidate path and classify it against an analyzed source."""

    if candidate_path is None:
        return compare_source_fingerprint(analyzed, None)
    try:
        candidate = fingerprint_source(candidate_path, cancellation=cancellation)
    except SourceMissingError:
        return compare_source_fingerprint(analyzed, None)
    return compare_source_fingerprint(analyzed, candidate)


def relink_project_source(
    project: ConversionProject,
    candidate_path: PathInput | None,
    *,
    cancellation: object | None = None,
) -> SourceRelinkResult:
    """Compare and apply a candidate source path to a project in place."""

    if not isinstance(project, ConversionProject):
        raise TypeError("project must be a ConversionProject")
    if project.source_fingerprint is None:
        if candidate_path is None:
            candidate = None
        else:
            try:
                candidate = fingerprint_source(candidate_path, cancellation=cancellation)
            except SourceMissingError:
                candidate = None
        return project.relink(candidate)
    result = compare_source_path(
        project.source_fingerprint,
        candidate_path,
        cancellation=cancellation,
    )
    project.relink(result.fingerprint)
    return result


# Names used by application adapters that prefer an explicit verb.
compute_source_fingerprint = fingerprint_source
hash_source_file = fingerprint_source
compare_source_relink = compare_source_path
relink_source = compare_source_path
relink_project = relink_project_source


__all__ = [
    "compare_source_path",
    "compare_source_relink",
    "compute_source_fingerprint",
    "fingerprint_source",
    "hash_source_file",
    "relink_project",
    "relink_project_source",
    "relink_source",
]
