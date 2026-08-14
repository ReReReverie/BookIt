"""Application-facing source-file relinking service.

The persistence package owns the low-level fingerprinting functions.  This
small service keeps those functions injectable at the composition boundary
and makes relink operations return a new project snapshot instead of exposing
the domain model's controlled in-place transition to callers.
"""

from __future__ import annotations

from dataclasses import replace
from os import PathLike
from typing import Protocol

from ..domain.models import ConversionProject, SourceFingerprint, SourceRelinkResult
from ..persistence.sources import fingerprint_source, relink_project_source


class SourceFileServiceProtocol(Protocol):
    """Fingerprint and compare local source files for the facade."""

    def fingerprint(
        self,
        path: str | PathLike[str],
        *,
        cancellation: object | None = None,
    ) -> SourceFingerprint:
        """Return a stable content fingerprint for a local file."""

    def relink(
        self,
        project: ConversionProject,
        candidate_path: str | PathLike[str] | None,
        *,
        cancellation: object | None = None,
    ) -> tuple[ConversionProject, SourceRelinkResult]:
        """Compare a candidate and return an updated immutable project copy."""


class SourceFileService:
    """Default local source service backed by the persistence helpers."""

    def fingerprint(
        self,
        path: str | PathLike[str],
        *,
        cancellation: object | None = None,
    ) -> SourceFingerprint:
        """Hash one source file with cooperative cancellation."""

        return fingerprint_source(path, cancellation=cancellation)

    def relink(
        self,
        project: ConversionProject,
        candidate_path: str | PathLike[str] | None,
        *,
        cancellation: object | None = None,
    ) -> tuple[ConversionProject, SourceRelinkResult]:
        """Apply the relink transition to a copied domain snapshot."""

        if not isinstance(project, ConversionProject):
            raise TypeError("project must be a ConversionProject")

        # ``ConversionProject.relink`` is deliberately the domain's one
        # controlled transition and mutates its frozen instance after
        # validation.  Copying first keeps every facade-visible snapshot
        # immutable from the caller's perspective.
        updated_project = replace(project)
        result = relink_project_source(
            updated_project,
            candidate_path,
            cancellation=cancellation,
        )
        return updated_project, result


DefaultSourceFileService = SourceFileService


__all__ = [
    "DefaultSourceFileService",
    "SourceFileService",
    "SourceFileServiceProtocol",
]
