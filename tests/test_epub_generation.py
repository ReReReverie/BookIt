"""Acceptance coverage for EPUB generation, validation, and replacement safety."""

from __future__ import annotations

import base64
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from pdf_to_epub_converter.domain import (
    AssetMetadata,
    BookMetadata,
    BoundingBox,
    ChapterDefinition,
    ConversionProject,
    ExportOptions,
    HeadingBlock,
    ImageBlock,
    OperationErrorCode,
    OperationStatus,
    PageAnalysis,
    PageBreakBlock,
    PageClassification,
    ParagraphBlock,
    ProjectWarning,
    SourceFingerprint,
    TextBlock,
)
from pdf_to_epub_converter.domain.contracts import compute_asset_metadata
from pdf_to_epub_converter.domain.models import ValidationIssue
from pdf_to_epub_converter.epub import EpubExporter, EpubStructuralValidator

PNG_DATA = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
XHTML_NAMESPACE = "http://www.w3.org/1999/xhtml"
EPUB_NAMESPACE = "http://www.idpf.org/2007/ops"
OPF_NAMESPACE = "http://www.idpf.org/2007/opf"
DC_NAMESPACE = "http://purl.org/dc/elements/1.1/"
XML_NAMESPACE = "http://www.w3.org/XML/1998/namespace"


@dataclass
class MemoryAssetReader:
    project_id: str
    assets: dict[str, tuple[AssetMetadata, bytes]]

    def exists(self, asset_id: str) -> bool:
        return asset_id in self.assets

    def metadata(self, asset_id: str) -> AssetMetadata:
        try:
            return self.assets[asset_id][0]
        except KeyError as error:
            raise FileNotFoundError(asset_id) from error

    def read(self, asset_id: str) -> bytes:
        try:
            return self.assets[asset_id][1]
        except KeyError as error:
            raise FileNotFoundError(asset_id) from error


class CancelOnCall:
    def __init__(self, cancel_on_call: int) -> None:
        self.cancel_on_call = cancel_on_call
        self.calls = 0

    @property
    def is_cancelled(self) -> bool:
        return False

    def raise_if_cancelled(self) -> None:
        self.calls += 1
        if self.calls >= self.cancel_on_call:
            from pdf_to_epub_converter.domain import CancellationRequested

            raise CancellationRequested()


class FindingValidator:
    def __init__(self, issue: ValidationIssue) -> None:
        self.issue = issue
        self.archive_path: str | None = None

    def validate(self, archive_path: str, *, progress: object = None, cancellation: object = None):
        del progress, cancellation
        self.archive_path = archive_path
        return (self.issue,)


class CancellingValidator:
    def __init__(self, token: CancelOnCall) -> None:
        self.token = token
        self.archive_path: str | None = None

    def validate(self, archive_path: str, *, progress: object = None, cancellation: object = None):
        del progress, cancellation
        self.archive_path = archive_path
        self.token.raise_if_cancelled()
        return ()


def source_fingerprint() -> SourceFingerprint:
    return SourceFingerprint("book.pdf", 12, 1_700_000_000_000_000_000, "a" * 64)


def metadata(
    title: str = "Test book",
    *,
    cover_asset_id: str | None = None,
    language: str = "en",
    published_date: str | None = None,
) -> BookMetadata:
    return BookMetadata(
        title=title,
        authors=("Test Author",),
        language=language,
        identifier="urn:test:book",
        cover_asset_id=cover_asset_id,
        published_date=published_date,
    )


def text_page(page_index: int, text: str = "Selectable & text") -> PageAnalysis:
    return PageAnalysis(
        page_index=page_index,
        classification=PageClassification.TEXT,
        content_blocks=[
            HeadingBlock(f"Heading {page_index + 1}", reading_order=0),
            ParagraphBlock(text, reading_order=1),
        ],
        page_width=600,
        page_height=800,
    )


def image_page(
    page_index: int,
    asset_id: str,
    *,
    alt_text: str | None = None,
    landscape: bool = False,
    page_width: float | None = None,
    page_height: float | None = None,
) -> PageAnalysis:
    return PageAnalysis(
        page_index=page_index,
        classification=PageClassification.IMAGE,
        content_blocks=[
            ImageBlock(
                asset_id,
                is_full_page=True,
                mime_type="image/png",
                alt_text=alt_text,
                reading_order=0,
            ),
            PageBreakBlock(reading_order=1),
        ],
        warnings=[
            ProjectWarning("no_text_layer", "No text layer was available.", page_index=page_index)
        ],
        page_width=page_width if page_width is not None else (1200 if landscape else 600),
        page_height=page_height if page_height is not None else (600 if landscape else 800),
        has_text_layer=False,
    )


def asset(asset_id: str, data: bytes = PNG_DATA) -> tuple[AssetMetadata, bytes]:
    return compute_asset_metadata(asset_id, data, "image/png"), data


def sized_png(width: int, height: int) -> bytes:
    """Return a valid RGB PNG with dimensions useful for viewport assertions."""

    output = BytesIO()
    with Image.new("RGB", (width, height), (32, 64, 96)) as image:
        image.save(output, format="PNG")
    return output.getvalue()


def complete_project(
    project_id: str,
    pages: list[PageAnalysis],
    *,
    chapters: list[ChapterDefinition] | None = None,
    book_metadata: BookMetadata | None = None,
) -> ConversionProject:
    return ConversionProject(
        project_id=project_id,
        source_path="book.pdf",
        source_fingerprint=source_fingerprint(),
        metadata=book_metadata or metadata(),
        page_analyses=pages,
        chapters=chapters or (),
        analysis_complete=True,
    )


def reader_for(
    project: ConversionProject, *asset_values: tuple[AssetMetadata, bytes]
) -> MemoryAssetReader:
    return MemoryAssetReader(
        project.project_id,
        {metadata.asset_id: (metadata, data) for metadata, data in asset_values},
    )


