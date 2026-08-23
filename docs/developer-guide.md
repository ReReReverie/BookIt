# Developer guide

This guide describes the current source tree and the contracts joined at the
desktop composition boundary. The backend is synchronous and testable; the UI
scheduler owns worker execution and Qt event-loop integration when the
composition root is available.

## Development environment

The exact supported interpreter range is `>=3.12,<3.15`, as declared by
`pyproject.toml`:

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m pip install ReportLab
```

The base install declares Pillow, PySide6, pdfplumber, pypdf, and pypdfium2.
The `dev` extra adds PyInstaller, pytest, pytest-qt, mypy, and ruff, but it is
not self-contained for the current test suite: analysis tests import ReportLab
to create temporary PDFs, and ReportLab is not yet declared in the project
extras. Keep the explicit install above until the packaging configuration adds
it. Version ranges are lower bounds rather than a release lock. The packaging
agent must record the final resolved versions and regenerate the license
inventory for each portable build; see
[THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).

## Source layout

| Path | Responsibility | Allowed dependencies |
| --- | --- | --- |
| `src/pdf_to_epub_converter/domain` | Immutable models, result matrices, protocols, and strict JSON serialization | Python standard library only |
| `src/pdf_to_epub_converter/analysis` | PDF fingerprinting, metadata/text/image extraction, classification, bounded rendering, and analysis artifacts | PDF libraries and Pillow; no Qt |
| `src/pdf_to_epub_converter/epub` | EPUB member generation, structural validation, and atomic export transaction | Python XML/ZIP plus domain contracts; no Qt or PDF types |
| `src/pdf_to_epub_converter/persistence` | Project snapshots, asset bytes, drafts, source fingerprints, and compare-and-swap revisions | Filesystem and domain serialization |
| `src/pdf_to_epub_converter/infrastructure` | Windows-safe paths, temporary workspaces, cancellation, progress, task runner, filenames, and shell opening | OS/threading and optional PySide6 task-runner boundary |
| `src/pdf_to_epub_converter/ui` | Immutable view values, commands, dependency-injection protocols, Qt compatibility guard, controller, and widgets | No PDF, EPUB, or persistence adapter details |
| `src/pdf_to_epub_converter/app.py` | Desktop composition root and process entry point | Application, adapter, infrastructure, persistence, and UI wiring |
| `tests` | Domain, adapter, persistence, infrastructure, and EPUB contract tests | Test-only dependencies |

The dependency direction is one way: the domain defines stable synchronous
contracts, adapters implement them, and the application/UI composition layer
owns scheduling and presentation. PDF, Qt, archive, and filesystem types must
not cross into `domain`.

## Core domain model

`ConversionProject` is a frozen, validated snapshot. Its page analyses are
zero-based and contiguous; chapters are ordered, non-overlapping, and use
inclusive page ranges. It also carries book metadata, source path and
fingerprint, source-link status, warnings, asset references, and the
`analysis_complete` flag. `can_export` is true only for a complete project
with a resolved source identity and at least one page.

`PageAnalysis` stores the detector result and an optional user override. The
downstream classification is `effective_classification`, which is the
override when present and the detector result otherwise:

- `TEXT` may contain text blocks and page breaks, but no image blocks.
- `IMAGE` contains exactly one full-page `ImageBlock`, followed by exactly one
  `PageBreakBlock`, and no text blocks.
- `MIXED` contains at least one text block and one image block; their
  `reading_order` values are preserved.

A page with `has_text_layer=False` must be `IMAGE` and must contain exactly
  one `no_text_layer` warning. `include_images` controls optional
illustrations, not this mandatory fallback.

`ContentBlock` is the union of:

- `TextBlock`, represented by `HeadingBlock` or `ParagraphBlock`, with text,
  optional bounds, a semantic kind, and a unique reading order;
- `ImageBlock`, which references a project asset ID and records MIME type,
  bounds, alternative text, reading order, and whether it is full-page; and
- `PageBreakBlock`, which preserves a page boundary in the EPUB stream.

Binary bytes are not stored in the domain or project JSON. `AssetMetadata`
stores the asset ID, MIME type, SHA-256 digest, and byte size. A project
repository or analysis artifact owns the bytes and exposes them through the
`AssetReader` protocol.

## Analysis boundary

`PdfProjectAnalyzer` accepts one user-selected filesystem path and
`AnalysisOptions`. Reachable UNC paths are not explicitly rejected. It:

1. checks the path and computes a content fingerprint;
2. reads page count and PDF metadata with `pypdf`;
3. extracts positioned words, then characters, then plain text lines with
   `pdfplumber`;
4. detects repeated headers/footers and page numbers, reconstructs paragraphs,
   identifies heading candidates, and detects image regions;
5. classifies pages using bounded text/image heuristics and marks likely
   cross-page continuations;
6. renders required full-page images and optional illustration crops through
   `pypdfium2`, encodes PNGs with Pillow, and creates bounded thumbnails; and
7. creates a complete `ConversionProject` with warnings and detected chapters.

`analyze()` returns an `AnalysisResult` without retaining binary payloads.
`analyze_artifact()` returns a `PdfAnalysisArtifact` containing the project,
referenced image assets, and preview thumbnails. The composition root should
pass the artifact assets to `stage_analysis_assets()` and an explicit
project-scoped snapshot transaction. The analyzer does not perform OCR.

Rendering options are bounded before image allocation: DPI is 36 through 600,
and width, height, and total pixel limits are independently enforced. PDF
pages and Pillow images are closed after normalization. Encrypted PDFs are
rejected because there is no password contract.

## EPUB boundary

`build_epub_package()` creates deterministic members without touching the
requested destination. It emits an uncompressed `mimetype`, container and
package metadata, navigation, CSS, image resources, and XHTML documents. Text
pages use reflowable XHTML. Image-only documents use fixed-layout properties;
mixed documents retain selectable text and cropped illustrations. The UI
selects a cover by zero-based page index, not by arbitrary image asset ID; the
composition/facade boundary resolves that page to the internal image asset
reference used by the domain. A resolved cover asset produces `cover.xhtml`,
cover metadata, and a non-linear cover spine item. No cover is emitted when no
cover page is selected or the selection cannot resolve to a valid image asset.

`ConversionProject.export_sections()` resolves user chapters into inclusive
sections. Missing ranges become automatic `Untitled` sections; with no chapter
definitions, the complete page range becomes one automatic section.

`EpubStructuralValidator` checks the ZIP archive, safe member paths, EPUB
container, package metadata, manifest, spine, navigation, XHTML, resource
closure, links, and cover relationships. `EpubExporter` writes a unique
temporary archive beside the destination, validates it, checks cancellation,
and uses `os.replace` only after successful validation. A failed or cancelled
export does not replace an existing destination.

## Persistence boundary

`LocalProjectRepository` defaults to
`%LOCALAPPDATA%\PDFToEPUBConverter\projects` on Windows. One project directory
contains `project.json`, optional `draft.json`, immutable content-addressed
asset files, and transaction staging directories. Complete saves use a
compare-and-swap revision token. Asset closure, MIME type, size, and SHA-256
are verified before a manifest is published.

Drafts are intentionally separate from committed snapshots. `DraftAutosave`
only coalesces values supplied through `schedule()` and writes when its caller
invokes `flush()`. The caller/UI owns the debounce timer and schedules that
flush; `DraftAutosave` creates no timer or background thread. `cancel()` drops
only the pending write. `load_snapshot()` never returns a draft. A draft-only
project remains listable so a recovery UI can offer it. Source PDFs are not
copied into this repository. The desktop composition root deliberately does
not offer that recovery path: `app.py` clears every repository-listed project
before constructing the controller and again after normal scheduler shutdown,
then leaves the controller's initial `UiState` on `IMPORT`. Repository and
facade resume methods remain available for isolated integrations and tests,
but are not called by the desktop launcher.

## UI and application responsibilities

`ui/models.py` defines the intended presentation contract. `UiScreen` includes
`IMPORT`, `REVIEW`, `CHAPTERS`, `PREVIEW`, `PROGRESS`, and `COMPLETED`.
`ProjectView`, `PageReviewItem`, `ChapterView`, `StructureItem`, warning and
validation views, and `UiState` are immutable values. Events cover import,
metadata edits, page-classification edits, chapter edits, output selection,
export, cancellation, retry, relink, reanalysis, opening the output/folder,
and close handling.

`ConversionFacade` exposes the domain-facing operations. `OperationScheduler`
must execute synchronous facade work away from the GUI thread and deliver
callbacks on the GUI thread. `ui/controller.py` coordinates the single-project
workflow, `ui/widgets.py` provides the import/review/chapters/preview/progress
and completion pages, and `ui/qt_compat.py` keeps importing non-Qt contracts
possible when PySide6 is absent. `app.py` now composes the `QApplication`,
application paths, repository, analyzer, exporter, validator, scheduler,
facade, controller, and window. It converts startup failures to a readable
standard-error message and exit code 2 and closes the scheduler after the Qt
event loop exits.

## Cancellation, progress, and errors

`CancellationTokenSource` owns a one-way, idempotent `threading.Event` and
passes a read-only token to adapters. Analysis checks between pages and image
work. EPUB generation and validation check between assets/members and before
the final replacement. Cancellation is cooperative, so a request may wait for
the current library call to return.

The primary conversion cancellation contract covers analysis and export.
Autosave has a separate pending flag and task handle: the caller schedules and
flushes it independently, and the primary operation cancel action does not
control it. Cancelling analysis does not schedule or promise a recovery draft;
only the separate draft-persistence flow can write one.

`ProgressUpdate` reports `ANALYSIS`, `EXPORT`, or `VALIDATION` units and an
optional current page. `AnalysisProgressAggregator` produces a monotonic
single-stage value. `ExportProgressAggregator` weights generation at 80%
and validation at 20%. The UI must ignore adapter exceptions crossing the
thread boundary and surface typed `TaskFailure`/result values instead.

Use `run_analysis()` and `run_export()` at application boundaries. They map
`CancellationRequested` to a `CANCELLED` result and other failures to stable
codes such as `source_missing`, `source_changed`, `missing_asset`,
`invalid_metadata`, `validation_failed`, `io_error`, and
`output_replace_failed`.

The result matrices are strict:

| Operation | Completed | Cancelled | Failed |
| --- | --- | --- | --- |
| Analysis | Complete exportable project, no error | `cancelled` code and no promised recovery draft | No project, non-cancel code and message |
| Export | Committed destination, no validation errors | No output path and no replacement | No replacement; validation failures include coded findings |

## Tests, checks, and fixtures

Run the repository checks from the project root:

```powershell
python -m pytest
python -m ruff check src tests
python -m mypy src
```

The tests cover model invariants, classification and fallback shape,
serialization/migrations, asset and repository transactions, relinking,
progress and cancellation, EPUB generation/validation, output preservation,
Windows path safety, and the optional Qt import/task-runner guard. There are
no checked-in PDF fixtures beyond `tests/fixtures/.gitkeep`; the analysis
tests generate temporary PDFs and images with ReportLab and Pillow.

`pytest-qt` is declared for the Qt test layer. `tests/test_ui.py` exercises the
controller and widget/import guard behavior; it does not replace a clean
Windows smoke test of the composed desktop application. Platform-
specific Windows tests are skipped when run on another operating system.

## Packaging process

The wheel uses Hatchling and the `src` layout. The declared GUI script is
`pdf-to-epub-converter = pdf_to_epub_converter.app:main`.
`packaging/pdf_to_epub_converter.spec` resolves paths relative to the project
and builds the live application as a Windows one-folder distribution. It keeps
the PDFium, Pillow, cryptography, and other non-Qt native dependencies needed by
the application while explicitly limiting PySide6 to the Core, Gui, and Widgets
bindings. The corresponding custom hooks retain the native dependencies of
those modules but allow only the three functional Qt plugin categories used by
the application:

- `platforms/qwindows.dll` and `platforms/qoffscreen.dll`;
- one compatible style, either `styles/qwindowsvistastyle.dll` on older
  PySide6 releases or `styles/qmodernwindowsstyle.dll` on PySide6 6.11+; and
- `imageformats/qgif.dll`, `qico.dll`, and `qjpeg.dll`.

There are six functional plugin files in a bundle and seven allowed filenames
across the two style-plugin version variants. The audit requires one available
compatible style for the installed PySide6 version. The smoke gate verifies the
`WindowsVista` style key regardless of which compatible filename supplies it.
Translations, QML/Quick, WebEngine, and other optional Qt module/plugin
families are not part of the release bundle and are rejected by the bundle
audit.

Build a portable distribution with the checked-in script:

```powershell
.\packaging\build_windows.ps1 -OutputRoot .\outputs -ForceOutput
```

The script creates or reuses `packaging/.venv`, resolves the packaging
dependencies, records `pip-inspect.json` and `requirements-resolved.txt`, and
collects exact license/notice files with
`packaging/collect_licenses.py`. The generated distribution-specific files and
`LICENSE_MANIFEST.json` are copied into the portable bundle; the build fails if
a required distribution or license file is missing.

After the delivery directory is copied and checked for source PDFs or generated
EPUBs, the script runs the real bundle audit:

```powershell
python packaging/audit_bundle.py `
  --bundle .\outputs\PDF_to_EPUB_Converter_Windows_x64 `
  --result .\outputs\packaged_bundle_audit.json `
  --max-size-mib 400
```

