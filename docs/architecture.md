# PDF-to-EPUB Converter Architecture

## Scope and layer direction

This is an offline Windows desktop application. It accepts one user-selected
filesystem PDF at a time and produces an EPUB 3.0 with selectable, reflowable
text plus retained
illustrations. There is no network service, cloud project format, or OCR
engine. A page without a usable text layer is exported as an image fallback
and receives a visible warning. Reachable UNC paths are not explicitly
rejected; accessing one is filesystem access selected by the user, not an
application upload. The source tree contains the domain, analysis, EPUB,
persistence, infrastructure, UI contracts, and widget/controller code.
`app.py` composes the Qt application, paths, repository, analyzer, exporter,
validator, scheduler, facade, controller, and window.

The supported Python range is exactly `>=3.12,<3.15`. The stack includes
PySide6, pdfplumber, pypdfium2, pypdf, Pillow, and PyInstaller. PDF-library and
Qt types must not cross into `domain`.

The layers are deliberately one-directional:

1. The UI/application orchestration owns PySide6 views, workers,
   cancellation, progress, and composition. PDF/EPUB work must never run on
   the GUI thread.
2. Analysis opens the PDF, fingerprints it, extracts normalized page data, and
   produces an artifact whose referenced binary assets are staged by the
   application through a project-scoped repository transaction.
3. Domain contains standard-library-only models, result state matrices,
   serialization, and synchronous protocols.
4. Persistence and EPUB adapters implement the protocols and own filesystem,
   PDF, image, and archive-library details.

The synchronous worker protocols are intentional: a PySide6 worker owns the
thread or task scheduling and invokes the synchronous operation. This keeps the
domain independently testable.

## Page, block, and chapter invariants

`PageAnalysis.page_index` is zero-based. A `ConversionProject` requires pages
to be ordered and exactly contiguous (`0..page_count - 1`). Every block has a
unique `reading_order`; exporters sort by that value and never infer a tie
rule. Optional block IDs are also unique within a page.

Text blocks retain a `heading` or `paragraph` role. `PageBreakBlock` is an
explicit block type. The effective classification is the user override when
present, otherwise the detector result:

- `TEXT` permits text blocks and pagebreaks, and does not permit image blocks.
- `IMAGE` requires exactly one `ImageBlock` with `is_full_page=True`, followed
  by exactly one pagebreak; it does not contain text.
- `MIXED` requires at least one text block and one image block and may contain
  pagebreaks. The common reading order is preserved.

When `has_text_layer=False`, the adapter must produce the `IMAGE` shape above,
retain a full-page asset even when `include_images=False`, and add a
`no_text_layer` warning. `include_images` controls optional illustrations only;
it cannot disable mandatory fallback assets.

Chapter ranges are resolved, inclusive integers. They are in bounds, ordered,
and non-overlapping. Gaps are valid and become automatic `Untitled` sections.
No chapter definitions become one automatic `Untitled` section covering all
pages. Chapter IDs, when supplied, are unique. Levels are positive, the first
level is 1, and a level cannot jump by more than one from the preceding entry.

## Project snapshots and asset ownership

The project repository is the ownership boundary for both JSON and binary
assets. An asset has a stable project-scoped ID, MIME type, SHA-256 digest, and
byte size. A read-only `AssetReader` exposes only:

```text
exists(asset_id) -> bool
metadata(asset_id) -> AssetMetadata
read(asset_id) -> bytes
```

Analysis starts a `ProjectSnapshotTransaction`, stages assets with
`stage_asset(asset_id, data, mime_type)`, and commits the complete project and
all staged assets as one new snapshot. Commit is compare-and-swap guarded by
the transaction's base revision. `abort()` discards every staged asset and
reference. A read-only snapshot asset source is passed explicitly to EPUB
export; the exporter never reaches into a global asset store.

The filesystem implementation stores a project below
`%LOCALAPPDATA%\PDFToEPUBConverter\projects\<project_id>` and must validate
IDs, write project JSON atomically, verify asset digest/size on read, and
garbage-collect only assets owned by the deleted project. Temporary files are
outside the committed snapshot until the final replace succeeds.

## Revisions, drafts, and cancellation

`ProjectRepository.save(project, expected_revision=...)` is a committed
complete-snapshot operation. A compare-and-swap mismatch raises a coded
revision conflict. `save_draft` may persist incomplete analysis for recovery,
but it never changes the last committed complete snapshot. Loading a project
without asking for a draft always returns that last-good snapshot.

Draft timing belongs to the caller/UI. `DraftAutosave.schedule()` replaces the
pending value and `flush()` performs the write when the caller's debounce timer
invokes it. `DraftAutosave` owns neither a timer nor a background thread, and
its `cancel()` only drops the pending write.

Adapters may cooperatively raise `CancellationRequested` between pages/assets
and before any replace. `run_analysis` and `run_export` are the application
boundary helpers that normalize that exception to `CANCELLED`. The documented
primary cancellation contract is analysis and export; autosave is scheduled
and tracked separately. Current `run_analysis` cancellation normalization
returns no project and does not persist or promise a recovery draft. The domain
result type can validate an explicitly supplied incomplete project, but that is
not the current analysis flow. A cancelled export has no committed output.
Failed/cancelled export transactions must not replace an existing destination.