def export_with_real_validator(
    project: ConversionProject,
    reader: MemoryAssetReader,
    output_path: Path,
):
    return EpubExporter().export(
        project,
        ExportOptions(str(output_path)),
        reader,
        EpubStructuralValidator(),
    )


def write_minimal_epub(
    archive_path: Path,
    *,
    language: str = "en",
    spine_itemref: str | None = None,
    publication_metadata: str = "",
) -> None:
    """Write a coherent EPUB fixture with caller-controlled package defects."""

    container = b"""<?xml version="1.0" encoding="utf-8"?>
<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf"
              media-type="application/oebps-package+xml" />
  </rootfiles>
</container>
"""
    chapter_manifest = ""
    chapter = None
    if spine_itemref is not None:
        chapter_manifest = """
    <item id="chapter" href="chapter.xhtml" media-type="application/xhtml+xml" />"""
        chapter = b"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en">
  <head><title>Chapter</title></head>
  <body><section id="page-0001"><p>Text</p></section></body>
</html>
"""
    spine_content = spine_itemref or ""
    package = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf"
         version="3.0"
         unique-identifier="pub-id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="pub-id">urn:test:empty-spine</dc:identifier>
    <dc:title>Empty spine fixture</dc:title>
    <dc:language>{language}</dc:language>
    <dc:creator>Test Author</dc:creator>
    <dc:source>book.pdf</dc:source>
    {publication_metadata}
    <meta property="dcterms:modified">2026-08-14T00:00:00Z</meta>
  </metadata>
  <manifest>
    <item id="nav"
          href="nav.xhtml"
          media-type="application/xhtml+xml"
          properties="nav" />{chapter_manifest}
  </manifest>
  <spine>{spine_content}</spine>
</package>
""".encode()
    navigation = b"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"
      xmlns:epub="http://www.idpf.org/2007/ops">
  <head><title>Navigation</title></head>
  <body>
    <nav epub:type="toc"><h1>Contents</h1><ol /></nav>
    <nav epub:type="page-list"><h2>Pages</h2><ol /></nav>
  </body>
</html>
"""

    with zipfile.ZipFile(archive_path, mode="w") as archive:
        mimetype = zipfile.ZipInfo("mimetype")
        mimetype.compress_type = zipfile.ZIP_STORED
        archive.writestr(mimetype, b"application/epub+zip")
        archive.writestr("META-INF/container.xml", container)
        archive.writestr("OEBPS/content.opf", package)
        archive.writestr("OEBPS/nav.xhtml", navigation)
        if chapter is not None:
            archive.writestr("OEBPS/chapter.xhtml", chapter)


def rewrite_archive_member(
    source_path: Path,
    destination_path: Path,
    member_path: str,
    replacement: bytes,
) -> None:
    """Copy an EPUB while replacing exactly one archive member."""

    members: list[tuple[zipfile.ZipInfo, bytes]] = []
    with zipfile.ZipFile(source_path) as source:
        for entry in source.infolist():
            data = replacement if entry.filename == member_path else source.read(entry)
            members.append((entry, data))
    with zipfile.ZipFile(destination_path, mode="w") as destination:
        for entry, data in members:
            destination.writestr(entry, data)


def write_reachability_graph_epub(
    archive_path: Path,
    *,
    nav_targets: tuple[str, ...] = (),
    linear_targets: tuple[str, ...] = (),
    cover_targets: tuple[str, ...] = (),
    bridge_targets: tuple[str, ...] | None = None,
) -> None:
    """Write an EPUB whose XHTML links exercise rooted reachability."""

    container = b"""<?xml version="1.0" encoding="utf-8"?>
<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf"
              media-type="application/oebps-package+xml" />
  </rootfiles>
</container>
"""
    bridge_manifest = ""
    bridge_itemref = ""
    if bridge_targets is not None:
        bridge_manifest = (
            '<item id="bridge" href="bridge.xhtml" media-type="application/xhtml+xml" />'
        )
        bridge_itemref = '<itemref idref="bridge" linear="no" />'
    package = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf"
         version="3.0"
         unique-identifier="pub-id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="pub-id">urn:test:reachability</dc:identifier>
    <dc:title>Reachability fixture</dc:title>
    <dc:language>en</dc:language>
    <dc:creator>Test Author</dc:creator>
    <dc:source>book.pdf</dc:source>
    <meta property="dcterms:modified">2026-08-14T00:00:00Z</meta>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav" />
    <item id="linear" href="linear.xhtml" media-type="application/xhtml+xml" />
    <item id="cover" href="cover.xhtml" media-type="application/xhtml+xml" />
    {bridge_manifest}
  </manifest>
  <spine>
    <itemref idref="linear" />
    <itemref idref="cover" linear="no" />
    {bridge_itemref}
  </spine>
</package>
""".encode()
    navigation = _reachability_navigation(nav_targets)
    linear_document = _linked_xhtml("Linear root", linear_targets)
    cover_document = _linked_xhtml("Non-linear cover", cover_targets)

    with zipfile.ZipFile(archive_path, mode="w") as archive:
        mimetype = zipfile.ZipInfo("mimetype")
        mimetype.compress_type = zipfile.ZIP_STORED
        archive.writestr(mimetype, b"application/epub+zip")
        archive.writestr("META-INF/container.xml", container)
        archive.writestr("OEBPS/content.opf", package)
        archive.writestr("OEBPS/nav.xhtml", navigation)
        archive.writestr("OEBPS/linear.xhtml", linear_document)
        archive.writestr("OEBPS/cover.xhtml", cover_document)
        if bridge_targets is not None:
            archive.writestr(
                "OEBPS/bridge.xhtml",
                _linked_xhtml("Unreachable bridge", bridge_targets),
            )