The audit report is deterministic, contains relative paths and stable error
identifiers, requires the three Qt/PySide6 modules, the five fixed plugin files,
and one of the two compatible style filenames (seven allowed filenames across
the version variants), and enforces the hard 400 MiB extracted-size ceiling. A
bundle exactly at the ceiling passes; 350–380 MiB is an informational preferred
range. The ZIP is created only after the audit passes. The subsequent isolated packaged smoke
test sets `QT_QPA_PLATFORM=offscreen` and the opt-in
`PDF_TO_EPUB_CONVERTER_SMOKE_TEST=1`; it verifies startup and application-data
creation plus the Qt image-decoder and WindowsVista-style capabilities. Both
`packaged_bundle_audit.json` and `packaged_smoke_test.json` are release
diagnostics and are uploaded by the GitHub Actions workflow even when a build
step fails.

## Extension points

### OCR

OCR is deliberately absent. Add it as an analysis adapter behind
`ProjectAnalyzer` or a narrowly scoped companion protocol. OCR output should
be normalized to the existing `TextBlock`/`PageAnalysis` model, preserve page
and block warnings, honor cancellation and rendering limits, and keep OCR
library types out of `domain`. Add explicit tests for language data, image
fallbacks, privacy behavior, and the new dependency's license files.

### Future CLI

