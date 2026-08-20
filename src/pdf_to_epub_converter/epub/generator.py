"""Build deterministic, reference-style EPUB 3 package members.

Consecutive reflowable PDF pages share chapter XHTML resources so reading systems
can paginate text continuously. Artwork-only pages remain isolated fixed-layout
documents with numeric viewports.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from typing import Final, cast

from PIL import Image, ImageFilter, UnidentifiedImageError

from pdf_to_epub_converter.domain.contracts import (
    AssetIntegrityError,
    AssetNotFoundError,
    AssetReader,
    CancellationToken,
    InvalidAssetMetadataError,
    InvalidMetadataError,
    ProgressReporter,
    RepositoryError,
)
from pdf_to_epub_converter.domain.models import (
    AssetMetadata,
    ConversionProject,
    ExportSection,
    ImageBlock,
    PageAnalysis,
    PageBreakBlock,
    PageClassification,
    ProgressStage,
    ProgressUpdate,
    TextBlock,
    TextBlockKind,
)

from .support import (
    DC_NAMESPACE,
    DCTERMS_NAMESPACE,
    EPUB_CONTAINER_NAMESPACE,
    EPUB_NAMESPACE,
    EPUB_PACKAGE_NAMESPACE,
    EPUB_XHTML_NAMESPACE,
    XML_NAMESPACE,
    check_cancellation,
    normalize_language_tag,
    normalize_publication_date,
    qualified_name,
    report_progress,
    safe_asset_identifier,
)

_MIME_EXTENSIONS: Final[dict[str, str]] = {
    "image/avif": ".avif",
    "image/bmp": ".bmp",
    "image/gif": ".gif",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/svg+xml": ".svg",
    "image/tiff": ".tif",
    "image/webp": ".webp",
}
_RASTER_MIME_TYPES: Final[frozenset[str]] = frozenset(
    {"image/bmp", "image/gif", "image/jpeg", "image/png", "image/tiff", "image/webp"}
)
_DEFAULT_FIXED_VIEWPORT_WIDTH: Final[float] = 1200
_DEFAULT_FIXED_VIEWPORT_HEIGHT: Final[float] = 1600


@dataclass(frozen=True, slots=True)
class ImageOptimizationPolicy:
    """Deterministic e-reader-sized image packaging rules.

    This policy receives image assets only; extracted prose is never rasterized.
    Opaque raster art becomes progressive JPEG, while meaningful alpha and
    strong low-color line art remain PNG to avoid halos and ringing.
    """

    max_longest_edge: int = 2200
    jpeg_quality: int = 87
    cover_jpeg_quality: int = 88
    png_compress_level: int = 9
    preserve_alpha: bool = True
    preserve_line_art: bool = True
    line_art_max_colors: int = 32
    line_art_min_edge_ratio: float = 0.02

    def __post_init__(self) -> None:
        if type(self.max_longest_edge) is not int or self.max_longest_edge <= 0:
            raise ValueError("max_longest_edge must be a positive integer")
        for value, name in (
            (self.jpeg_quality, "jpeg_quality"),
            (self.cover_jpeg_quality, "cover_jpeg_quality"),
        ):
            if type(value) is not int or not 1 <= value <= 95:
                raise ValueError(f"{name} must be an integer between 1 and 95")
        if type(self.png_compress_level) is not int or not 0 <= self.png_compress_level <= 9:
            raise ValueError("png_compress_level must be an integer between 0 and 9")
        if type(self.preserve_alpha) is not bool or type(self.preserve_line_art) is not bool:
            raise ValueError("preserve_alpha and preserve_line_art must be booleans")
        if type(self.line_art_max_colors) is not int or self.line_art_max_colors < 2:
            raise ValueError("line_art_max_colors must be at least 2")
        if not 0 <= self.line_art_min_edge_ratio <= 1:
            raise ValueError("line_art_min_edge_ratio must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class OutputProfile:
    """Readable default presentation profile for generated EPUB pages."""

    max_text_width: str = "42em"
    body_padding: str = "1.5em 1.25em 2.5em"
    font_family: str = 'Georgia, "Times New Roman", serif'
    line_height: str = "1.55"
    text_color: str = "#171717"
    background_color: str = "#fff"
    heading_size: str = "1.7em"
    image_optimization: ImageOptimizationPolicy = field(
        default_factory=ImageOptimizationPolicy
    )

    def __post_init__(self) -> None:
        for value, name in (
            (self.max_text_width, "max_text_width"),
            (self.body_padding, "body_padding"),
            (self.font_family, "font_family"),
            (self.line_height, "line_height"),
            (self.text_color, "text_color"),
            (self.background_color, "background_color"),
            (self.heading_size, "heading_size"),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if not isinstance(self.image_optimization, ImageOptimizationPolicy):
            raise TypeError("image_optimization must be an ImageOptimizationPolicy")


DEFAULT_OUTPUT_PROFILE: Final[OutputProfile] = OutputProfile()


def _stylesheet(profile: OutputProfile) -> str:
    """Return the small stable stylesheet shared by all XHTML resources."""

    return f"""/* EPUB text and image presentation. */
html, body {{
  background: {profile.background_color};
  color: {profile.text_color};
}}

body {{
  box-sizing: border-box;
  font-family: {profile.font_family};
  line-height: {profile.line_height};
  margin: 0 auto;
  max-width: {profile.max_text_width};
  padding: {profile.body_padding};
}}

h1,
h2 {{
  line-height: 1.2;
  margin: 0 0 1em;
}}