def _reachability_navigation(targets: tuple[str, ...]) -> bytes:
    landmark_items = _link_list_items(targets)
    landmarks = ""
    if targets:
        landmarks = f"""
    <nav epub:type="landmarks"><h2>Landmarks</h2><ol>{landmark_items}</ol></nav>"""
    return f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"
      xmlns:epub="http://www.idpf.org/2007/ops"
      xml:lang="en">
  <head><title>Navigation</title></head>
  <body>
    <nav epub:type="toc"><h1>Contents</h1><ol><li><a href="linear.xhtml#root">Text</a></li></ol></nav>
    <nav epub:type="page-list"><h2>Pages</h2><ol /></nav>{landmarks}
  </body>
</html>
""".encode()


def _linked_xhtml(title: str, targets: tuple[str, ...]) -> bytes:
    links = _link_list_items(targets)
    return f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en">
  <head><title>{title}</title></head>
  <body><section id="root"><h1>{title}</h1><ul>{links}</ul></section></body>
</html>
""".encode()


def _link_list_items(targets: tuple[str, ...]) -> str:
    items: list[str] = []
    for index, target in enumerate(targets, start=1):
        items.append(f'<li><a href="{target}">Link {index}</a></li>')
    return "".join(items)


def test_text_project_has_selectable_xhtml_and_deterministic_gap_navigation(tmp_path: Path) -> None:
    project = complete_project(
        "text-project",
        [text_page(index) for index in range(4)],
        chapters=[
            ChapterDefinition("Chapter One", 1, 1, chapter_id="one"),
            ChapterDefinition("Chapter Three", 3, 3, chapter_id="three"),
        ],
    )
    output = tmp_path / "text.epub"

    result = export_with_real_validator(project, reader_for(project), output)

    assert result.status is OperationStatus.COMPLETED
    assert result.output_committed is True
    assert EpubStructuralValidator().validate(str(output)) == ()
    with zipfile.ZipFile(output) as archive:
        assert archive.namelist()[:3] == ["mimetype", "META-INF/container.xml", "OEBPS/content.opf"]
        assert archive.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
        chapter = archive.read("OEBPS/chapters/section-001.xhtml")
        assert b"Selectable &amp; text" in chapter
        assert b"<h2>Heading 1</h2>" in chapter
        nav = ET.fromstring(archive.read("OEBPS/nav.xhtml"))
        links = [element.attrib["href"] for element in nav.iter(f"{{{XHTML_NAMESPACE}}}a")]
        assert links == [
            "chapters/section-001.xhtml#page-0001",
            "chapters/section-002.xhtml#page-0002",
            "chapters/section-003.xhtml#page-0003",
            "chapters/section-004.xhtml#page-0004",
            "chapters/section-001.xhtml#page-0001",
            "chapters/section-002.xhtml#page-0002",
            "chapters/section-003.xhtml#page-0003",
            "chapters/section-004.xhtml#page-0004",
        ]
        toc = next(
            element
            for element in nav.iter(f"{{{XHTML_NAMESPACE}}}nav")
            if element.attrib[f"{{{EPUB_NAMESPACE}}}type"] == "toc"
        )
        assert [element.text for element in toc.iter(f"{{{XHTML_NAMESPACE}}}a")] == [
            "Untitled",
            "Chapter One",
            "Untitled",
            "Chapter Three",
        ]


def test_image_fallback_body_is_reflowable_while_cover_remains_fixed_layout(
    tmp_path: Path,
) -> None:
    project = complete_project(
        "image-project",
        [image_page(0, "cover", landscape=True)],
        book_metadata=metadata(cover_asset_id="cover"),
    )
    output = tmp_path / "image.epub"

    result = export_with_real_validator(project, reader_for(project, asset("cover")), output)

    assert result.succeeded
    assert EpubStructuralValidator().validate(str(output)) == ()
    with zipfile.ZipFile(output) as archive:
        opf = archive.read("OEBPS/content.opf")
        package = ET.fromstring(opf)
        chapter = ET.fromstring(archive.read("OEBPS/chapters/section-001.xhtml"))
        cover = ET.fromstring(archive.read("OEBPS/cover.xhtml"))
        navigation = ET.fromstring(archive.read("OEBPS/nav.xhtml"))
        assert b'properties="cover-image"' in opf
        assert b'name="cover"' in opf
        assert b'property="rendition:layout">pre-paginated' not in opf
        assert b'properties="rendition:layout-pre-paginated"' in opf
        assert chapter.attrib["class"] == "reflowable"
        chapter_body = chapter.find(f"{{{XHTML_NAMESPACE}}}body")
        assert chapter_body is not None
        assert chapter_body.attrib["class"] == "reflowable"
        chapter_viewport = next(
            element
            for element in chapter.iter(f"{{{XHTML_NAMESPACE}}}meta")
            if element.attrib.get("name") == "viewport"
        )
        assert chapter_viewport.attrib["content"] == "width=device-width, initial-scale=1"
        chapter_image = chapter.find(f".//{{{XHTML_NAMESPACE}}}img")
        assert chapter_image is not None
        assert chapter_image.attrib["src"] == "../images/cover.png"
        assert "OEBPS/cover.xhtml" in archive.namelist()
        cover_viewport = next(
            element
            for element in cover.iter(f"{{{XHTML_NAMESPACE}}}meta")
            if element.attrib.get("name") == "viewport"
        )
        assert cover_viewport.attrib["content"] == "width=1200, height=600"
        spine = package.find(f"{{{OPF_NAMESPACE}}}spine")
        assert spine is not None
        cover_itemref = next(
            itemref
            for itemref in spine.findall(f"{{{OPF_NAMESPACE}}}itemref")
            if itemref.attrib.get("idref") == "cover-page"
        )
        assert cover_itemref.attrib == {
            "idref": "cover-page",
            "linear": "no",
            "properties": "rendition:layout-pre-paginated",
        }
        body_itemref = next(
            itemref
            for itemref in spine.findall(f"{{{OPF_NAMESPACE}}}itemref")
            if itemref.attrib.get("idref") == "section-001"
        )
        assert body_itemref.attrib == {"idref": "section-001"}
        landmarks = next(
            element
            for element in navigation.iter(f"{{{XHTML_NAMESPACE}}}nav")
            if element.attrib.get(f"{{{EPUB_NAMESPACE}}}type") == "landmarks"
        )
        cover_link = next(landmarks.iter(f"{{{XHTML_NAMESPACE}}}a"))
        assert cover_link.attrib == {
            f"{{{EPUB_NAMESPACE}}}type": "cover",
            "href": "cover.xhtml",
        }
        assert cover_link.text == "Cover"


