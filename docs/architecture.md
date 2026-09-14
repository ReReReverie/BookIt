# BookIT architecture

## Scope

BookIT is an offline Windows desktop application. It accepts several
user-selected PDFs and writes one EPUB 3.0 per admitted book. Text-layer pages
are converted to selectable text, while pages without a usable text layer
retain a mandatory full-page image fallback. There is no cloud project,
upload, telemetry, OCR, or network conversion service.

The supported Python range is `>=3.12,<3.15`. PDF/image and Qt dependencies
must not cross into `domain`.

## Layer direction

1. `ui` renders immutable queue snapshots and sends user commands.
2. `application` serializes metadata reading and conversion, owns queue state,
   and maps adapter outcomes to queue item errors.
3. `analysis` fingerprints PDFs and produces normalized page data plus bounded
   asset payloads.
4. `epub` generates/validates EPUB archives and atomically publishes outputs.
5. `persistence` owns project snapshots and image assets.
6. `infrastructure` supplies paths, cancellation, progress, and worker lanes.
7. `domain` defines standard-library-only values, invariants, and protocols.

Synchronous analysis and export are intentional. They run inside the worker
lane selected by the application facade; the Qt GUI thread only handles
signals and widget state.

## Queue boundary

`QueueApplicationFacade` is the only application service exposed to the UI.
It receives explicit `QueueDependencies`:

```text
analyzer, exporter, validator, repository,
metadata_reader (optional)
```

The four adapters are the composition root's required dependencies. The
optional metadata reader is an injection hook; when it is absent, the queue
uses its built-in lightweight PDF metadata reader. The queue owns its executor
and cleanup; no scheduler or persistence callback is part of this dependency
object. The service owns one serialized lane. The state sequence is:

```text
IDLE
  -> READING_METADATA
  -> RUNNING
  -> (WAITING_CONFLICT -> RUNNING)*
  -> COMPLETED
```

Cancellation may move active work through `CANCELLING`; close ends in
`CLOSED`. The next queue item cannot start before the active item has reached a
terminal outcome. A failed item does not erase completed items, and
`retry_failed()` selects only failed rows.

Admission normalizes paths and rejects folders, non-PDF files, missing files,
and canonical duplicates as `RejectedSourceView` values. A rejection is
displayed without discarding valid inputs. Metadata defaults come from the
lightweight reader when available; title, author, language, and cover policy
remain per-item queue values.

## UI boundary

The controller is Qt-free. It stores the latest `QueueSnapshot`, a selected
item ID, and subscriber callbacks. It does not construct projects, run
adapters, persist drafts, or schedule timers.

The window has one workspace:

```text
export folder
multi-PDF chooser/drop zone
queue rows and rejection feedback
selected-book editor (title, author, language, cover)
selected cover preview
start / cancel / retry failed / remove
active progress and status
```

`QueueSnapshot.editing_frozen` controls the folder picker, source admission,
remove action, metadata fields, and cover controls while work is active.
Selection remains available so the user can inspect rows. `MainWindow` bridges
facade callbacks to the GUI thread through a queued Qt signal.

Cover policy is `first_page` by default, `custom` for in-memory JPG/PNG bytes,
or `none`. `preview_cover(item_id)` is called only on the selected item and on
demand. Page thumbnails, page-review data, classification controls, manual
chapters, EPUB structure preview, relinking, reanalysis, autosave, and draft
recovery are deliberately outside this architecture.

## Conflict and cancellation semantics

Before replacing an existing destination, the queue publishes a
`QueueConflict(item_id, operation_id, output_path)`. The UI offers Replace,
Skip, and Cancel. Every response includes the current identifiers; a stale
response is rejected by the facade. Closing or dismissing the dialog is mapped
to `ConflictAction.CANCEL`.

Cancellation is cooperative. Adapters check between pages/assets/archive
members and before output replacement. A close request calls `cancel()` when
necessary, then `facade.close(wait=True)`. The runtime closes the scheduler
after the facade has drained and finally clears BookIT-owned transient session
data.

## Persistence and session lifetime

The repository is the ownership boundary for project JSON and referenced image
assets. Complete snapshots stage assets before publishing references, use
compare-and-swap revisions, and preserve the last complete snapshot on failed
or cancelled work. Temporary archive files are created beside the requested
output and removed after each operation.

Project directories under
`%LOCALAPPDATA%\PDFToEPUBConverter\projects` are a transient session cache,
not history. Startup clears interrupted project/draft/assets before showing a
window; close clears them after worker cleanup. The source PDF and selected
EPUB output are never targets of this cleanup. The application never restores a
prior project or remembers an export folder.

## EPUB transaction

The exporter receives a complete project, an `ExportOptions` value, a scoped
read-only asset source, and an `EpubValidator`. It:

1. validates source, metadata, project completeness, and asset closure;
2. generates an archive in a unique temporary path;
3. validates ZIP/container/package/spine/navigation/resource relationships;
4. checks cancellation; and
5. atomically replaces the requested destination.

Validation findings, write errors, replacement errors, and cancellation are
mapped to a failed/cancelled queue item. An existing destination remains
untouched unless the full transaction succeeds.

## Composition root

`app.py` creates `QApplication`, resolves safe application directories, clears
old repository sessions, constructs analyzer/exporter/validator/repository,
creates `QueueDependencies`, then instantiates `QueueApplicationFacade`,
`MainWindowController`, and the window. The queue owns its serialized executor;
an optional scheduler resource can be supplied by an embedding caller for
shutdown compatibility. No saved project is loaded during startup.

`ApplicationRuntime.close()` is idempotent and owns shutdown order:

```text
controller.close(wait=True)
  -> facade.cancel() when active
  -> facade.close(wait=True)
scheduler.close(wait=True)
clear_persisted_projects(repository)
```

## Resource and security constraints

PDF rendering is bounded by `AnalysisOptions` before image buffers are
allocated. Filesystem adapters validate application-owned path components,
asset IDs, digests, and sizes. Only explicit user paths enter the queue.
Reachable UNC paths may be used by Windows as ordinary filesystem access; the
application does not upload them. Repository cleanup must stay scoped to its
verified application root and must never follow an untrusted reparse point.

## Verification expectations

Tests cover queue admission and duplicate rejection, sequential state
publication, editor/folder freeze, selected cover preview, conflict dismissal,
progress, item failures, retry-only-failed behavior, cooperative close, and
offscreen composition. Backend tests cover PDF extraction, asset/repository
transactions, EPUB validation, cancellation/output preservation, path safety,
and the Windows packaging smoke path.