h1 {{
  font-size: {profile.heading_size};
  text-align: center;
}}

h2 {{
  font-size: 1.25em;
}}

p {{
  margin: 0 0 1em;
  text-indent: 0;
  white-space: pre-wrap;
}}

.page {{
  margin: 0;
  padding: 0;
}}

.page.frontmatter {{
  text-align: center;
}}

.page.frontmatter h1,
.page.frontmatter h2 {{
  margin-top: 25vh;
}}

figure {{
  margin: 1.25em auto;
  max-width: 100%;
  text-align: center;
}}

figure img {{
  display: block;
  height: auto;
  margin: 0 auto;
  max-width: 100%;
}}

.illustration img,
.full-page-image img {{
  height: auto;
  max-width: 100%;
  object-fit: contain;
  width: auto;
}}

html.fixed-layout,
body.fixed-layout {{
  background: {profile.background_color};
  margin: 0;
  max-width: none;
  padding: 0;
}}

body.fixed-layout {{
  height: 100%;
  overflow: hidden;
  width: 100%;
}}

body.fixed-layout .page {{
  align-items: center;
  display: flex;
  justify-content: center;
  min-height: 100vh;
}}

body.fixed-layout .full-page-image {{
  align-items: center;
  display: flex;
  height: 100%;
  justify-content: center;
  margin: 0;
  max-width: none;
  width: 100%;
}}

body.fixed-layout .full-page-image img {{
  height: 100%;
  max-height: 100%;
  max-width: 100%;
  object-fit: contain;
  width: 100%;
}}

body.cover {{
  align-items: center;
  display: flex;
  justify-content: center;
  min-height: 100vh;
}}

body.cover main,
body.cover figure {{
  height: 100%;
  margin: 0;
  max-width: none;
  width: 100%;
}}