def test_standalone_cover_is_exported_with_image_viewport_and_landmark(
    tmp_path: Path,
) -> None:
    cover_data = sized_png(901, 1401)
    project = complete_project(
        "standalone-cover-project",
        [text_page(0, "Body text remains selectable")],
        book_metadata=metadata(cover_asset_id="custom-cover"),
    )
    output = tmp_path / "standalone-cover.epub"

    result = export_with_real_validator(
        project,
        reader_for(project, asset("custom-cover", cover_data)),
        output,
    )

    assert result.succeeded
    assert EpubStructuralValidator().validate(str(output)) == ()
    with zipfile.ZipFile(output) as archive:
        names = archive.namelist()
        assert "OEBPS/cover.xhtml" in names
        assert "OEBPS/chapters/section-001.xhtml" in names
        chapter = archive.read("OEBPS/chapters/section-001.xhtml")
        assert b"Body text remains selectable" in chapter
        assert b"custom-cover" not in chapter

        package = ET.fromstring(archive.read("OEBPS/content.opf"))
        manifest = package.find(f"{{{OPF_NAMESPACE}}}manifest")
        spine = package.find(f"{{{OPF_NAMESPACE}}}spine")
        assert manifest is not None
        assert spine is not None
        cover_image = next(
            item
            for item in manifest.findall(f"{{{OPF_NAMESPACE}}}item")
            if "cover-image" in item.attrib.get("properties", "").split()
        )
        assert cover_image.attrib["media-type"] in {"image/jpeg", "image/png"}
        assert cover_image.attrib["href"].startswith("images/cover.")
        cover_page = next(
            item
            for item in manifest.findall(f"{{{OPF_NAMESPACE}}}item")
            if item.attrib.get("id") == "cover-page"
        )
        assert cover_page.attrib == {
            "id": "cover-page",
            "href": "cover.xhtml",
            "media-type": "application/xhtml+xml",
        }
        cover_itemref = next(
            itemref
            for itemref in spine.findall(f"{{{OPF_NAMESPACE}}}itemref")
            if itemref.attrib.get("idref") == "cover-page"
        )
        assert cover_itemref.attrib == {
            "idref": "cover-page",
            "linear": "no",
            "properties": "rendition:layout-pre-paginated",
        }

        cover = ET.fromstring(archive.read("OEBPS/cover.xhtml"))
        viewport = next(
            element
            for element in cover.iter(f"{{{XHTML_NAMESPACE}}}meta")
            if element.attrib.get("name") == "viewport"
        )
        assert viewport.attrib["content"] == "width=901, height=1401"
        cover_image_href = cover.find(
            f".//{{{XHTML_NAMESPACE}}}img"
        )
        assert cover_image_href is not None
        assert cover_image_href.attrib["src"] == cover_image.attrib["href"]

        navigation = ET.fromstring(archive.read("OEBPS/nav.xhtml"))
        landmarks = next(
            element
            for element in navigation.iter(f"{{{XHTML_NAMESPACE}}}nav")
            if element.attrib.get(f"{{{EPUB_NAMESPACE}}}type") == "landmarks"
        )
        cover_link = next(landmarks.iter(f"{{{XHTML_NAMESPACE}}}a"))
        assert cover_link.attrib == {
            f"{{{EPUB_NAMESPACE}}}type": "cover",
            "href": "cover.xhtml",
        }


def test_validator_reports_unreachable_nonlinear_cover(tmp_path: Path) -> None:
    project = complete_project(
        "unreachable-cover-project",
        [image_page(0, "cover")],
        book_metadata=metadata(cover_asset_id="cover"),
    )
    valid_output = tmp_path / "valid-cover.epub"
    invalid_output = tmp_path / "unreachable-cover.epub"
    result = export_with_real_validator(
        project,
        reader_for(project, asset("cover")),
        valid_output,
    )
    assert result.succeeded

    with zipfile.ZipFile(valid_output) as archive:
        navigation = ET.fromstring(archive.read("OEBPS/nav.xhtml"))
    body = navigation.find(f"{{{XHTML_NAMESPACE}}}body")
    assert body is not None
    landmark = next(
        element
        for element in body.findall(f"{{{XHTML_NAMESPACE}}}nav")
        if element.attrib.get(f"{{{EPUB_NAMESPACE}}}type") == "landmarks"
    )
    body.remove(landmark)
    ET.register_namespace("", XHTML_NAMESPACE)
    ET.register_namespace("epub", EPUB_NAMESPACE)
    rewritten_navigation = ET.tostring(
        navigation,
        encoding="utf-8",
        xml_declaration=True,
    )
    rewrite_archive_member(
        valid_output,
        invalid_output,
        "OEBPS/nav.xhtml",
        rewritten_navigation,
    )

    issues = EpubStructuralValidator().validate(str(invalid_output))

    assert (
        ValidationIssue(
            "spine_nonlinear_unreachable",
            "non-linear spine document must be reachable through an XHTML hyperlink",
            "OEBPS/cover.xhtml",
        )
        in issues
    )


