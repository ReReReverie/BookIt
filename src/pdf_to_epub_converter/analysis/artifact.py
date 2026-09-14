"""Readable, non-persistent output values produced by PDF analysis.

The domain ``AnalysisResult`` intentionally contains only a project snapshot.
This module provides the companion in-memory asset hand-off that an
application composition root can stage through a project transaction.  The
analyzer never writes these bytes to a path on its own.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..domain.contracts import (
    AssetTransaction,
    ProjectSnapshotTransaction,
    ensure_transaction_project_identity,
    stage_asset,
    stage_cover_asset,
)
from ..domain.models import AssetMetadata, ConversionProject, PageAnalysis
from .rendering import validate_custom_cover


@dataclass(frozen=True, slots=True)
class AnalysisAsset:
    """One bounded image payload referenced by an analyzed project."""

    asset_id: str
    mime_type: str
    data: bytes
    _metadata: AssetMetadata = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if type(self.data) is not bytes:
            raise TypeError("analysis asset data must be bytes")
        metadata = AssetMetadata(
            asset_id=self.asset_id,
            mime_type=self.mime_type,
            sha256=_sha256(self.data),
            size_bytes=len(self.data),
        )
        object.__setattr__(self, "_metadata", metadata)

    @property
    def metadata(self) -> AssetMetadata:
        """Return integrity metadata computed from ``data``."""

        return self._metadata


@dataclass(frozen=True, slots=True)
class PdfPageArtifact:
    """Normalized page analysis and the full-resolution assets it references.

    Review thumbnails intentionally do not belong to this artifact.  A cover
    preview is created on demand from the selected cover asset instead.
    """

    page_index: int
    analysis: PageAnalysis

    def __post_init__(self) -> None:
        if type(self.page_index) is not int or self.page_index < 0:
            raise ValueError("page_index must be a non-negative integer")
        if not isinstance(self.analysis, PageAnalysis):
            raise TypeError("analysis must be a PageAnalysis")
        if self.analysis.page_index != self.page_index:
            raise ValueError("page_index must match the contained PageAnalysis")


@dataclass(frozen=True, slots=True)
class PdfAnalysisArtifact:
    """Complete readable analysis output before repository staging.

    ``assets`` contains exactly the image bytes referenced by ``project``;
    this includes a standalone selected cover when one is present.
    ``page_artifacts`` contains page analysis values only.  It never carries
    per-page preview payloads.
    """

    project: ConversionProject
    assets: tuple[AnalysisAsset, ...] = field(default_factory=tuple)
    page_artifacts: tuple[PdfPageArtifact, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not isinstance(self.project, ConversionProject):
            raise TypeError("project must be a ConversionProject")

        assets = tuple(self.assets)
        if not all(isinstance(asset, AnalysisAsset) for asset in assets):
            raise TypeError("assets must contain only AnalysisAsset values")
        asset_ids = [asset.asset_id for asset in assets]
        if len(asset_ids) != len(set(asset_ids)):
            raise ValueError("analysis assets must have unique asset IDs")
        required_ids = set(self.project.asset_ids)
        if set(asset_ids) != required_ids:
            raise ValueError("analysis assets must exactly match project asset references")
        assets_by_id = {asset.asset_id: asset for asset in assets}
        cover_asset_id = self.project.cover_asset_id
        if cover_asset_id is not None:
            cover_asset = assets_by_id[cover_asset_id]
            validate_custom_cover(cover_asset.data, cover_asset.mime_type)
        object.__setattr__(
            self,
            "assets",
            tuple(assets_by_id[asset_id] for asset_id in self.project.asset_ids),
        )

        page_artifacts = tuple(self.page_artifacts)
        if len(page_artifacts) != self.project.page_count:
            raise ValueError("page_artifacts must contain one entry per analyzed page")
        if [page.page_index for page in page_artifacts] != list(range(self.project.page_count)):
            raise ValueError("page_artifacts must be zero-based and contiguous")
        object.__setattr__(self, "page_artifacts", page_artifacts)

    @property
    def asset_ids(self) -> tuple[str, ...]:
        """Return referenced asset IDs in project order."""

        return tuple(asset.asset_id for asset in self.assets)

    def read_asset(self, asset_id: str) -> bytes:
        """Read one in-memory asset by ID."""

        for asset in self.assets:
            if asset.asset_id == asset_id:
                return asset.data
        raise KeyError(asset_id)

    def read_cover_asset(self) -> AnalysisAsset | None:
        """Return the selected full-resolution cover payload, when present."""

        asset_id = self.project.cover_asset_id
        if asset_id is None:
            return None
        for asset in self.assets:
            if asset.asset_id == asset_id:
                return asset
        raise KeyError(asset_id)

    def metadata(self, asset_id: str) -> AssetMetadata:
        """Return metadata for one in-memory asset by ID."""

        for asset in self.assets:
            if asset.asset_id == asset_id:
                return asset.metadata
        raise KeyError(asset_id)


def stage_analysis_assets(
    artifact: PdfAnalysisArtifact,
    transaction: AssetTransaction | ProjectSnapshotTransaction,
) -> tuple[AssetMetadata, ...]:
    """Stage artifact assets through an explicitly supplied project transaction.

    The helper performs no filesystem work.  A staging failure is delegated to
    the domain helper, which aborts the transaction before re-raising.
    """

    ensure_transaction_project_identity(transaction, artifact.project)
    staged: list[AssetMetadata] = []
    for asset in artifact.assets:
        stage = (
            stage_cover_asset
            if asset.asset_id == artifact.project.cover_asset_id
            else stage_asset
        )
        staged.append(stage(transaction, asset.asset_id, asset.data, asset.mime_type))
    return tuple(staged)


def _sha256(data: bytes) -> str:
    from hashlib import sha256

    return sha256(data).hexdigest()
