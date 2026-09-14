<p align="center">
  <img src="docs/assets/bookit-banner.png" alt="BookIT — PDF to EPUB Converter" width="100%">
</p>

<p align="center"><strong>Private, offline PDF-to-EPUB conversion for Windows.</strong></p>

<p align="center">
  <img alt="Python 3.12–3.14" src="https://img.shields.io/badge/Python-3.12%E2%80%933.14-4b2e1f?style=flat-square&logo=python&logoColor=white">
  <img alt="EPUB 3.0" src="https://img.shields.io/badge/EPUB-3.0-74846c?style=flat-square">
  <img alt="Platform: Windows" src="https://img.shields.io/badge/Platform-Windows-4b2e1f?style=flat-square&logo=windows&logoColor=white">
</p>

BookIT converts a batch of selected PDF books into EPUB 3.0 files without an
upload or cloud project. Text-layer pages become selectable, reflowable text;
pages without usable text are retained as full-page images. Each run is a
single queue with a visible active item and a strict sequential guarantee.

## Run from source

The supported Python range is `>=3.12,<3.15`:

```powershell
cd path\to\BookIt
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m pdf_to_epub_converter.app
```

The application is intentionally desktop-only; there is no source-run CLI
conversion command. Startup dependency or application-path failures return
code 2. Useful checks are:

```powershell
python -m pytest
python -m ruff check src tests
python -m mypy src
```

## Queue workflow

1. Choose an export folder.
2. Choose several PDFs, or drop several files into the drop target. Folders,
   non-PDF files, and duplicate sources are rejected with an explanation; a
   valid source already in the queue remains available.
3. Select a book row to edit its title, author, language, and cover policy.
4. Start the queue. Metadata is read first, then books are converted one at a
   time. The active item, stage, progress, and per-item outcome stay visible.
5. If a destination already exists, choose Replace, Skip, or Cancel. Closing
   the prompt is treated as Cancel. A failed item shows its reason and repair
   guidance; Retry failed retries only those items.

The queue freezes the export-folder picker, source admission, row removal,
metadata editors, and cover controls while metadata reading or conversion is
active. Cancel is cooperative: the current operation reaches a safe boundary,
then remaining work is left pending or cancelled according to the queue
state. Completed outputs remain visible.

At the minimum 820 x 720 window size, the queue keeps at least four complete
book rows visible and scrolls when more books are present. After the first book
is added, the drop target compacts to preserve queue space while retaining its
file picker and drag-and-drop support. The Selected book panel keeps its title
and controls clear of the border and sizes fields for the active UI font so
labels and entered text are not clipped.

Cover choices are per book: First page (the default), a selected JPG/PNG, or
No cover. Cover previews are generated only for the selected book and only on
demand; the application never creates page-thumbnail grids.

Generated body pages that contain only a fallback image remain isolated, but
use reflowable, device-width markup with a responsive image so normal reader
navigation—including arrow keys and the mouse wheel—can continue past them.
The standalone cover remains a non-linear fixed-layout item. EPUBs created by
an older build must be reconverted to receive this navigation fix.

The workflow has no autosave timer, draft recovery, remembered folder, project
history, page-review screen, classification editor, manual chapter editor,
EPUB structure preview, relink/reanalysis control, or multi-screen wizard.
Queue state is transient and is not restored on the next launch.

## Safety and privacy

Conversion runs offline. The original PDFs remain at their selected paths.
Project manifests, staged image assets, and temporary workspaces belong to the
application data directory and are cleanup state, not user history. Startup
clears interrupted-session project data before the window opens. On close, the
controller requests cooperative cancellation, waits for `facade.close(wait=True)`
to finish, the runtime closes the scheduler, and the transient repository
state is removed. Source PDFs and user-selected EPUB outputs are never deleted
by this cleanup.

Every EPUB is generated beside its destination in a temporary archive,
validated structurally, and atomically replaced only after validation and the
final cancellation check. Failed validation, I/O, replacement, and
cancellation preserve an existing EPUB.

## Windows packaging

Run the checked-in packaging script to build a one-folder Windows release:

```powershell
.\packaging\build_windows.ps1 -OutputRoot .\outputs -ForceOutput
```

The build audits the collected bundle before creating its ZIP and runs an
offscreen startup smoke test. The release workflow uses Windows Server 2025
and Python 3.14. See [the developer guide](docs/developer-guide.md) for the
packaging contract and [third-party notices](THIRD_PARTY_NOTICES.md) for the
redistribution inventory.

## GitHub releases

Every push to `main` queues the Windows release workflow. It serializes release
runs, refreshes remote tags, selects the next stable `vX.Y.Z` patch tag
(falling back to `[project].version` when no stable tags exist), builds and
smoke-tests the portable bundle, and creates a GitHub Release targeted at the
checked-out source SHA. No tag is created until the full test suite, package
audit, and packaged-application smoke test have succeeded; `gh release create`
then creates the tag at that checked-out SHA.

Manual runs in GitHub Actions can leave `release_tag` blank to use the same
automatic versioning, or provide a stable tag such as `v1.2.3`. The published
asset is named `PDF_to_EPUB_Converter_<version>_Windows_x64.zip`, and packaging
diagnostics are uploaded as workflow artifacts.

See the [user guide](docs/user-guide.md) for the complete interaction model,
the [architecture record](docs/architecture.md) for boundaries and
invariants, and the [developer guide](docs/developer-guide.md) for tests and
extension points.