@pytest.mark.parametrize(
    (
        "nav_targets",
        "linear_targets",
        "cover_targets",
        "bridge_targets",
        "expected_unreachable",
    ),
    [
        (("cover.xhtml",), (), (), None, ()),
        ((), ("cover.xhtml",), (), None, ()),
        ((), (), ("cover.xhtml",), None, ("OEBPS/cover.xhtml",)),
        (
            (),
            (),
            (),
            ("cover.xhtml",),
            ("OEBPS/bridge.xhtml", "OEBPS/cover.xhtml"),
        ),
    ],
    ids=[
        "landmark-root",
        "linear-spine-root",
        "self-link-only",
        "unreachable-chain",
    ],
)
def test_nonlinear_spine_reachability_uses_rooted_document_graph(
    tmp_path: Path,
    nav_targets: tuple[str, ...],
    linear_targets: tuple[str, ...],
    cover_targets: tuple[str, ...],
    bridge_targets: tuple[str, ...] | None,
    expected_unreachable: tuple[str, ...],
) -> None:
    archive_path = tmp_path / "reachability.epub"
    write_reachability_graph_epub(
        archive_path,
        nav_targets=nav_targets,
        linear_targets=linear_targets,
        cover_targets=cover_targets,
        bridge_targets=bridge_targets,
    )

    issues = EpubStructuralValidator().validate(str(archive_path))
    unreachable_paths = tuple(
        sorted(
            issue.path
            for issue in issues
            if issue.code == "spine_nonlinear_unreachable" and issue.path is not None
        )
    )

    assert unreachable_paths == expected_unreachable


def test_all_image_section_creates_one_reflowable_spine_document_per_page(
    tmp_path: Path,
) -> None:
    pages = [
        image_page(0, "page-one", page_width=600, page_height=800),
        image_page(1, "page-two", page_width=1200, page_height=600),
        image_page(2, "page-three", page_width=700, page_height=900),
    ]
    project = complete_project(
        "multipage-fixed-project",
        pages,
        chapters=[ChapterDefinition("Fixed chapter", 0, 2)],
    )
    output = tmp_path / "multipage-fixed.epub"

    result = export_with_real_validator(
        project,
        reader_for(
            project,
            asset("page-one"),
            asset("page-two"),
            asset("page-three"),
        ),
        output,
    )

    assert result.succeeded
    assert EpubStructuralValidator().validate(str(output)) == ()
    with zipfile.ZipFile(output) as archive:
        package = ET.fromstring(archive.read("OEBPS/content.opf"))
        manifest = package.find(f"{{{OPF_NAMESPACE}}}manifest")
        spine = package.find(f"{{{OPF_NAMESPACE}}}spine")
        assert manifest is not None
        assert spine is not None

        manifest_hrefs = {
            item.attrib["id"]: item.attrib["href"]
            for item in manifest.findall(f"{{{OPF_NAMESPACE}}}item")
        }
        itemrefs = spine.findall(f"{{{OPF_NAMESPACE}}}itemref")
        assert len(itemrefs) == 3
        assert [itemref.attrib for itemref in itemrefs] == [
            {"idref": "section-001"},
            {"idref": "section-002"},
            {"idref": "section-003"},
        ]
        metadata_element = package.find(f"{{{OPF_NAMESPACE}}}metadata")
        assert metadata_element is not None
        assert not any(
            element.attrib.get("property") == "rendition:layout"
            for element in metadata_element
        )

        document_hrefs: list[str] = []
        for itemref in itemrefs:
            document_href = manifest_hrefs[itemref.attrib["idref"]]
            document_hrefs.append(document_href)
            document = ET.fromstring(archive.read(f"OEBPS/{document_href}"))
            page_sections = document.findall(f".//{{{XHTML_NAMESPACE}}}section[@class='page']")
            assert len(page_sections) == 1
            viewport = next(
                element
                for element in document.iter(f"{{{XHTML_NAMESPACE}}}meta")
                if element.attrib.get("name") == "viewport"
            )
            assert viewport.attrib["content"] == "width=device-width, initial-scale=1"
            assert document.attrib["class"] == "reflowable"
            body = document.find(f"{{{XHTML_NAMESPACE}}}body")
            assert body is not None
            assert body.attrib["class"] == "reflowable"

        navigation = ET.fromstring(archive.read("OEBPS/nav.xhtml"))
        toc = next(
            element
            for element in navigation.iter(f"{{{XHTML_NAMESPACE}}}nav")
            if element.attrib[f"{{{EPUB_NAMESPACE}}}type"] == "toc"
        )
        toc_links = list(toc.iter(f"{{{XHTML_NAMESPACE}}}a"))
        assert len(toc_links) == 1
        assert toc_links[0].text == "Fixed chapter"
        assert toc_links[0].attrib["href"].startswith(document_hrefs[0])

        page_list = next(
            element
            for element in navigation.iter(f"{{{XHTML_NAMESPACE}}}nav")
            if element.attrib[f"{{{EPUB_NAMESPACE}}}type"] == "page-list"
        )
        page_hrefs = [link.attrib["href"] for link in page_list.iter(f"{{{XHTML_NAMESPACE}}}a")]
        assert [href.split("#", maxsplit=1)[0] for href in page_hrefs] == document_hrefs