A CLI can reuse `run_analysis()`, `run_export()`, `LocalProjectRepository`,
the asset reader/transaction protocols, and the EPUB validator. It should
inject progress and cancellation reporters, accept only explicit user-supplied
filesystem paths, and avoid importing UI widgets or adding network/upload
behavior. Reachable UNC paths are currently within the filesystem boundary.
Add a separate console entry point only when a real CLI service exists.

## Troubleshooting

- **The application exits with code 2 before showing a window.** Read the
  standard-error message. The composition root uses this code for missing Qt,
  invalid/unavailable application-data paths, missing conversion dependencies,
  and other startup failures.
- **`pdfplumber` or `pypdfium2` is unavailable.** Recreate/activate the venv and
  install the project runtime dependencies. The analyzer raises a typed
  `PdfDependencyError`: `pdfplumber` is required for positioned extraction and
  `pypdfium2` for bounded rendering.
- **PySide6 is unavailable.** Analyzer imports are independent of this UI
  failure. Constructing Qt widgets or the Qt task runner raises an actionable
  `QtUnavailableError`; install the declared PySide6 runtime dependency before
  starting the desktop UI.
- **A PDF is rejected.** Check that the path is a regular readable file, that
  it is not encrypted, and that it is not corrupt. A changed source must be
  re-fingerprinted and reanalyzed.
- **A page is shown as an image.** Inspect its `no_text_layer`,
  `ambiguous_image_overlap`, or `low_text_volume` warning. No OCR fallback is
  available, so an image-only page cannot become selectable text automatically.
- **Export is disabled or fails.** A complete analysis, resolved source, nonempty
  title, at least one author, valid language, valid optional publication date,
  closed asset references, and mandatory EPUB validation are required.
- **A previous EPUB was replaced unexpectedly.** Export writes beside the
  destination and replaces only after validation and the final cancellation
  check. Inspect the replacement error and filesystem permissions before
  retrying.
- **A draft is present after interruption.** It came from an explicitly
  scheduled autosave flush, not from the analysis cancellation result. Draft
  state is separate recovery data; `load_snapshot()` keeps using the last
  committed complete snapshot.
