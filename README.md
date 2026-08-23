<p align="center">
  <img src="docs/assets/bookit-banner.png" alt="BookIT — PDF to EPUB Converter" width="100%">
</p>

<p align="center">
  <strong>Private, offline PDF-to-EPUB conversion for Windows.</strong>
</p>

<p align="center">
  <img alt="Python 3.12–3.14" src="https://img.shields.io/badge/Python-3.12%E2%80%933.14-4b2e1f?style=flat-square&logo=python&logoColor=white">
  <img alt="EPUB 3.0" src="https://img.shields.io/badge/EPUB-3.0-74846c?style=flat-square">
  <img alt="Platform: Windows" src="https://img.shields.io/badge/Platform-Windows-4b2e1f?style=flat-square&logo=windows&logoColor=white">
</p>

BookIT is a Windows desktop application for turning a selected
PDF into an EPUB 3.0 package. Text-layer pages are converted to selectable,
reflowable text. Embedded illustrations are retained when they can be
extracted, and pages without usable text are retained as full-page images.

The conversion pipeline, domain contracts, persistence adapter, EPUB writer,
structural validator, UI controller, and PySide6 widget classes are present.
`pdf_to_epub_converter.app` composes the Qt application, Windows paths,
repository, analyzer, exporter, validator, scheduler, facade, controller, and
main window.

## Current source-run quickstart

The exact supported Python range is `>=3.12,<3.15` (Python 3.12 through 3.14).
From PowerShell:

```powershell
cd path\to\BookIt
python --version
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m pdf_to_epub_converter.app
```

The `dev` extra includes the complete test, lint, type-checking, and packaging
toolchain. The last command starts the desktop UI. A startup dependency or
application-path failure is reported on standard error and returns code 2.
There is no source-run CLI conversion command.

The current source-run checks are:

```powershell
python -m pytest
python -m ruff check src tests
python -m mypy src
```

## Windows releases through GitHub Actions

To create a portable Windows release, open **Actions**, select **Create
Windows release**, and choose **Run workflow**. Enter a semantic version such
as `v0.1.0` (the `v` prefix is optional), then optionally set the release title
and pre-release checkbox. The workflow rejects an existing tag, runs the
checked-in `packaging/build_windows.ps1` packaging process, and uploads an
asset named like
`PDF_to_EPUB_Converter_0.1.0_Windows_x64.zip` to the new GitHub Release.
The release job is pinned to Windows Server 2025 and Python 3.14. It runs the
full test suite, Ruff, and mypy before packaging or creating the release tag.

The one-folder build deliberately ships only the PySide6 Core, Gui, and Widgets
bindings used by the application. Its six functional plugin files are
`platforms/qwindows.dll`, `platforms/qoffscreen.dll`,
`imageformats/qgif.dll`, `qico.dll`, and `qjpeg.dll`, plus one compatible
Windows style. The seven allowed filenames across those categories include
`styles/qwindowsvistastyle.dll` for older PySide6 releases and
`styles/qmodernwindowsstyle.dll` for PySide6 6.11+; a bundle must contain one
style variant available for its PySide6 version. Optional Qt module families,
translations, QML, and other plugin categories are rejected. After the delivery
directory is staged, `packaging/audit_bundle.py` writes
`packaged_bundle_audit.json` and enforces a hard 400 MiB extracted-size ceiling
(350–380 MiB is the informational target). The ZIP is created only after this
audit passes. The build then launches the packaged executable in an isolated
offscreen smoke test; the smoke gate checks startup, application-data creation,
PNG/JPEG decoding, and the WindowsVista style, and writes
`packaged_smoke_test.json`.

The build also runs `packaging/collect_licenses.py` against the resolved build
environment. Exact license and notice files for the shipped distributions,
including the Qt/PySide6 split packages and PDFium notices, are copied into the
bundle with a deterministic `LICENSE_MANIFEST.json`.

## Input support and limits