def test_multipage_reflowable_section_flows_through_one_spine_document(
    tmp_path: Path,
) -> None:
    project = complete_project(
        "multipage-reflowable-project",
        [text_page(index) for index in range(3)],
        chapters=[ChapterDefinition("Flowing chapter", 0, 2)],
    )
    output = tmp_path / "multipage-reflowable.epub"

    result = export_with_real_validator(project, reader_for(project), output)

    assert result.succeeded
    assert EpubStructuralValidator().validate(str(output)) == ()
    with zipfile.ZipFile(output) as archive:
        package = ET.fromstring(archive.read("OEBPS/content.opf"))
        spine = package.find(f"{{{OPF_NAMESPACE}}}spine")
        assert spine is not None
        assert [
            itemref.attrib
            for itemref in spine.findall(f"{{{OPF_NAMESPACE}}}itemref")
        ] == [{"idref": "section-001"}]

        document = ET.fromstring(archive.read("OEBPS/chapters/section-001.xhtml"))
        page_sections = document.findall(f".//{{{XHTML_NAMESPACE}}}section[@class='page']")
        assert [section.attrib["id"] for section in page_sections] == [
            "page-0001",
            "page-0002",
            "page-0003",
        ]
        assert "OEBPS/chapters/section-002.xhtml" not in archive.namelist()
        assert "OEBPS/chapters/section-003.xhtml" not in archive.namelist()

        navigation = ET.fromstring(archive.read("OEBPS/nav.xhtml"))
        page_list = next(
            element
            for element in navigation.iter(f"{{{XHTML_NAMESPACE}}}nav")
            if element.attrib[f"{{{EPUB_NAMESPACE}}}type"] == "page-list"
        )
        assert [
            link.attrib["href"]
            for link in page_list.iter(f"{{{XHTML_NAMESPACE}}}a")
        ] == [
            "chapters/section-001.xhtml#page-0001",
            "chapters/section-001.xhtml#page-0002",
            "chapters/section-001.xhtml#page-0003",
        ]


def test_text_image_text_spine_remains_ordered_and_navigable(tmp_path: Path) -> None:
    project = complete_project(
        "text-image-text-project",
        [
            text_page(0, "Before the image"),
            image_page(1, "middle-image", alt_text="A navigable illustration"),
            text_page(2, "After the image"),
        ],
        chapters=[ChapterDefinition("Mixed chapter", 0, 2)],
    )
    output = tmp_path / "text-image-text.epub"

    result = export_with_real_validator(
        project,
        reader_for(project, asset("middle-image")),
        output,
    )

    assert result.succeeded
    assert EpubStructuralValidator().validate(str(output)) == ()
    with zipfile.ZipFile(output) as archive:
        package = ET.fromstring(archive.read("OEBPS/content.opf"))
        manifest = package.find(f"{{{OPF_NAMESPACE}}}manifest")
        spine = package.find(f"{{{OPF_NAMESPACE}}}spine")
        assert manifest is not None
        assert spine is not None
        manifest_hrefs = {
            item.attrib["id"]: item.attrib["href"]
            for item in manifest.findall(f"{{{OPF_NAMESPACE}}}item")
        }
        itemrefs = spine.findall(f"{{{OPF_NAMESPACE}}}itemref")
        assert [itemref.attrib for itemref in itemrefs] == [
            {"idref": "section-001"},
            {"idref": "section-002"},
            {"idref": "section-003"},
        ]

        document_hrefs = [manifest_hrefs[itemref.attrib["idref"]] for itemref in itemrefs]
        documents = [
            ET.fromstring(archive.read(f"OEBPS/{document_href}"))
            for document_href in document_hrefs
        ]
        for document in documents:
            assert document.attrib["class"] == "reflowable"
            viewport = next(
                element
                for element in document.iter(f"{{{XHTML_NAMESPACE}}}meta")
                if element.attrib.get("name") == "viewport"
            )
            assert viewport.attrib["content"] == "width=device-width, initial-scale=1"

        image_document = documents[1]
        figure = image_document.find(f".//{{{XHTML_NAMESPACE}}}figure")
        image = image_document.find(f".//{{{XHTML_NAMESPACE}}}img")
        assert figure is not None
        assert figure.attrib == {"class": "full-page-image"}
        assert image is not None
        assert image.attrib == {
            "src": "../images/asset-001.png",
            "alt": "A navigable illustration",
        }

        navigation = ET.fromstring(archive.read("OEBPS/nav.xhtml"))
        page_list = next(
            element
            for element in navigation.iter(f"{{{XHTML_NAMESPACE}}}nav")
            if element.attrib[f"{{{EPUB_NAMESPACE}}}type"] == "page-list"
        )
        assert [
            link.attrib["href"]
            for link in page_list.iter(f"{{{XHTML_NAMESPACE}}}a")
        ] == [
            "chapters/section-001.xhtml#page-0001",
            "chapters/section-002.xhtml#page-0002",
            "chapters/section-003.xhtml#page-0003",
        ]


def test_mixed_layout_keeps_image_document_reflowable(tmp_path: Path) -> None:
    project = complete_project(
        "mixed-layout-project",
        [text_page(0), image_page(1, "fixed-image")],
        chapters=[
            ChapterDefinition("Text section", 0, 0),
            ChapterDefinition("Fixed section", 1, 1),
        ],
    )
    output = tmp_path / "mixed-layout.epub"

    result = export_with_real_validator(
        project,
        reader_for(project, asset("fixed-image")),
        output,
    )

    assert result.succeeded
    assert EpubStructuralValidator().validate(str(output)) == ()
    with zipfile.ZipFile(output) as archive:
        package = ET.fromstring(archive.read("OEBPS/content.opf"))

    assert package.attrib["prefix"] == ("rendition: http://www.idpf.org/vocab/rendition/#")
    metadata = package.find(f"{{{OPF_NAMESPACE}}}metadata")
    assert metadata is not None
    assert not any(
        element.attrib.get("property") == "rendition:layout"
        and element.attrib.get("refines") == "#section-002"
        for element in metadata
    )

    spine = package.find(f"{{{OPF_NAMESPACE}}}spine")
    assert spine is not None
    itemrefs = {
        itemref.attrib["idref"]: itemref.attrib.get("properties")
        for itemref in spine.findall(f"{{{OPF_NAMESPACE}}}itemref")
    }
    assert itemrefs == {
        "section-001": None,
        "section-002": None,
    }