The result matrices are strict:

| Result | Required state | Forbidden state |
| --- | --- | --- |
| Analysis `COMPLETED` | complete project, no error code/message | incomplete or missing project |
| Analysis `CANCELLED` | error code `cancelled`; current boundary returns no project | complete project or error message |
| Analysis `FAILED` | no project, stable non-cancel error code, message | missing error details |
| Export `COMPLETED` | committed output path, `output_committed=True`, no validation errors | uncommitted output or errors |
| Export `CANCELLED` | error code `cancelled`, no output path | output replacement or validation errors |
| Export `FAILED` | no output path, stable error code and message | replaced output; validation failures must include findings |

Stable codes distinguish source missing/changed, missing assets, invalid
metadata, validation failure, I/O, replacement failure, cancellation, and
revision conflict.

## Source relinking and stale analysis

`SourceFingerprint` compares content by size and SHA-256; path and timestamp
are not content identity. The application supplies a newly computed fingerprint
or `None` to `ConversionProject.relink`, which returns one of:

- `MATCHED` — same path and content;
- `MOVED_SAME_CONTENT` — a different path with the same content;
- `MISSING` — no readable candidate path;
- `CHANGED_REQUIRES_REANALYSIS` — size or digest differs.

Missing and changed source states block export and reuse of old page analysis.
The moved/same-content result updates the selected path while preserving the
analysis. A changed result retains the analyzed fingerprint and marks the
project stale until a new analysis is committed.

## Strict project JSON and migrations

The v1 envelope is:

```json
{
  "schema_version": 1,
  "project": {
    "project_id": "...",
    "source_path": null,
    "source_fingerprint": null,
    "source_link_status": "matched",
    "metadata": {},
    "page_analyses": [],
    "chapters": [],
    "warnings": [],
    "analysis_complete": false
  }
}
```

Every v1 object has an explicit required field set, including fields whose
value is `null` or an empty array. Unknown keys are rejected recursively.
Duplicate JSON keys and `NaN`/`Infinity` are rejected. Model validation errors
are wrapped as path-bearing `ProjectSerializationError` values. The migration
registry currently supports the provisional v0 shape and resolves its
omitted defaults and chapter ends before strict v1 parsing. Unsupported old
and future versions are rejected. Migrations must advance one version and be
idempotent; canonical serialization uses sorted keys and finite JSON values.

Binary data never appears in this JSON; only asset IDs and metadata references
are serialized.

## EPUB generation and validation

`ExportOptions.epub_version` is exactly `"3.0"`. An `EpubExporter` receives a
`ConversionProject`, `ExportOptions`, a read-only `AssetReader`, and an
`EpubValidator` explicitly. It must:

1. reject incomplete, missing-source, changed-source, invalid-metadata, and
   missing-asset projects before committing output;
2. write an archive to a unique temporary path;
3. emit text, images, pagebreaks, cover metadata, and inclusive sections in
   deterministic reading order;
4. run the validator against the temporary archive and report coded findings;
5. check cancellation; and
6. atomically replace the requested destination only after successful
   validation.

Validation failure, cancellation, and replacement failure leave an existing
   destination untouched.

## Resource limits and security

`AnalysisOptions.render_dpi` is bounded to 36–600. Rendered image width,
height, and total pixels are separately bounded. Adapters must apply these
limits before allocating image buffers. `minimum_image_area_ratio` is a
normalized inclusive threshold; a full-page fallback is always retained.

Only explicit user-selected filesystem paths are accepted. Reachable UNC paths
are not currently rejected, so the offline promise means no application upload,
cloud service, or telemetry—not that Windows can never access a selected network
share. Adapters must avoid initiating network services, shell execution, path
traversal in IDs, and unbounded image or PDF memory retention. Page resources
should be released after normalized domain data and committed assets are
produced.

## Composition root and packaging milestone

`src/pdf_to_epub_converter/app.py` constructs the analyzer, project repository,
EPUB exporter and validator, scheduler, facade, controller, window, and Qt event
loop. Dependencies remain injectable for composition tests. Startup errors are
reported without a traceback at the process boundary, and scheduler cleanup is
owned by the application runtime.

`packaging/pdf_to_epub_converter.spec` resolves `src` relative to the checked-out
project, but it is still labeled for the former placeholder and has empty
`hiddenimports` and `datas` lists. Release packaging must update and verify that
spec against the composed application.

## Test expectations

Domain tests cover model invariants, classification and fallback semantics,
relink outcomes, result matrices, cancellation normalization, strict JSON and
migrations, and the public repository/asset/EPUB protocols. Adapter tests must
separately cover atomic repository writes, staged asset cleanup, PDF
extraction, EPUB structure/validation/output preservation, worker threading,
and a PyInstaller smoke package.