body.cover img {{
  height: 100%;
  max-height: 100%;
  max-width: 100%;
  object-fit: contain;
  width: 100%;
}}
"""


_CSS: Final[str] = _stylesheet(DEFAULT_OUTPUT_PROFILE)


@dataclass(frozen=True, slots=True)
class GeneratedFile:
    """One archive member and its required ZIP compression mode."""

    path: str
    data: bytes
    stored: bool = False


@dataclass(frozen=True, slots=True)
class AssetResource:
    """One deduplicated, optimized EPUB image resource."""

    asset_id: str
    path: str
    mime_type: str
    data: bytes
    manifest_id: str
    content_hash: str


@dataclass(frozen=True, slots=True)
class DocumentResource:
    """One XHTML document spanning a reflowable run or one fixed PDF page."""

    manifest_id: str
    href: str
    title: str
    start_page_index: int
    end_page_index: int
    fixed_layout: bool
    frontmatter: bool = False

    @property
    def page_index(self) -> int:
        if self.start_page_index != self.end_page_index:
            raise ValueError("only single-page documents have one page index")
        return self.start_page_index


@dataclass(frozen=True, slots=True)
class SectionDocuments:
    """TOC section and its reflowable or fixed-layout XHTML documents."""

    section: ExportSection
    documents: tuple[DocumentResource, ...]


@dataclass(frozen=True, slots=True)
class EpubPackage:
    """Generated EPUB members in deterministic archive order."""

    files: tuple[GeneratedFile, ...]


@dataclass(frozen=True, slots=True)
class _ReadAsset:
    asset_id: str
    mime_type: str
    data: bytes
    source_hash: str
    is_cover: bool
    asset_index: int


def build_epub_package(
    project: ConversionProject,
    asset_reader: AssetReader,
    *,
    cancellation: CancellationToken | None = None,
    progress: ProgressReporter | None = None,
    profile: OutputProfile | None = None,
) -> EpubPackage:
    """Build all EPUB members without touching the requested destination."""

    if project.page_count == 0:
        raise InvalidMetadataError("EPUB package requires at least one analyzed page")
    selected_profile = profile or DEFAULT_OUTPUT_PROFILE
    try:
        language = normalize_language_tag(project.metadata.language)
    except (TypeError, ValueError) as error:
        raise InvalidMetadataError(
            f"EPUB language is invalid: {project.metadata.language!r}"
        ) from error
    publication_date: str | None = None
    if project.metadata.published_date is not None:
        try:
            publication_date = normalize_publication_date(project.metadata.published_date)
        except (TypeError, ValueError) as error:
            raise InvalidMetadataError(
                f"EPUB publication date is invalid: {project.metadata.published_date!r}"
            ) from error

    resources, resource_by_asset_id = _read_asset_resources(
        project,
        asset_reader,
        cancellation,
        progress,
        selected_profile.image_optimization,
    )
    sections = project.export_sections()
    section_documents = _section_document_resources(project, sections)
    documents = tuple(
        document for section_group in section_documents for document in section_group.documents
    )

    page_files: list[GeneratedFile] = []
    page_to_document: dict[int, tuple[DocumentResource, str]] = {}
    for document in documents:
        check_cancellation(cancellation)
        pages = tuple(
            project.page_analyses[document.start_page_index : document.end_page_index + 1]
        )
        page_files.append(
            GeneratedFile(
                path=f"OEBPS/{document.href}",
                data=_document_xhtml(
                    project,
                    document,
                    pages,
                    resource_by_asset_id,
                    language,
                ),
            )
        )
        for page in pages:
            page_to_document[page.page_index] = (document, _page_anchor(page.page_index))
        page_range = (
            f"page {document.start_page_index + 1}"
            if document.start_page_index == document.end_page_index
            else f"pages {document.start_page_index + 1}-{document.end_page_index + 1}"
        )
        report_progress(
            progress,
            ProgressUpdate(
                stage=ProgressStage.EXPORT,
                completed=document.end_page_index + 1,
                total=project.page_count,
                message=f"Generated {page_range} of {project.page_count}",
                current_page_index=document.end_page_index,
            ),
        )

    cover_resource = resource_by_asset_id.get(project.cover_asset_id or "")
    cover_files: list[GeneratedFile] = []
    if cover_resource is not None:
        cover_files.append(
            GeneratedFile(
                path="OEBPS/cover.xhtml",
                data=_cover_xhtml(project, cover_resource, language),
            )
        )

    nav = GeneratedFile(
        path="OEBPS/nav.xhtml",
        data=_nav_xhtml(
            project,
            section_documents,
            page_to_document,
            language,
            has_cover=cover_resource is not None,
        ),
    )
    opf = GeneratedFile(
        path="OEBPS/content.opf",
        data=_package_opf(
            project,
            resources,
            documents,
            cover_resource,
            language,
            publication_date,
        ),
    )
    image_files = [
        GeneratedFile(path=f"OEBPS/{resource.path}", data=resource.data) for resource in resources
    ]
    files: list[GeneratedFile] = [
        GeneratedFile(path="mimetype", data=b"application/epub+zip", stored=True),
        GeneratedFile(path="META-INF/container.xml", data=_container_xml()),
        opf,
        nav,
        GeneratedFile(path="OEBPS/styles.css", data=_stylesheet(selected_profile).encode("utf-8")),
    ]
    files.extend(cover_files)
    files.extend(image_files)
    files.extend(page_files)
    return EpubPackage(files=tuple(files))


def _read_asset_resources(
    project: ConversionProject,
    asset_reader: AssetReader,
    cancellation: CancellationToken | None,
    progress: ProgressReporter | None,
    policy: ImageOptimizationPolicy | None = None,
) -> tuple[tuple[AssetResource, ...], dict[str, AssetResource]]:
    """Read, optimize, and deduplicate every image reachable from the project."""

    selected_policy = policy or ImageOptimizationPolicy()
    expected_mime_types = _expected_mime_types(project)
    asset_ids = project.asset_ids
    read_assets: list[_ReadAsset] = []
    for asset_index, asset_id in enumerate(asset_ids, start=1):
        check_cancellation(cancellation)
        metadata = _read_asset_metadata(project, asset_reader, asset_id)
        expected_mime = expected_mime_types.get(asset_id)
        if expected_mime is not None and metadata.mime_type != expected_mime:
            raise InvalidAssetMetadataError(
                project.project_id,
                asset_id,
                f"MIME type {metadata.mime_type!r} does not match {expected_mime!r}",
            )
        data = _read_asset_bytes(project, asset_reader, asset_id, metadata)
        read_assets.append(
            _ReadAsset(
                asset_id=asset_id,
                mime_type=metadata.mime_type,
                data=data,
                source_hash=sha256(data).hexdigest(),
                is_cover=asset_id == project.cover_asset_id,
                asset_index=asset_index,
            )
        )
        report_progress(
            progress,
            ProgressUpdate(
                stage=ProgressStage.EXPORT,
                completed=asset_index,
                total=len(asset_ids),
                message=f"Read asset {asset_index} of {len(asset_ids)}",
            ),
        )

    # Identical source bytes are optimized once. A cover wins so its quality
    # preference is also used when the image is referenced by a page.
    optimized_by_source: dict[tuple[str, str], tuple[str, bytes]] = {}
    for asset in sorted(read_assets, key=lambda value: (not value.is_cover, value.asset_index)):
        source_key = (asset.source_hash, asset.mime_type)
        if source_key not in optimized_by_source:
            optimized_by_source[source_key] = optimize_image(
                asset.data,
                asset.mime_type,
                policy=selected_policy,
                is_cover=asset.is_cover,
            )

    grouped: dict[str, list[tuple[_ReadAsset, str, bytes]]] = {}
    for asset in read_assets:
        output_mime, output_data = optimized_by_source[(asset.source_hash, asset.mime_type)]
        content_hash = sha256(output_data).hexdigest()
        grouped.setdefault(content_hash, []).append((asset, output_mime, output_data))

    resources: list[AssetResource] = []
    resource_by_asset_id: dict[str, AssetResource] = {}
    for content_hash, members in grouped.items():
        canonical_asset, output_mime, output_data = min(
            members,
            key=lambda value: (not value[0].is_cover, value[0].asset_index),
        )
        extension = _MIME_EXTENSIONS.get(output_mime, ".img")
        if canonical_asset.is_cover:
            filename = "cover"
            manifest_id = "cover-image"
        else:
            filename = f"asset-{canonical_asset.asset_index:03d}"
            manifest_id = f"asset-{canonical_asset.asset_index:03d}"
        resource = AssetResource(
            asset_id=canonical_asset.asset_id,
            path=f"images/{filename}{extension}",
            mime_type=output_mime,
            data=output_data,
            manifest_id=manifest_id,
            content_hash=content_hash,
        )
        resources.append(resource)
        for asset, _member_mime, _member_data in members:
            resource_by_asset_id[asset.asset_id] = resource
    return tuple(resources), resource_by_asset_id


def optimize_image(
    data: bytes,
    mime_type: str,
    *,
    policy: ImageOptimizationPolicy | None = None,
    is_cover: bool = False,
) -> tuple[str, bytes]:
    """Optimize one image resource; vector and malformed payloads are preserved."""

    selected_policy = policy or ImageOptimizationPolicy()
    if mime_type not in _RASTER_MIME_TYPES:
        return mime_type, data

    try:
        with Image.open(BytesIO(data)) as source:
            source.load()
            if mime_type == "image/gif" and getattr(source, "n_frames", 1) > 1:
                return mime_type, data
            preserve_png = mime_type == "image/png" and (
                (selected_policy.preserve_alpha and _has_meaningful_alpha(source))
                or (
                    selected_policy.preserve_line_art
                    and _looks_like_line_art(source, selected_policy)
                )
                # A one-pixel/placeholder PNG is already smaller and more
                # faithful than a JPEG conversion; do not inflate it.
                or source.width * source.height <= 16
            )
            if preserve_png:
                image = source.convert("RGBA" if _has_alpha_channel(source) else "RGB")
                _resize_without_upscaling(image, selected_policy.max_longest_edge)
                return "image/png", _encode_png(image, selected_policy)

            image = source.convert("RGB")
            _resize_without_upscaling(image, selected_policy.max_longest_edge)
            quality = (
                selected_policy.cover_jpeg_quality
                if is_cover
                else selected_policy.jpeg_quality
            )
            return "image/jpeg", _encode_jpeg(image, quality)
    except (OSError, UnidentifiedImageError, ValueError):
        return mime_type, data


def _has_alpha_channel(image: Image.Image) -> bool:
    return "A" in image.getbands() or image.mode == "P" and "transparency" in image.info


def _has_meaningful_alpha(image: Image.Image) -> bool:
    if not _has_alpha_channel(image):
        return False
    alpha = image.convert("RGBA").getchannel("A")
    minimum, maximum = cast(tuple[int, int], alpha.getextrema())
    return minimum < 255 or maximum < 255


def _looks_like_line_art(image: Image.Image, policy: ImageOptimizationPolicy) -> bool:
    """Conservatively identify low-color art with visible hard edges."""

    preview = image.convert("RGB")
    preview.thumbnail((256, 256), Image.Resampling.BILINEAR)
    colors = preview.getcolors(maxcolors=policy.line_art_max_colors + 1)
    if colors is None or len(colors) > policy.line_art_max_colors:
        return False
    edges = preview.convert("L").filter(ImageFilter.FIND_EDGES)
    histogram = edges.histogram()
    edge_pixels = sum(histogram[48:])
    total_pixels = preview.width * preview.height
    return total_pixels > 0 and edge_pixels / total_pixels >= policy.line_art_min_edge_ratio


def _resize_without_upscaling(image: Image.Image, max_longest_edge: int) -> None:
    if max(image.width, image.height) <= max_longest_edge:
        return
    image.thumbnail((max_longest_edge, max_longest_edge), Image.Resampling.LANCZOS)


def _encode_png(image: Image.Image, policy: ImageOptimizationPolicy) -> bytes:
    output = BytesIO()
    image.save(
        output,
        format="PNG",
        optimize=True,
        compress_level=policy.png_compress_level,
    )
    return output.getvalue()


def _encode_jpeg(image: Image.Image, quality: int) -> bytes:
    output = BytesIO()
    image.save(
        output,
        format="JPEG",
        quality=quality,
        optimize=True,
        progressive=True,
    )
    return output.getvalue()


def _expected_mime_types(project: ConversionProject) -> dict[str, str]:
    expected: dict[str, str] = {}
    for page in project.page_analyses:
        for image in page.image_blocks:
            previous = expected.setdefault(image.asset_id, image.mime_type)
            if previous != image.mime_type:
                raise InvalidAssetMetadataError(
                    project.project_id,
                    image.asset_id,
                    "project references the asset with conflicting MIME types",
                )
    return expected


def _read_asset_metadata(
    project: ConversionProject,
    asset_reader: AssetReader,
    asset_id: str,
) -> AssetMetadata:
    try:
        metadata = asset_reader.metadata(asset_id)
    except FileNotFoundError as error:
        raise AssetNotFoundError(project.project_id, asset_id) from error
    except OSError as error:
        raise RepositoryError(
            f"could not read metadata for asset {asset_id!r}: {error}",
        ) from error
    if not isinstance(metadata, AssetMetadata):
        raise InvalidAssetMetadataError(
            project.project_id,
            asset_id,
            "metadata must return AssetMetadata",
        )
    if metadata.asset_id != asset_id:
        raise InvalidAssetMetadataError(
            project.project_id,
            asset_id,
            f"metadata identifies {metadata.asset_id!r}",
        )
    return metadata


def _read_asset_bytes(
    project: ConversionProject,
    asset_reader: AssetReader,
    asset_id: str,
    metadata: AssetMetadata,
) -> bytes:
    try:
        data = asset_reader.read(asset_id)
    except FileNotFoundError as error:
        raise AssetNotFoundError(project.project_id, asset_id) from error
    except OSError as error:
        raise RepositoryError(
            f"could not read asset {asset_id!r}: {error}",
        ) from error
    if type(data) is not bytes:
        raise InvalidAssetMetadataError(
            project.project_id,
            asset_id,
            "read must return bytes",
        )
    digest = sha256(data).hexdigest()
    if digest != metadata.sha256 or len(data) != metadata.size_bytes:
        raise AssetIntegrityError(
            project.project_id,
            asset_id,
            "read bytes do not match metadata",
        )
    return data


def _section_document_resources(
    project: ConversionProject,
    sections: tuple[ExportSection, ...],
) -> tuple[SectionDocuments, ...]:
    """Group chapter text for continuous flow while isolating fixed pages."""

    first_explicit_page = next(
        (section.start_page_index for section in sections if not section.automatic),
        None,
    )
    section_groups: list[SectionDocuments] = []
    for section in sections:
        documents: list[DocumentResource] = []
        reflowable_start: int | None = None
        reflowable_frontmatter = False
        for page_index in range(section.start_page_index, section.end_page_index + 1):
            fixed_layout = (
                project.page_analyses[page_index].effective_classification
                is PageClassification.IMAGE
            )
            frontmatter = first_explicit_page is not None and page_index < first_explicit_page
            if fixed_layout:
                if reflowable_start is not None:
                    documents.append(
                        _document_resource(
                            section,
                            reflowable_start,
                            page_index - 1,
                            fixed_layout=False,
                            frontmatter=reflowable_frontmatter,
                        )
                    )
                    reflowable_start = None
                documents.append(
                    _document_resource(
                        section,
                        page_index,
                        page_index,
                        fixed_layout=True,
                        frontmatter=frontmatter,
                    )
                )
                continue

            if reflowable_start is None:
                reflowable_start = page_index
                reflowable_frontmatter = frontmatter
            elif frontmatter != reflowable_frontmatter:
                documents.append(
                    _document_resource(
                        section,
                        reflowable_start,
                        page_index - 1,
                        fixed_layout=False,
                        frontmatter=reflowable_frontmatter,
                    )
                )
                reflowable_start = page_index
                reflowable_frontmatter = frontmatter

        if reflowable_start is not None:
            documents.append(
                _document_resource(
                    section,
                    reflowable_start,
                    section.end_page_index,
                    fixed_layout=False,
                    frontmatter=reflowable_frontmatter,
                )
            )
        section_groups.append(SectionDocuments(section=section, documents=tuple(documents)))
    return tuple(section_groups)


def _document_resource(
    section: ExportSection,
    start_page_index: int,
    end_page_index: int,
    *,
    fixed_layout: bool,
    frontmatter: bool,
) -> DocumentResource:
    return DocumentResource(
        manifest_id=f"section-{start_page_index + 1:03d}",
        href=f"chapters/section-{start_page_index + 1:03d}.xhtml",
        title=section.title,
        start_page_index=start_page_index,
        end_page_index=end_page_index,
        fixed_layout=fixed_layout,
        frontmatter=frontmatter,
    )


def _document_xhtml(
    project: ConversionProject,
    document: DocumentResource,
    pages: tuple[PageAnalysis, ...],
    resources: dict[str, AssetResource],
    language: str,
) -> bytes:
    if not pages:
        raise InvalidMetadataError("EPUB document must contain at least one page")
    fixed_layout = document.fixed_layout
    root = ET.Element(
        qualified_name(EPUB_XHTML_NAMESPACE, "html"),
        {
            qualified_name(XML_NAMESPACE, "lang"): language,
            "class": "fixed-layout" if fixed_layout else "reflowable",
        },
    )
    head = ET.SubElement(root, qualified_name(EPUB_XHTML_NAMESPACE, "head"))
    ET.SubElement(
        head,
        qualified_name(EPUB_XHTML_NAMESPACE, "title"),
    ).text = document.title
    ET.SubElement(head, qualified_name(EPUB_XHTML_NAMESPACE, "meta"), {"charset": "utf-8"})
    ET.SubElement(
        head,
        qualified_name(EPUB_XHTML_NAMESPACE, "meta"),
        {"name": "viewport", "content": _viewport_content(project, document)},
    )
    ET.SubElement(
        head,
        qualified_name(EPUB_XHTML_NAMESPACE, "link"),
        {"rel": "stylesheet", "type": "text/css", "href": "../styles.css"},
    )

    body_classes = ["fixed-layout" if fixed_layout else "reflowable"]
    if document.frontmatter:
        body_classes.append("frontmatter")
    body = ET.SubElement(
        root,
        qualified_name(EPUB_XHTML_NAMESPACE, "body"),
        {"class": " ".join(body_classes)},
    )
    main = ET.SubElement(body, qualified_name(EPUB_XHTML_NAMESPACE, "main"))
    for page in pages:
        page_classes = ["page"]
        if document.frontmatter:
            page_classes.append("frontmatter")
        page_element = ET.SubElement(
            main,
            qualified_name(EPUB_XHTML_NAMESPACE, "section"),
            {
                "id": _page_anchor(page.page_index),
                "class": " ".join(page_classes),
                "data-page-index": str(page.page_index),
                "aria-label": f"Page {page.page_index + 1}",
            },
        )
        _append_page_blocks(page_element, page, resources)
    return _serialize_xml(root, default_namespace=EPUB_XHTML_NAMESPACE)


def _append_page_blocks(
    page_element: ET.Element,
    page: PageAnalysis,
    resources: dict[str, AssetResource],
) -> None:
    for block in page.ordered_blocks:
        if isinstance(block, PageBreakBlock):
            continue
        if isinstance(block, TextBlock):
            if block.kind is TextBlockKind.HEADING:
                tag = "h2"
            else:
                tag = "p"
            element = ET.SubElement(page_element, qualified_name(EPUB_XHTML_NAMESPACE, tag))
            element.text = block.text
            continue
        if isinstance(block, ImageBlock):
            try:
                resource = resources[block.asset_id]
            except KeyError as error:
                raise InvalidMetadataError(
                    f"EPUB image block references an unprepared asset: {block.asset_id!r}"
                ) from error
            classes = ["full-page-image" if block.is_full_page else "illustration"]
            if block.bounds is not None and not block.is_full_page:
                classes.append("cropped-illustration")
            figure = ET.SubElement(
                page_element,
                qualified_name(EPUB_XHTML_NAMESPACE, "figure"),
                {"class": " ".join(classes)},
            )
            image_attributes = {
                "src": f"../{resource.path}",
                "alt": block.alt_text or f"Illustration on page {page.page_index + 1}",
            }
            if block.bounds is not None and not block.is_full_page:
                image_attributes["data-bounds"] = _format_bounds(block)
            ET.SubElement(
                figure,
                qualified_name(EPUB_XHTML_NAMESPACE, "img"),
                image_attributes,
            )


def _format_bounds(block: ImageBlock) -> str:
    assert block.bounds is not None
    return ",".join(
        f"{coordinate:g}"
        for coordinate in (
            block.bounds.left,
            block.bounds.top,
            block.bounds.right,
            block.bounds.bottom,
        )
    )


def _cover_xhtml(
    project: ConversionProject,
    resource: AssetResource,
    language: str,
) -> bytes:
    root = ET.Element(
        qualified_name(EPUB_XHTML_NAMESPACE, "html"),
        {
            qualified_name(XML_NAMESPACE, "lang"): language,
            "class": "fixed-layout",
        },
    )
    head = ET.SubElement(root, qualified_name(EPUB_XHTML_NAMESPACE, "head"))
    ET.SubElement(head, qualified_name(EPUB_XHTML_NAMESPACE, "title")).text = project.metadata.title
    ET.SubElement(head, qualified_name(EPUB_XHTML_NAMESPACE, "meta"), {"charset": "utf-8"})
    ET.SubElement(
        head,
        qualified_name(EPUB_XHTML_NAMESPACE, "meta"),
        {"name": "viewport", "content": _cover_viewport_content(project, resource.asset_id)},
    )
    ET.SubElement(
        head,
        qualified_name(EPUB_XHTML_NAMESPACE, "link"),
        {"rel": "stylesheet", "type": "text/css", "href": "styles.css"},
    )
    body = ET.SubElement(
        root,
        qualified_name(EPUB_XHTML_NAMESPACE, "body"),
        {"class": "cover fixed-layout"},
    )
    main = ET.SubElement(body, qualified_name(EPUB_XHTML_NAMESPACE, "main"))
    figure = ET.SubElement(
        main,
        qualified_name(EPUB_XHTML_NAMESPACE, "figure"),
        {"class": "cover-image"},
    )
    ET.SubElement(
        figure,
        qualified_name(EPUB_XHTML_NAMESPACE, "img"),
        {"src": resource.path, "alt": project.metadata.title},
    )
    return _serialize_xml(root, default_namespace=EPUB_XHTML_NAMESPACE)


def _nav_xhtml(
    project: ConversionProject,
    section_documents: tuple[SectionDocuments, ...],
    page_to_document: dict[int, tuple[DocumentResource, str]],
    language: str,
    *,
    has_cover: bool,
) -> bytes:
    root = ET.Element(
        qualified_name(EPUB_XHTML_NAMESPACE, "html"),
        {
            qualified_name(XML_NAMESPACE, "lang"): language,
            qualified_name(EPUB_NAMESPACE, "type"): "nav",
        },
    )
    head = ET.SubElement(root, qualified_name(EPUB_XHTML_NAMESPACE, "head"))
    ET.SubElement(head, qualified_name(EPUB_XHTML_NAMESPACE, "title")).text = "Navigation"
    ET.SubElement(head, qualified_name(EPUB_XHTML_NAMESPACE, "meta"), {"charset": "utf-8"})
    body = ET.SubElement(root, qualified_name(EPUB_XHTML_NAMESPACE, "body"))

    toc_nav = ET.SubElement(
        body,
        qualified_name(EPUB_XHTML_NAMESPACE, "nav"),
        {qualified_name(EPUB_NAMESPACE, "type"): "toc", "id": "toc"},
    )
    ET.SubElement(toc_nav, qualified_name(EPUB_XHTML_NAMESPACE, "h1")).text = "Contents"
    toc_list = ET.SubElement(toc_nav, qualified_name(EPUB_XHTML_NAMESPACE, "ol"))
    _append_toc_entries(toc_list, section_documents)

    page_nav = ET.SubElement(
        body,
        qualified_name(EPUB_XHTML_NAMESPACE, "nav"),
        {qualified_name(EPUB_NAMESPACE, "type"): "page-list", "id": "page-list"},
    )
    ET.SubElement(page_nav, qualified_name(EPUB_XHTML_NAMESPACE, "h2")).text = "Pages"
    page_list = ET.SubElement(page_nav, qualified_name(EPUB_XHTML_NAMESPACE, "ol"))
    for page_index in range(project.page_count):
        document, anchor = page_to_document[page_index]
        item = ET.SubElement(page_list, qualified_name(EPUB_XHTML_NAMESPACE, "li"))
        link = ET.SubElement(
            item,
            qualified_name(EPUB_XHTML_NAMESPACE, "a"),
            {"href": f"{document.href}#{anchor}"},
        )
        link.text = f"Page {page_index + 1}"

    if has_cover:
        _append_cover_landmark(body)
    return _serialize_xml(root, default_namespace=EPUB_XHTML_NAMESPACE)


def _append_cover_landmark(body: ET.Element) -> None:
    landmarks_nav = ET.SubElement(
        body,
        qualified_name(EPUB_XHTML_NAMESPACE, "nav"),
        {qualified_name(EPUB_NAMESPACE, "type"): "landmarks", "id": "landmarks"},
    )
    ET.SubElement(landmarks_nav, qualified_name(EPUB_XHTML_NAMESPACE, "h2")).text = "Landmarks"
    landmarks_list = ET.SubElement(
        landmarks_nav,
        qualified_name(EPUB_XHTML_NAMESPACE, "ol"),
    )
    cover_item = ET.SubElement(
        landmarks_list,
        qualified_name(EPUB_XHTML_NAMESPACE, "li"),
    )
    cover_link = ET.SubElement(
        cover_item,
        qualified_name(EPUB_XHTML_NAMESPACE, "a"),
        {
            qualified_name(EPUB_NAMESPACE, "type"): "cover",
            "href": "cover.xhtml",
        },
    )
    cover_link.text = "Cover"


def _append_toc_entries(
    root_list: ET.Element,
    section_documents: tuple[SectionDocuments, ...],
) -> None:
    current_level = 1
    lists: list[ET.Element] = [root_list]
    previous_item: ET.Element | None = None

    for section_group in section_documents:
        section = section_group.section
        first_document = section_group.documents[0]
        target_level = max(1, section.level)
        while target_level > current_level:
            if previous_item is None:
                break
            nested_list = ET.SubElement(
                previous_item,
                qualified_name(EPUB_XHTML_NAMESPACE, "ol"),
            )
            lists.append(nested_list)
            current_level += 1
        while target_level < current_level and len(lists) > 1:
            lists.pop()
            current_level -= 1

        item = ET.SubElement(lists[-1], qualified_name(EPUB_XHTML_NAMESPACE, "li"))
        link = ET.SubElement(
            item,
            qualified_name(EPUB_XHTML_NAMESPACE, "a"),
            {"href": f"{first_document.href}#{_page_anchor(section.start_page_index)}"},
        )
        link.text = section.title
        previous_item = item


def _package_opf(
    project: ConversionProject,
    resources: tuple[AssetResource, ...],
    documents: tuple[DocumentResource, ...],
    cover_resource: AssetResource | None,
    language: str,
    publication_date: str | None,
) -> bytes:
    ET.register_namespace("dc", DC_NAMESPACE)
    ET.register_namespace("dcterms", DCTERMS_NAMESPACE)
    ET.register_namespace("opf", EPUB_PACKAGE_NAMESPACE)
    root = ET.Element(
        qualified_name(EPUB_PACKAGE_NAMESPACE, "package"),
        {
            "version": "3.0",
            "unique-identifier": "pub-id",
            "prefix": "rendition: http://www.idpf.org/vocab/rendition/#",
            "xmlns:dcterms": DCTERMS_NAMESPACE,
        },
    )
    metadata = ET.SubElement(root, qualified_name(EPUB_PACKAGE_NAMESPACE, "metadata"))
    identifier_element = ET.SubElement(
        metadata,
        qualified_name(DC_NAMESPACE, "identifier"),
        {"id": "pub-id"},
    )
    identifier_element.text = _identifier_for(project)
    ET.SubElement(metadata, qualified_name(DC_NAMESPACE, "title")).text = project.metadata.title
    ET.SubElement(metadata, qualified_name(DC_NAMESPACE, "language")).text = language
    for index, author in enumerate(project.metadata.authors, start=1):
        creator = ET.SubElement(
            metadata,
            qualified_name(DC_NAMESPACE, "creator"),
            {"id": f"creator-{index}"},
        )
        creator.text = author
        ET.SubElement(
            metadata,
            qualified_name(EPUB_PACKAGE_NAMESPACE, "meta"),
            {
                "refines": f"#creator-{index}",
                "property": "role",
                "scheme": "marc:relators",
            },
        ).text = "aut"
    if project.source_path is not None:
        ET.SubElement(metadata, qualified_name(DC_NAMESPACE, "source")).text = project.source_path
    if project.metadata.publisher is not None:
        ET.SubElement(metadata, qualified_name(DC_NAMESPACE, "publisher")).text = (
            project.metadata.publisher
        )
    if project.metadata.description is not None:
        ET.SubElement(metadata, qualified_name(DC_NAMESPACE, "description")).text = (
            project.metadata.description
        )
    for subject in project.metadata.subjects:
        ET.SubElement(metadata, qualified_name(DC_NAMESPACE, "subject")).text = subject
    if project.metadata.rights is not None:
        ET.SubElement(metadata, qualified_name(DC_NAMESPACE, "rights")).text = project.metadata.rights
    if publication_date is not None:
        ET.SubElement(metadata, qualified_name(DC_NAMESPACE, "date")).text = publication_date
    ET.SubElement(
        metadata,
        qualified_name(EPUB_PACKAGE_NAMESPACE, "meta"),
        {"property": "dcterms:modified"},
    ).text = _modified_timestamp(project)
    if cover_resource is not None:
        ET.SubElement(
            metadata,
            qualified_name(EPUB_PACKAGE_NAMESPACE, "meta"),
            {"name": "cover", "content": cover_resource.manifest_id},
        )
    if documents and all(document.fixed_layout for document in documents):
        ET.SubElement(
            metadata,
            qualified_name(EPUB_PACKAGE_NAMESPACE, "meta"),
            {"property": "rendition:layout"},
        ).text = "pre-paginated"

    manifest = ET.SubElement(root, qualified_name(EPUB_PACKAGE_NAMESPACE, "manifest"))
    ET.SubElement(
        manifest,
        qualified_name(EPUB_PACKAGE_NAMESPACE, "item"),
        {"id": "css", "href": "styles.css", "media-type": "text/css"},
    )
    ET.SubElement(
        manifest,
        qualified_name(EPUB_PACKAGE_NAMESPACE, "item"),
        {
            "id": "nav",
            "href": "nav.xhtml",
            "media-type": "application/xhtml+xml",
            "properties": "nav",
        },
    )
    if cover_resource is not None:
        ET.SubElement(
            manifest,
            qualified_name(EPUB_PACKAGE_NAMESPACE, "item"),
            {
                "id": "cover-page",
                "href": "cover.xhtml",
                "media-type": "application/xhtml+xml",
            },
        )
    for resource in resources:
        attributes = {
            "id": resource.manifest_id,
            "href": resource.path,
            "media-type": resource.mime_type,
        }
        if cover_resource is not None and resource.manifest_id == cover_resource.manifest_id:
            attributes["properties"] = "cover-image"
        ET.SubElement(manifest, qualified_name(EPUB_PACKAGE_NAMESPACE, "item"), attributes)
    for document in documents:
        ET.SubElement(
            manifest,
            qualified_name(EPUB_PACKAGE_NAMESPACE, "item"),
            {
                "id": document.manifest_id,
                "href": document.href,
                "media-type": "application/xhtml+xml",
            },
        )

    spine = ET.SubElement(root, qualified_name(EPUB_PACKAGE_NAMESPACE, "spine"))
    if cover_resource is not None:
        ET.SubElement(
            spine,
            qualified_name(EPUB_PACKAGE_NAMESPACE, "itemref"),
            {
                "idref": "cover-page",
                "linear": "no",
                "properties": "rendition:layout-pre-paginated",
            },
        )
    for document in documents:
        itemref_attributes = {"idref": document.manifest_id}
        if document.fixed_layout:
            spread_position = (
                "page-spread-left"
                if document.start_page_index % 2 == 0
                else "page-spread-right"
            )
            itemref_attributes["properties"] = (
                f"rendition:layout-pre-paginated {spread_position}"
            )
        ET.SubElement(
            spine,
            qualified_name(EPUB_PACKAGE_NAMESPACE, "itemref"),
            itemref_attributes,
        )
    return _serialize_xml(root, default_namespace=EPUB_PACKAGE_NAMESPACE)


def _container_xml() -> bytes:
    root = ET.Element(
        qualified_name(EPUB_CONTAINER_NAMESPACE, "container"),
        {"version": "1.0"},
    )
    rootfiles = ET.SubElement(root, qualified_name(EPUB_CONTAINER_NAMESPACE, "rootfiles"))
    ET.SubElement(
        rootfiles,
        qualified_name(EPUB_CONTAINER_NAMESPACE, "rootfile"),
        {
            "full-path": "OEBPS/content.opf",
            "media-type": "application/oebps-package+xml",
        },
    )
    return _serialize_xml(root, default_namespace=EPUB_CONTAINER_NAMESPACE)


def _identifier_for(project: ConversionProject) -> str:
    if project.metadata.identifier is not None:
        return project.metadata.identifier.strip()
    return f"urn:pdf-to-epub:{safe_asset_identifier(project.project_id)}"


def _modified_timestamp(project: ConversionProject) -> str:
    if project.source_fingerprint is None:
        return "1970-01-01T00:00:00Z"
    try:
        value = datetime.fromtimestamp(
            project.source_fingerprint.modified_time_ns / 1_000_000_000,
            tz=UTC,
        )
    except (OverflowError, OSError, ValueError):
        value = datetime(1970, 1, 1, tzinfo=UTC)
    return value.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _page_anchor(page_index: int) -> str:
    return f"page-{page_index + 1:04d}"


def _viewport_content(project: ConversionProject, document: DocumentResource) -> str:
    if not document.fixed_layout:
        return "width=device-width, initial-scale=1"
    return _fixed_viewport_content(project.page_analyses[document.page_index])


def _cover_viewport_content(project: ConversionProject, cover_asset_id: str) -> str:
    for page in project.page_analyses:
        if any(image.asset_id == cover_asset_id for image in page.image_blocks):
            return _fixed_viewport_content(page)
    return _format_numeric_viewport(_DEFAULT_FIXED_VIEWPORT_WIDTH, _DEFAULT_FIXED_VIEWPORT_HEIGHT)


def _fixed_viewport_content(page: PageAnalysis) -> str:
    width = page.page_width or _DEFAULT_FIXED_VIEWPORT_WIDTH
    height = page.page_height or _DEFAULT_FIXED_VIEWPORT_HEIGHT
    return _format_numeric_viewport(width, height)


def _format_numeric_viewport(width: float, height: float) -> str:
    return f"width={width:g}, height={height:g}"


def _serialize_xml(root: ET.Element, *, default_namespace: str) -> bytes:
    ET.register_namespace("", default_namespace)
    ET.register_namespace("epub", EPUB_NAMESPACE)
    ET.register_namespace("dc", DC_NAMESPACE)
    ET.register_namespace("dcterms", DCTERMS_NAMESPACE)
    ET.register_namespace("opf", EPUB_PACKAGE_NAMESPACE)
    return cast(bytes, ET.tostring(root, encoding="utf-8", xml_declaration=True))