def test_mixed_landscape_page_contains_cropped_illustration_and_readable_text(
    tmp_path: Path,
) -> None:
    bounds = BoundingBox(10, 20, 300, 220)
    page = PageAnalysis(
        page_index=0,
        classification=PageClassification.MIXED,
        content_blocks=[
            TextBlock("Landscape paragraph", reading_order=0),
            ImageBlock(
                "illustration",
                bounds=bounds,
                mime_type="image/png",
                alt_text="Cropped illustration",
                reading_order=1,
            ),
        ],
        page_width=1200,
        page_height=600,
    )
    project = complete_project("mixed-project", [page])
    output = tmp_path / "mixed.epub"

    result = export_with_real_validator(project, reader_for(project, asset("illustration")), output)

    assert result.succeeded
    with zipfile.ZipFile(output) as archive:
        chapter = archive.read("OEBPS/chapters/section-001.xhtml")
        css = archive.read("OEBPS/styles.css")
        assert b"Landscape paragraph" in chapter
        assert b"cropped-illustration" in chapter
        assert b'data-bounds="10,20,300,220"' in chapter
        assert b"max-width: 100%" in css
        assert b"object-fit: contain" in css


def test_missing_asset_and_invalid_metadata_preserve_existing_destination(tmp_path: Path) -> None:
    page = image_page(0, "missing")
    project = complete_project("missing-project", [page])
    output = tmp_path / "existing.epub"
    original = b"last good output"
    output.write_bytes(original)

    missing_result = export_with_real_validator(project, reader_for(project), output)
    invalid_project = complete_project(
        "invalid-metadata-project",
        [text_page(0)],
        book_metadata=metadata(title=""),
    )
    invalid_result = export_with_real_validator(
        invalid_project, reader_for(invalid_project), output
    )

    assert missing_result.status is OperationStatus.FAILED
    assert missing_result.error_code is OperationErrorCode.MISSING_ASSET
    assert invalid_result.status is OperationStatus.FAILED
    assert invalid_result.error_code is OperationErrorCode.INVALID_METADATA
    assert output.read_bytes() == original


@pytest.mark.parametrize(
    ("input_language", "expected_language"),
    [
        (" en-us ", "en-US"),
        ("zh-hant-tw", "zh-Hant-TW"),
        ("zh-cmn-hans-cn", "zh-cmn-Hans-CN"),
        ("de-ch-1901", "de-CH-1901"),
        ("en-u-ca-gregory", "en-u-ca-gregory"),
        ("de-DE-x-Goethe", "de-DE-x-goethe"),
        ("x-ACME", "x-acme"),
    ],
)
def test_valid_language_is_normalized_before_writing_package_and_xhtml(
    tmp_path: Path,
    input_language: str,
    expected_language: str,
) -> None:
    project = complete_project(
        "normalized-language-project",
        [text_page(0)],
        book_metadata=metadata(language=input_language),
    )
    output = tmp_path / "normalized-language.epub"

    result = export_with_real_validator(project, reader_for(project), output)

    assert result.succeeded
    assert EpubStructuralValidator().validate(str(output)) == ()
    with zipfile.ZipFile(output) as archive:
        package = ET.fromstring(archive.read("OEBPS/content.opf"))
        chapter = ET.fromstring(archive.read("OEBPS/chapters/section-001.xhtml"))
        navigation = ET.fromstring(archive.read("OEBPS/nav.xhtml"))

    language = package.find(f".//{{{DC_NAMESPACE}}}language")
    assert language is not None
    assert language.text == expected_language
    assert chapter.attrib[f"{{{XML_NAMESPACE}}}lang"] == expected_language
    assert navigation.attrib[f"{{{XML_NAMESPACE}}}lang"] == expected_language


@pytest.mark.parametrize(
    ("input_date", "expected_date"),
    [
        (" 2024 ", "2024"),
        ("2024-2", "2024-02"),
        ("2024-2-29", "2024-02-29"),
    ],
)
def test_publication_date_is_normalized_and_emitted_as_dc_date(
    tmp_path: Path,
    input_date: str,
    expected_date: str,
) -> None:
    project = complete_project(
        "publication-date-project",
        [text_page(0)],
        book_metadata=metadata(published_date=input_date),
    )
    output = tmp_path / "publication-date.epub"

    result = export_with_real_validator(project, reader_for(project), output)

    assert result.succeeded
    assert EpubStructuralValidator().validate(str(output)) == ()
    with zipfile.ZipFile(output) as archive:
        package = ET.fromstring(archive.read("OEBPS/content.opf"))

    publication_date = package.find(f".//{{{DC_NAMESPACE}}}date")
    assert publication_date is not None
    assert publication_date.text == expected_date
    assert package.find(".//{http://purl.org/dc/terms/}issued") is None


@pytest.mark.parametrize(
    "invalid_date",
    ["2023-02-29", "2024-13", "2024-04-31", "not-a-date"],
)
def test_invalid_publication_date_is_rejected_without_replacing_destination(
    tmp_path: Path,
    invalid_date: str,
) -> None:
    project = complete_project(
        "invalid-publication-date-project",
        [text_page(0)],
        book_metadata=metadata(published_date=invalid_date),
    )
    output = tmp_path / "existing.epub"
    original = b"last good output"
    output.write_bytes(original)
    validator = FindingValidator(ValidationIssue("unexpected", "must not run"))

    result = EpubExporter().export(
        project,
        ExportOptions(str(output)),
        reader_for(project),
        validator,
    )

    assert result.status is OperationStatus.FAILED
    assert result.error_code is OperationErrorCode.INVALID_METADATA
    assert result.output_committed is False
    assert validator.archive_path is None
    assert output.read_bytes() == original


@pytest.mark.parametrize(
    "invalid_language",
    [
        "en-a",
        "en-u",
        "en-x",
        "x",
        "en-u-x-private",
        "en_US",
        "en--US",
    ],
)
def test_malformed_language_is_rejected_without_replacing_destination(
    tmp_path: Path,
    invalid_language: str,
) -> None:
    project = complete_project(
        "malformed-language-project",
        [text_page(0)],
        book_metadata=metadata(language=invalid_language),
    )
    output = tmp_path / "existing.epub"
    original = b"last good output"
    output.write_bytes(original)
    validator = FindingValidator(ValidationIssue("unexpected", "must not run"))

    result = EpubExporter().export(
        project,
        ExportOptions(str(output)),
        reader_for(project),
        validator,
    )

    assert result.status is OperationStatus.FAILED
    assert result.error_code is OperationErrorCode.INVALID_METADATA
    assert result.output_committed is False
    assert validator.archive_path is None
    assert output.read_bytes() == original


