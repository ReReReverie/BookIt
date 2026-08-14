"""Structural EPUB 3 validator used before an output replacement."""

from __future__ import annotations

import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pdf_to_epub_converter.domain.contracts import CancellationToken, ProgressReporter
from pdf_to_epub_converter.domain.models import ProgressStage, ProgressUpdate, ValidationIssue

from .support import (
    DC_NAMESPACE,
    DCTERMS_NAMESPACE,
    EPUB_CONTAINER_NAMESPACE,
    EPUB_NAMESPACE,
    EPUB_PACKAGE_NAMESPACE,
    EPUB_XHTML_NAMESPACE,
    check_cancellation,
    is_safe_relative_path,
    local_name,
    namespace_name,
    normalize_language_tag,
    normalize_publication_date,
    qualified_name,
    report_progress,
    resolve_relative_path,
)

_MANIFEST_ID_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9._-]*$")
_MODIFIED_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")
_CSS_URL_PATTERN = re.compile(r"url\(\s*(['\"]?)([^'\")\s]+)\1\s*\)", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class _ManifestItem:
    """Manifest information needed by closure and navigation checks."""

    item_id: str
    path: str
    media_type: str
    properties: frozenset[str]


@dataclass(frozen=True, slots=True)
class _ParsedDocument:
    """Parsed XHTML document and the IDs declared by that document."""

    path: str
    root: ET.Element
    ids: frozenset[str]


@dataclass(frozen=True, slots=True)
class _SpineDocuments:
    """Resolved linear roots and non-linear resources from the package spine."""

    linear_paths: frozenset[str]
    nonlinear_paths: frozenset[str]


class EpubStructuralValidator:
    """Validate ZIP, package, manifest, spine, navigation, and resources.

    The validator is intentionally conservative.  It returns all findings it
    can identify in one pass, with stable machine-readable codes and archive
    member paths, while allowing cooperative cancellation between members.
    """

    def validate(
        self,
        archive_path: str,
        *,
        progress: ProgressReporter | None = None,
        cancellation: CancellationToken | None = None,
    ) -> Sequence[ValidationIssue]:
        """Return structural findings; an empty tuple means the EPUB is valid."""

        check_cancellation(cancellation)
        path = Path(archive_path)
        if not path.is_file():
            return (
                ValidationIssue(
                    "archive_missing",
                    "EPUB archive does not exist or is not a regular file",
                    str(path),
                ),
            )

        try:
            with zipfile.ZipFile(path, mode="r") as archive:
                return tuple(
                    self._validate_archive(
                        archive,
                        progress=progress,
                        cancellation=cancellation,
                    )
                )
        except (OSError, zipfile.BadZipFile) as error:
            return (
                ValidationIssue(
                    "zip_invalid", f"unable to read EPUB ZIP archive: {error}", str(path)
                ),
            )

    def _validate_archive(
        self,
        archive: zipfile.ZipFile,
        *,
        progress: ProgressReporter | None,
        cancellation: CancellationToken | None,
    ) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        entries = archive.infolist()
        names = [entry.filename for entry in entries]
        name_set = set(names)

        self._validate_zip_members(entries, names, issues)
        if not entries:
            issues.append(
                ValidationIssue("zip_empty", "EPUB archive contains no members", "archive")
            )
            return issues

        if "mimetype" not in name_set:
            issues.append(
                ValidationIssue(
                    "mimetype_missing", "required mimetype member is missing", "mimetype"
                )
            )
        else:
            self._validate_mimetype(archive, entries, issues)

        rootfile_path = self._read_container(archive, name_set, issues)
        if rootfile_path is None:
            return issues

        opf_root = self._read_xml_member(archive, rootfile_path, issues, "opf_invalid")
        if opf_root is None:
            return issues
        if (
            namespace_name(opf_root.tag) != EPUB_PACKAGE_NAMESPACE
            or local_name(opf_root.tag) != "package"
        ):
            issues.append(
                ValidationIssue(
                    "opf_root_invalid",
                    "package document root must be an EPUB 3 package element",
                    rootfile_path,
                )
            )

        manifest_items = self._validate_package_metadata_and_manifest(
            archive,
            name_set,
            rootfile_path,
            opf_root,
            issues,
        )
        spine_documents = self._validate_spine(
            opf_root,
            manifest_items,
            issues,
            rootfile_path,
        )
        parsed_documents = self._validate_manifest_documents(
            archive,
            name_set,
            manifest_items,
            issues,
            cancellation,
            progress,
        )
        self._validate_resource_closure(
            archive,
            name_set,
            rootfile_path,
            manifest_items,
            parsed_documents,
            issues,
        )
        self._validate_navigation(
            archive,
            name_set,
            manifest_items,
            parsed_documents,
            spine_documents,
            issues,
        )
        self._validate_archive_closure(
            names,
            rootfile_path,
            manifest_items,
            issues,
        )
        report_progress(
            progress,
            ProgressUpdate(
                stage=ProgressStage.VALIDATION,
                completed=len(entries),
                total=len(entries),
                message="Validated EPUB structure",
            ),
        )
        return issues

    def _validate_zip_members(
        self,
        entries: list[zipfile.ZipInfo],
        names: list[str],
        issues: list[ValidationIssue],
    ) -> None:
        seen: set[str] = set()
        for entry in entries:
            path = entry.filename
            if path in seen:
                issues.append(
                    ValidationIssue("duplicate_zip_member", "ZIP member name is duplicated", path)
                )
            seen.add(path)
            if path.endswith("/"):
                continue
            if not is_safe_relative_path(path):
                issues.append(
                    ValidationIssue(
                        "unsafe_zip_path", "ZIP member path is not safe and relative", path
                    )
                )
        if entries and names[0] != "mimetype":
            issues.append(
                ValidationIssue(
                    "mimetype_not_first", "mimetype must be the first ZIP member", names[0]
                )
            )

    def _validate_mimetype(
        self,
        archive: zipfile.ZipFile,
        entries: list[zipfile.ZipInfo],
        issues: list[ValidationIssue],
    ) -> None:
        mimetype_entry = next((entry for entry in entries if entry.filename == "mimetype"), None)
        if mimetype_entry is None:
            return
        if mimetype_entry.compress_type != zipfile.ZIP_STORED:
            issues.append(
                ValidationIssue("mimetype_compressed", "mimetype must be uncompressed", "mimetype")
            )
        try:
            content = archive.read(mimetype_entry)
        except OSError as error:
            issues.append(ValidationIssue("mimetype_unreadable", str(error), "mimetype"))
            return
        if content != b"application/epub+zip":
            issues.append(
                ValidationIssue(
                    "mimetype_invalid", "mimetype content is not application/epub+zip", "mimetype"
                )
            )

    def _read_container(
        self,
        archive: zipfile.ZipFile,
        names: set[str],
        issues: list[ValidationIssue],
    ) -> str | None:
        path = "META-INF/container.xml"
        if path not in names:
            issues.append(
                ValidationIssue("container_missing", "META-INF/container.xml is missing", path)
            )
            return None
        root = self._read_xml_member(archive, path, issues, "container_invalid")
        if root is None:
            return None
        if (
            namespace_name(root.tag) != EPUB_CONTAINER_NAMESPACE
            or local_name(root.tag) != "container"
        ):
            issues.append(
                ValidationIssue(
                    "container_root_invalid", "container.xml has an invalid root element", path
                )
            )
        if root.attrib.get("version") != "1.0":
            issues.append(
                ValidationIssue("container_version_invalid", "container version must be 1.0", path)
            )

        rootfiles = [
            element
            for element in root
            if namespace_name(element.tag) == EPUB_CONTAINER_NAMESPACE
            and local_name(element.tag) == "rootfiles"
        ]
        rootfile_elements = [
            element
            for rootfiles_element in rootfiles
            for element in rootfiles_element
            if namespace_name(element.tag) == EPUB_CONTAINER_NAMESPACE
            and local_name(element.tag) == "rootfile"
        ]
        if not rootfile_elements:
            issues.append(
                ValidationIssue("rootfile_missing", "container has no rootfile entry", path)
            )
            return None

        selected_path: str | None = None
        for rootfile in rootfile_elements:
            full_path = rootfile.attrib.get("full-path", "")
            media_type = rootfile.attrib.get("media-type", "")
            if not is_safe_relative_path(full_path):
                issues.append(
                    ValidationIssue("unsafe_rootfile_path", "rootfile full-path is unsafe", path)
                )
                continue
            if media_type != "application/oebps-package+xml":
                issues.append(
                    ValidationIssue(
                        "rootfile_media_type_invalid", "rootfile media-type is invalid", path
                    )
                )
            if full_path not in names:
                issues.append(
                    ValidationIssue(
                        "opf_missing", "rootfile package document is missing", full_path
                    )
                )
            elif selected_path is None and media_type == "application/oebps-package+xml":
                selected_path = full_path
        return selected_path

    def _read_xml_member(
        self,
        archive: zipfile.ZipFile,
        path: str,
        issues: list[ValidationIssue],
        code: str,
    ) -> ET.Element | None:
        try:
            content = archive.read(path)
            return ET.fromstring(content)
        except (KeyError, OSError, ET.ParseError) as error:
            issues.append(
                ValidationIssue(code, f"XML member is unreadable or malformed: {error}", path)
            )
            return None

    def _validate_package_metadata_and_manifest(
        self,
        archive: zipfile.ZipFile,
        names: set[str],
        rootfile_path: str,
        root: ET.Element,
        issues: list[ValidationIssue],
    ) -> dict[str, _ManifestItem]:
        metadata = _first_child(root, EPUB_PACKAGE_NAMESPACE, "metadata")
        if metadata is None:
            issues.append(
                ValidationIssue(
                    "metadata_missing", "package metadata element is missing", rootfile_path
                )
            )
        else:
            self._validate_metadata(metadata, root, rootfile_path, issues)

        manifest = _first_child(root, EPUB_PACKAGE_NAMESPACE, "manifest")
        if manifest is None:
            issues.append(
                ValidationIssue(
                    "manifest_missing", "package manifest element is missing", rootfile_path
                )
            )
            return {}

        base_directory = posixpath.dirname(rootfile_path)
        items: dict[str, _ManifestItem] = {}
        for element in manifest:
            if (
                namespace_name(element.tag) != EPUB_PACKAGE_NAMESPACE
                or local_name(element.tag) != "item"
            ):
                continue
            item_id = element.attrib.get("id", "")
            href = element.attrib.get("href", "")
            media_type = element.attrib.get("media-type", "")
            properties = frozenset(element.attrib.get("properties", "").split())
            if not _MANIFEST_ID_PATTERN.fullmatch(item_id):
                issues.append(
                    ValidationIssue(
                        "manifest_id_invalid", "manifest item id is invalid", rootfile_path
                    )
                )
            if item_id in items:
                issues.append(
                    ValidationIssue(
                        "manifest_id_duplicate", "manifest item id is duplicated", rootfile_path
                    )
                )
            resolved = resolve_relative_path(base_directory, href)
            if resolved is None or resolved[1] is not None:
                issues.append(
                    ValidationIssue(
                        "unsafe_manifest_path",
                        "manifest href is not a safe relative path",
                        f"{rootfile_path}#{item_id}",
                    )
                )
                continue
            target_path = resolved[0]
            if target_path not in names:
                issues.append(
                    ValidationIssue(
                        "manifest_resource_missing",
                        "manifest resource is missing from the archive",
                        target_path,
                    )
                )
            if not media_type:
                issues.append(
                    ValidationIssue(
                        "manifest_media_type_missing",
                        "manifest item has no media-type",
                        f"{rootfile_path}#{item_id}",
                    )
                )
            items[item_id] = _ManifestItem(item_id, target_path, media_type, properties)

        if not any("nav" in item.properties for item in items.values()):
            issues.append(
                ValidationIssue(
                    "nav_manifest_item_missing", "manifest has no nav item", rootfile_path
                )
            )
        nav_items = [item for item in items.values() if "nav" in item.properties]
        for item in nav_items:
            if item.media_type != "application/xhtml+xml":
                issues.append(
                    ValidationIssue(
                        "nav_media_type_invalid", "nav manifest item must be XHTML", item.path
                    )
                )
        cover_items = [item for item in items.values() if "cover-image" in item.properties]
        for item in cover_items:
            if not item.media_type.startswith("image/"):
                issues.append(
                    ValidationIssue(
                        "cover_media_type_invalid",
                        "cover-image manifest item must be an image",
                        item.path,
                    )
                )
        if metadata is not None:
            for element in metadata:
                if (
                    namespace_name(element.tag) == EPUB_PACKAGE_NAMESPACE
                    and local_name(element.tag) == "meta"
                    and element.attrib.get("name") == "cover"
                ):
                    cover_id = element.attrib.get("content", "")
                    if cover_id not in items:
                        issues.append(
                            ValidationIssue(
                                "cover_item_missing",
                                "legacy cover metadata does not resolve to the manifest",
                                rootfile_path,
                            )
                        )
                    elif "cover-image" not in items[cover_id].properties:
                        issues.append(
                            ValidationIssue(
                                "cover_property_missing",
                                "legacy cover metadata must reference a cover-image item",
                                rootfile_path,
                            )
                        )
        return items

    def _validate_metadata(
        self,
        metadata: ET.Element,
        package: ET.Element,
        path: str,
        issues: list[ValidationIssue],
    ) -> None:
        title = _first_child(metadata, DC_NAMESPACE, "title")
        language = _first_child(metadata, DC_NAMESPACE, "language")
        source = _first_child(metadata, DC_NAMESPACE, "source")
        identifiers = _children(metadata, DC_NAMESPACE, "identifier")
        creators = _children(metadata, DC_NAMESPACE, "creator")
        publication_dates = _children(metadata, DC_NAMESPACE, "date")
        issued_elements = _children(metadata, DCTERMS_NAMESPACE, "issued")
        modified = _first_child(metadata, DCTERMS_NAMESPACE, "modified")
        if modified is None:
            modified = next(
                (
                    element
                    for element in metadata
                    if namespace_name(element.tag) == EPUB_PACKAGE_NAMESPACE
                    and local_name(element.tag) == "meta"
                    and element.attrib.get("property") == "dcterms:modified"
                ),
                None,
            )

        for element, code, label in (
            (title, "metadata_title_missing", "title"),
            (source, "metadata_source_missing", "source"),
        ):
            if element is None or not (element.text or "").strip():
                issues.append(
                    ValidationIssue(code, f"metadata {label} is required and non-empty", path)
                )
        if language is None or not (language.text or "").strip():
            issues.append(
                ValidationIssue(
                    "metadata_language_missing",
                    "metadata language is required and non-empty",
                    path,
                )
            )
        else:
            language_value = language.text or ""
            try:
                normalize_language_tag(language_value)
            except (TypeError, ValueError):
                valid_language = False
            else:
                valid_language = language_value == language_value.strip()
            if not valid_language:
                issues.append(
                    ValidationIssue(
                        "metadata_language_invalid",
                        "dc:language must be a well-formed tag without surrounding whitespace",
                        path,
                    )
                )
        if issued_elements:
            issues.append(
                ValidationIssue(
                    "metadata_issued_element_invalid",
                    "publication date must use dc:date, not a direct dcterms:issued element",
                    path,
                )
            )
        if len(publication_dates) > 1:
            issues.append(
                ValidationIssue(
                    "metadata_publication_date_duplicate",
                    "metadata must not contain more than one dc:date publication date",
                    path,
                )
            )
        for publication_date in publication_dates:
            date_value = publication_date.text or ""
            try:
                normalized_date = normalize_publication_date(date_value)
            except (TypeError, ValueError):
                normalized_date = None
            if normalized_date is None or date_value != normalized_date:
                issues.append(
                    ValidationIssue(
                        "metadata_publication_date_invalid",
                        "dc:date must be a normalized valid calendar date",
                        path,
                    )
                )
        if not identifiers or not any((element.text or "").strip() for element in identifiers):
            issues.append(
                ValidationIssue(
                    "metadata_identifier_missing",
                    "metadata identifier is required and non-empty",
                    path,
                )
            )
        if not creators or not any((element.text or "").strip() for element in creators):
            issues.append(
                ValidationIssue(
                    "metadata_author_missing", "metadata author is required and non-empty", path
                )
            )
        if modified is None or not _MODIFIED_PATTERN.fullmatch((modified.text or "").strip()):
            issues.append(
                ValidationIssue(
                    "metadata_modified_invalid",
                    "dcterms:modified must be an RFC 3339 UTC timestamp",
                    path,
                )
            )

        unique_identifier = package.attrib.get("unique-identifier", "")
        if not unique_identifier:
            issues.append(
                ValidationIssue(
                    "unique_identifier_missing", "package unique-identifier is required", path
                )
            )
        elif not any(element.attrib.get("id") == unique_identifier for element in identifiers):
            issues.append(
                ValidationIssue(
                    "unique_identifier_unresolved",
                    "package unique-identifier does not resolve to dc:identifier",
                    path,
                )
            )

        cover_metadata = [
            element
            for element in metadata
            if namespace_name(element.tag) == EPUB_PACKAGE_NAMESPACE
            and local_name(element.tag) == "meta"
            and element.attrib.get("name") == "cover"
        ]
        if len(cover_metadata) > 1:
            issues.append(
                ValidationIssue(
                    "cover_metadata_duplicate", "legacy cover metadata is duplicated", path
                )
            )

    def _validate_spine(
        self,
        root: ET.Element,
        manifest: dict[str, _ManifestItem],
        issues: list[ValidationIssue],
        path: str,
    ) -> _SpineDocuments:
        spine = _first_child(root, EPUB_PACKAGE_NAMESPACE, "spine")
        if spine is None:
            issues.append(
                ValidationIssue("spine_missing", "package spine element is missing", path)
            )
            return _SpineDocuments(frozenset(), frozenset())

        itemrefs = [
            element
            for element in spine
            if namespace_name(element.tag) == EPUB_PACKAGE_NAMESPACE
            and local_name(element.tag) == "itemref"
        ]
        if not itemrefs:
            issues.append(
                ValidationIssue(
                    "spine_empty",
                    "package spine must contain at least one itemref",
                    f"{path}#spine",
                )
            )
        elif all(itemref.attrib.get("linear", "yes") == "no" for itemref in itemrefs):
            issues.append(
                ValidationIssue(
                    "spine_no_linear_items",
                    "package spine must contain at least one linear reading-order itemref",
                    f"{path}#spine",
                )
            )

        seen: set[str] = set()
        linear_paths: set[str] = set()
        nonlinear_paths: set[str] = set()
        for itemref in itemrefs:
            item_id = itemref.attrib.get("idref", "")
            if item_id in seen:
                issues.append(
                    ValidationIssue(
                        "spine_duplicate_item", "spine itemref is duplicated", f"{path}#spine"
                    )
                )
            seen.add(item_id)
            item = manifest.get(item_id)
            if item is None:
                issues.append(
                    ValidationIssue(
                        "spine_item_missing",
                        "spine idref does not resolve to the manifest",
                        f"{path}#spine",
                    )
                )
            elif item.media_type != "application/xhtml+xml":
                issues.append(
                    ValidationIssue("spine_item_not_xhtml", "spine item must be XHTML", item.path)
                )
            elif itemref.attrib.get("linear", "yes") == "no":
                nonlinear_paths.add(item.path)
            else:
                linear_paths.add(item.path)
        return _SpineDocuments(
            linear_paths=frozenset(linear_paths),
            nonlinear_paths=frozenset(nonlinear_paths),
        )

    def _validate_manifest_documents(
        self,
        archive: zipfile.ZipFile,
        names: set[str],
        manifest: dict[str, _ManifestItem],
        issues: list[ValidationIssue],
        cancellation: CancellationToken | None,
        progress: ProgressReporter | None,
    ) -> dict[str, _ParsedDocument]:
        parsed: dict[str, _ParsedDocument] = {}
        xhtml_items = [
            item for item in manifest.values() if item.media_type == "application/xhtml+xml"
        ]
        for index, item in enumerate(xhtml_items, start=1):
            check_cancellation(cancellation)
            if item.path not in names:
                continue
            root = self._read_xml_member(archive, item.path, issues, "xhtml_invalid")
            if root is None:
                continue
            if namespace_name(root.tag) != EPUB_XHTML_NAMESPACE or local_name(root.tag) != "html":
                issues.append(
                    ValidationIssue(
                        "xhtml_root_invalid",
                        "XHTML resource has an invalid root element",
                        item.path,
                    )
                )
            ids = frozenset(
                element.attrib["id"] for element in root.iter() if "id" in element.attrib
            )
            if len(ids) != len(
                [element.attrib["id"] for element in root.iter() if "id" in element.attrib]
            ):
                issues.append(
                    ValidationIssue(
                        "xhtml_duplicate_id", "XHTML resource contains duplicate IDs", item.path
                    )
                )
            parsed[item.path] = _ParsedDocument(item.path, root, ids)
            report_progress(
                progress,
                ProgressUpdate(
                    stage=ProgressStage.VALIDATION,
                    completed=index,
                    total=len(xhtml_items),
                    message=f"Validated XHTML resource {index} of {len(xhtml_items)}",
                ),
            )
        return parsed

    def _validate_resource_closure(
        self,
        archive: zipfile.ZipFile,
        names: set[str],
        rootfile_path: str,
        manifest: dict[str, _ManifestItem],
        documents: dict[str, _ParsedDocument],
        issues: list[ValidationIssue],
    ) -> None:
        manifest_paths = {item.path for item in manifest.values()}
        for item in manifest.values():
            if item.media_type == "text/css" and item.path in names:
                try:
                    css = archive.read(item.path).decode("utf-8")
                except (OSError, UnicodeDecodeError) as error:
                    issues.append(ValidationIssue("css_unreadable", str(error), item.path))
                    continue
                base_directory = posixpath.dirname(item.path)
                for match in _CSS_URL_PATTERN.finditer(css):
                    resolved = resolve_relative_path(base_directory, match.group(2))
                    if resolved is None or resolved[1] is not None:
                        issues.append(
                            ValidationIssue(
                                "unsafe_css_resource",
                                "CSS url() is not a safe relative path",
                                item.path,
                            )
                        )
                        continue
                    target_path = resolved[0]
                    if target_path not in names:
                        issues.append(
                            ValidationIssue(
                                "css_resource_missing", "CSS resource is missing", target_path
                            )
                        )
                    elif target_path not in manifest_paths:
                        issues.append(
                            ValidationIssue(
                                "css_resource_unmanifested",
                                "CSS resource is not in the manifest",
                                target_path,
                            )
                        )

        for document in documents.values():
            base_directory = posixpath.dirname(document.path)
            for element in document.root.iter():
                for attribute_name in ("src", "href"):
                    value = element.attrib.get(attribute_name)
                    if value is None or value.startswith("data:"):
                        continue
                    if isinstance(value, str) and value.startswith("#"):
                        resolved = (document.path, value[1:])
                    else:
                        resolved = resolve_relative_path(base_directory, value)
                    if resolved is None:
                        issues.append(
                            ValidationIssue(
                                "unsafe_xhtml_resource",
                                "XHTML resource href is not safe and relative",
                                document.path,
                            )
                        )
                        continue
                    target_path, fragment = resolved
                    if target_path not in names:
                        issues.append(
                            ValidationIssue(
                                "xhtml_resource_missing",
                                "XHTML references a missing resource",
                                target_path,
                            )
                        )
                    elif target_path not in manifest_paths:
                        issues.append(
                            ValidationIssue(
                                "xhtml_resource_unmanifested",
                                "XHTML resource is not in the manifest",
                                target_path,
                            )
                        )
                    if (
                        fragment
                        and target_path in documents
                        and fragment not in documents[target_path].ids
                    ):
                        issues.append(
                            ValidationIssue(
                                "xhtml_fragment_missing",
                                "XHTML fragment does not resolve to an ID",
                                f"{target_path}#{fragment}",
                            )
                        )

        del rootfile_path

    def _validate_navigation(
        self,
        archive: zipfile.ZipFile,
        names: set[str],
        manifest: dict[str, _ManifestItem],
        documents: dict[str, _ParsedDocument],
        spine_documents: _SpineDocuments,
        issues: list[ValidationIssue],
    ) -> None:
        nav_items = [item for item in manifest.values() if "nav" in item.properties]
        if len(nav_items) != 1:
            issues.append(
                ValidationIssue(
                    "nav_item_count_invalid",
                    "manifest must contain exactly one nav item",
                    "OEBPS/content.opf",
                )
            )
            return
        nav_item = nav_items[0]
        parsed_nav = documents.get(nav_item.path)
        if parsed_nav is None or nav_item.path not in names:
            issues.append(
                ValidationIssue(
                    "nav_missing", "nav XHTML resource is missing or invalid", nav_item.path
                )
            )
            return

        toc = _navigation_elements(parsed_nav.root, "toc")
        page_list = _navigation_elements(parsed_nav.root, "page-list")
        landmarks = _navigation_elements(parsed_nav.root, "landmarks")
        if len(toc) != 1:
            issues.append(
                ValidationIssue(
                    "toc_missing",
                    "nav document must contain exactly one toc navigation",
                    nav_item.path,
                )
            )
        if len(page_list) != 1:
            issues.append(
                ValidationIssue(
                    "page_list_missing",
                    "nav document must contain exactly one page-list navigation",
                    nav_item.path,
                )
            )

        for navigation in (*toc, *page_list, *landmarks):
            for link in navigation.iter():
                if local_name(link.tag) != "a":
                    continue
                href = link.attrib.get("href")
                resolved: tuple[str, str | None] | None
                if isinstance(href, str) and href.startswith("#"):
                    resolved = (nav_item.path, href[1:])
                else:
                    resolved = resolve_relative_path(posixpath.dirname(nav_item.path), href)
                if resolved is None:
                    issues.append(
                        ValidationIssue(
                            "unsafe_nav_href",
                            "navigation href is not safe and relative",
                            nav_item.path,
                        )
                    )
                    continue
                target_path, fragment = resolved
                if target_path not in names:
                    issues.append(
                        ValidationIssue(
                            "nav_target_missing", "navigation target is missing", target_path
                        )
                    )
                elif (
                    target_path in documents
                    and fragment
                    and fragment not in documents[target_path].ids
                ):
                    issues.append(
                        ValidationIssue(
                            "nav_fragment_missing",
                            "navigation fragment does not resolve to an ID",
                            f"{target_path}#{fragment}",
                        )
                    )

        root_paths = set(spine_documents.linear_paths)
        root_paths.add(nav_item.path)
        reachable_paths = _reachable_document_paths(documents, root_paths)
        unreachable_paths = spine_documents.nonlinear_paths - reachable_paths
        for nonlinear_path in sorted(unreachable_paths):
            issues.append(
                ValidationIssue(
                    "spine_nonlinear_unreachable",
                    "non-linear spine document must be reachable through an XHTML hyperlink",
                    nonlinear_path,
                )
            )

    def _validate_archive_closure(
        self,
        names: list[str],
        rootfile_path: str,
        manifest: dict[str, _ManifestItem],
        issues: list[ValidationIssue],
    ) -> None:
        represented = {item.path for item in manifest.values()}
        represented.add(rootfile_path)
        represented.add("META-INF/container.xml")
        represented.add("mimetype")
        for path in names:
            if path.endswith("/") or path in represented:
                continue
            if path.startswith("OEBPS/"):
                issues.append(
                    ValidationIssue(
                        "unmanifested_resource",
                        "archive resource is not represented in the manifest",
                        path,
                    )
                )


def _first_child(parent: ET.Element, namespace: str, local: str) -> ET.Element | None:
    for child in parent:
        if namespace_name(child.tag) == namespace and local_name(child.tag) == local:
            return child
    return None


def _children(parent: ET.Element, namespace: str, local: str) -> list[ET.Element]:
    return [
        child
        for child in parent
        if namespace_name(child.tag) == namespace and local_name(child.tag) == local
    ]


def _navigation_elements(root: ET.Element, navigation_type: str) -> list[ET.Element]:
    return [
        element
        for element in root.iter()
        if namespace_name(element.tag) == EPUB_XHTML_NAMESPACE
        and local_name(element.tag) == "nav"
        and element.attrib.get(qualified_name(EPUB_NAMESPACE, "type")) == navigation_type
    ]


def _reachable_document_paths(
    documents: dict[str, _ParsedDocument],
    root_paths: set[str],
) -> set[str]:
    """Traverse valid XHTML links starting at nav and linear-spine roots."""

    link_graph: dict[str, set[str]] = {}
    for document in documents.values():
        base_directory = posixpath.dirname(document.path)
        targets: set[str] = set()
        for element in document.root.iter():
            if local_name(element.tag) != "a":
                continue
            href = element.attrib.get("href")
            resolved: tuple[str, str | None] | None
            if isinstance(href, str) and href.startswith("#"):
                resolved = (document.path, href[1:])
            else:
                resolved = resolve_relative_path(base_directory, href)
            if resolved is None:
                continue

            target_path, fragment = resolved
            target_document = documents.get(target_path)
            if target_document is None:
                continue
            if fragment is not None and fragment not in target_document.ids:
                continue
            targets.add(target_path)
        link_graph[document.path] = targets

    reachable = {path for path in root_paths if path in documents}
    pending = list(reachable)
    while pending:
        current_path = pending.pop()
        for target_path in link_graph.get(current_path, set()):
            if target_path in reachable:
                continue
            reachable.add(target_path)
            pending.append(target_path)
    return reachable


# The concrete adapter can be named either descriptively or by its protocol
# role, which keeps composition roots readable without shadowing the domain
# protocol at import sites.
StructuralEpubValidator = EpubStructuralValidator
EpubValidatorAdapter = EpubStructuralValidator
EpubValidator = EpubStructuralValidator