- Input is one user-selected filesystem PDF path at a time. Reachable UNC
  paths are not explicitly rejected; the application does not upload them.
- The analyzer uses `pypdf` for the PDF summary, `pdfplumber` for positioned
  text and image-region extraction, `pypdfium2` for bounded rendering, and
  Pillow for PNG assets and thumbnails.
- A usable selectable text layer is required for reflowable text. The text
  adapter can fall back from words to characters or plain extracted lines, but
  it does not perform OCR.
- Image-only or otherwise unusable pages become `IMAGE` pages with a visible
  `no_text_layer` warning and a mandatory full-page image fallback. Disabling
  optional illustrations does not disable this fallback.
- Pages are classified as `TEXT`, `IMAGE`, or `MIXED`. Classification is based
  on text volume, embedded-image coverage, overlap, and document-wide margin
  heuristics. These heuristics can produce warnings and are not a promise of
  perfect layout reconstruction.
- Encrypted PDFs are rejected because no password workflow exists. Missing or
  corrupt PDFs fail with a typed analysis error.

## Conversion workflow

1. Fingerprint the selected PDF with size and SHA-256 content identity.
2. Read PDF metadata, extract positioned text and image regions, and detect
   headings, paragraphs, repeated margin lines, and likely chapters.
3. Render bounded image assets and thumbnails, classify each page, and attach
   warnings for fallbacks or uncertain extraction.
4. Keep the project as an immutable, validated snapshot. The UI controller
   and widgets expose metadata, page classifications, cover selection, and
   chapter-range edits through the composed facade and scheduler.
5. Build a deterministic EPUB 3.0 archive in a temporary file, run the
   structural validator, and atomically replace the requested output only
   after validation succeeds.
6. A successful Windows UI can open the EPUB or its containing folder through
   the registered Windows application or Explorer.

## Project and output locations

The default Windows project root is:

```text
%LOCALAPPDATA%\PDFToEPUBConverter\projects
```

Each project owns its state below `<project-id>`:

```text
project.json                 committed complete snapshot
draft.json                   optional incomplete recovery draft
assets\<asset-id>\<sha256>.bin  immutable project-owned image bytes
.staging\<transaction-id>\  temporary transaction files
```

The application also reserves `%LOCALAPPDATA%\PDFToEPUBConverter\cache` and
`%LOCALAPPDATA%\PDFToEPUBConverter\temp` for application-owned workspaces.
The desktop application treats the `projects` tree as a transient session
cache, not user history: it clears saved project directories at startup and
after a normal close before returning to the Import workspace. This cleanup
is scoped to BookIt's repository-owned manifests, drafts, and extracted
assets; it never deletes the source PDF or the user-selected EPUB output.
The EPUB is written to the user-selected output path. The source PDF remains
at its selected location and is represented in project state by its path and
fingerprint; the repository does not copy the source PDF.

## Offline and privacy behavior

Conversion is designed to run offline without an upload or network service.
The application source has no cloud-project or telemetry path. Reachable UNC
source or output paths are not currently rejected, so Windows may access a
network share when the user selects one; this is ordinary filesystem access,
not an application upload. Project JSON, extracted image assets, drafts, and
temporary output use the Windows application-data locations described above.
Project metadata includes the selected source path, PDF fingerprint, book
metadata, page analysis, and warnings, so protect that application-data
directory according to the needs of the machine. Installing dependencies or
building a release may require network access; conversion itself does not
initiate one.

The filesystem adapter validates Windows path components, rejects reparse and
link traversal at its project boundaries, verifies asset size and SHA-256
metadata, separates drafts from committed snapshots, and preserves an
existing output when analysis, validation, cancellation, or replacement
fails.

See [the developer guide](docs/developer-guide.md), [the user guide](docs/user-guide.md),
[the architecture record](docs/architecture.md), and
[third-party notices](THIRD_PARTY_NOTICES.md) for implementation details and
release obligations.