def test_incomplete_empty_project_is_rejected_without_replacing_destination(
    tmp_path: Path,
) -> None:
    project = ConversionProject(
        project_id="empty-project",
        metadata=metadata(),
        analysis_complete=False,
    )
    output = tmp_path / "existing.epub"
    original = b"last good output"
    output.write_bytes(original)
    validator = FindingValidator(ValidationIssue("unexpected", "must not run"))

    result = EpubExporter().export(
        project,
        ExportOptions(str(output)),
        reader_for(project),
        validator,
    )

    assert result.status is OperationStatus.FAILED
    assert result.error_code is OperationErrorCode.ANALYSIS_FAILED
    assert result.output_committed is False
    assert validator.archive_path is None
    assert output.read_bytes() == original


def test_structural_validator_reports_empty_spine_itemrefs(tmp_path: Path) -> None:
    archive_path = tmp_path / "empty-spine.epub"
    write_minimal_epub(archive_path)

    issues = EpubStructuralValidator().validate(str(archive_path))

    assert (
        ValidationIssue(
            "spine_empty",
            "package spine must contain at least one itemref",
            "OEBPS/content.opf#spine",
        )
        in issues
    )


def test_structural_validator_rejects_spine_with_only_nonlinear_items(
    tmp_path: Path,
) -> None:
    archive_path = tmp_path / "nonlinear-spine.epub"
    write_minimal_epub(
        archive_path,
        spine_itemref='<itemref idref="chapter" linear="no" />',
    )

    issues = EpubStructuralValidator().validate(str(archive_path))

    assert (
        ValidationIssue(
            "spine_no_linear_items",
            "package spine must contain at least one linear reading-order itemref",
            "OEBPS/content.opf#spine",
        )
        in issues
    )


@pytest.mark.parametrize(
    "invalid_language",
    [
        " en ",
        "en-a",
        "en-u",
        "en-x",
        "x",
        "en-u-x-private",
        "en_US",
        "en--US",
    ],
)
def test_structural_validator_rejects_whitespace_and_malformed_language(
    tmp_path: Path,
    invalid_language: str,
) -> None:
    archive_path = tmp_path / "invalid-language.epub"
    write_minimal_epub(
        archive_path,
        language=invalid_language,
        spine_itemref='<itemref idref="chapter" />',
    )

    codes = {issue.code for issue in EpubStructuralValidator().validate(str(archive_path))}

    assert "metadata_language_invalid" in codes


@pytest.mark.parametrize(
    ("publication_metadata", "expected_code"),
    [
        (
            '<dcterms:issued xmlns:dcterms="http://purl.org/dc/terms/">2024-02-29</dcterms:issued>',
            "metadata_issued_element_invalid",
        ),
        ("<dc:date>2023-02-29</dc:date>", "metadata_publication_date_invalid"),
        ("<dc:date> 2024-02-29 </dc:date>", "metadata_publication_date_invalid"),
        ("<dc:date>2024-2-9</dc:date>", "metadata_publication_date_invalid"),
    ],
    ids=["direct-issued", "invalid-calendar", "whitespace", "not-normalized"],
)
def test_structural_validator_rejects_invalid_publication_metadata(
    tmp_path: Path,
    publication_metadata: str,
    expected_code: str,
) -> None:
    archive_path = tmp_path / "invalid-publication-date.epub"
    write_minimal_epub(
        archive_path,
        publication_metadata=publication_metadata,
        spine_itemref='<itemref idref="chapter" />',
    )

    codes = {issue.code for issue in EpubStructuralValidator().validate(str(archive_path))}

    assert expected_code in codes


def test_validator_failure_and_cancellation_clean_temporary_archive_and_preserve_output(
    tmp_path: Path,
) -> None:
    project = complete_project("safe-project", [text_page(0)])
    output = tmp_path / "existing.epub"
    original = b"previous archive"
    output.write_bytes(original)

    finding_validator = FindingValidator(
        ValidationIssue("bad_structure", "test failure", "OEBPS/content.opf")
    )
    failed = EpubExporter().export(
        project,
        ExportOptions(str(output)),
        reader_for(project),
        finding_validator,
    )
    assert failed.error_code is OperationErrorCode.VALIDATION_FAILED
    assert failed.validation_errors[0].path == "OEBPS/content.opf"
    assert finding_validator.archive_path is not None
    assert not Path(finding_validator.archive_path).exists()
    assert output.read_bytes() == original

    token = CancelOnCall(cancel_on_call=5)
    cancelling_validator = CancellingValidator(token)
    cancelled = EpubExporter().export(
        project,
        ExportOptions(str(output)),
        reader_for(project),
        cancelling_validator,
        cancellation=token,
    )
    assert cancelled.status is OperationStatus.CANCELLED
    assert cancelled.error_code is OperationErrorCode.CANCELLED
    assert output.read_bytes() == original
    assert cancelling_validator.archive_path is not None
    assert not Path(cancelling_validator.archive_path).exists()


def test_structural_validator_reports_coded_paths_for_malformed_archive(tmp_path: Path) -> None:
    archive_path = tmp_path / "malformed.epub"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("OEBPS/unsafe/../content.opf", b"not XML")
        archive.writestr("mimetype", b"wrong")

    issues = EpubStructuralValidator().validate(str(archive_path))
    codes = {issue.code for issue in issues}

    assert "mimetype_not_first" in codes
    assert "mimetype_invalid" in codes
    assert any(issue.path for issue in issues)
