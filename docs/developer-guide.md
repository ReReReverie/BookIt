# Developer guide

BookIT is an offline Windows desktop application with a synchronous domain
pipeline behind a single serialized queue. The Qt layer is intentionally thin:
it renders immutable snapshots and forwards user commands to
`QueueApplicationFacade`.

## Development environment

The supported interpreter range is `>=3.12,<3.15`:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

Run the source checks from the repository root:

```powershell
python -m pytest
python -m ruff check src tests
python -m mypy src
```

Set `QT_QPA_PLATFORM=offscreen` for headless widget smoke tests. PySide6 is
optional at import time, but required to construct the window or the Qt
scheduler.

## Source layout

| Path | Responsibility |
| --- | --- |
| `domain` | Standard-library-only models, result contracts, and serialization |
| `analysis` | PDF metadata/text/image extraction, classification, and bounded assets |
| `epub` | EPUB 3 generation, validation, and cancellation-safe replacement |
| `persistence` | Project snapshots, asset transactions, and temporary session state |
| `infrastructure` | Paths, cancellation, progress, and worker scheduling |
| `application/queue.py` | Serialized multi-source orchestration and queue snapshots |
| `ui/models.py` | Immutable queue values and the public UI contract |
| `ui/controller.py` | Qt-free command boundary and selected-row state |
| `ui/widgets.py` | Single queue workspace, cover editor, progress, and conflict dialog |
| `app.py` | Startup cleanup, dependency composition, Qt lifetime, and shutdown |

The UI must not import PDF, EPUB, or persistence implementation details. The
composition root supplies those adapters via `QueueDependencies`.

## Queue contract

`QueueApplicationFacade` is the only user-facing application facade. Its public
operations are:

```python
snapshot() -> QueueSnapshot
subscribe(listener) -> unsubscribe
add_sources(paths) -> QueueSnapshot
remove_item(item_id) -> QueueSnapshot
update_item(item_id, *, title=None, author=None, language=None, cover=None) -> QueueSnapshot
set_export_folder(path) -> QueueSnapshot
start() -> QueueSnapshot
retry_failed() -> QueueSnapshot
resolve_conflict(item_id, operation_id, action) -> QueueSnapshot
preview_cover(item_id) -> CoverPreview
cancel() -> QueueSnapshot
close(wait=True) -> None
```

`QueueDependencies` requires analyzer, exporter, validator, and repository;
`metadata_reader` is an optional injection hook. The default composition passes
only those four required adapters; the queue owns its single worker executor,
cleanup, and lightweight metadata fallback. A caller may still inject an
external scheduler resource for runtime shutdown compatibility, but it is not
part of `QueueDependencies` and it is not a second queue lane.

The queue publishes immutable `QueueSnapshot` values. `QueueState` distinguishes
`IDLE`, `READING_METADATA`, `RUNNING`, `WAITING_CONFLICT`, `CANCELLING`,
`COMPLETED`, and `CLOSED`. `QueueItemStatus` preserves per-row outcomes,
including `FAILED`, `CANCELLED`, and `SKIPPED`. A queue run owns one worker lane
and never starts the next book until the active book has completed, failed,
been skipped, or cancellation has settled.

Rejected inputs are `RejectedSourceView` values rather than exceptions. They
identify non-PDF, directory, missing, or duplicate paths while leaving valid
rows intact. Conversion failures are `QueueItemError` values with a stable
code, visible message, and optional guidance.

## UI rules

The window renders a single workspace containing an export-folder picker,
multi-file chooser/drop zone, queue table, selected-book editor, cover preview,
progress, and actions. Editors, folder selection, add, and remove are disabled
whenever `QueueSnapshot.editing_frozen` is true. The cancel action remains
available during active work.

Cover policy is represented by `CoverChoice`: first page by default, custom
JPG/PNG bytes in memory, or no cover. The window calls `preview_cover` only
for the selected item and only when selection/cover policy changes. No page
thumbnail, page-review, chapter, classification, or EPUB structure-preview
data may be introduced into the UI layer.

The queue facade can publish from a worker thread. `MainWindow` emits those
immutable values through a Qt queued signal before mutating widgets. Widget
callbacks must not perform PDF or EPUB work directly.

Conflict prompts carry the current `item_id` and `operation_id`. Replace,
Skip, and Cancel map to `ConflictAction`; a dialog close/reject maps to Cancel
using those same identifiers. A stale dialog must not resolve a newer conflict.

## Composition and shutdown

`build_application()` resolves application directories, creates the Qt
application, deletes interrupted repository sessions, composes analyzer,
exporter, validator, repository, and queue facade, then shows the window. The
queue owns its serialized executor; the runtime retains a scheduler resource
only when an embedding caller supplies one. The app never resumes a saved
project. Startup errors are converted to an actionable `ApplicationStartupError`
and `main()` returns code 2.

On window close, the controller requests cooperative cancellation when needed,
calls `facade.close(wait=True)`, and detaches its listener. `ApplicationRuntime`
then closes the scheduler and clears the repository-owned transient session.
The source PDF and user output paths are outside that cleanup boundary. No
autosave timer, draft recovery, remembered folder, or close-time project save
exists in this workflow.

## Persistence and export boundaries

The repository owns committed project JSON and referenced image assets. A
complete project snapshot and its assets are staged/committed atomically. The
EPUB exporter receives a read-only snapshot asset source and the structural
validator explicitly. It writes a temporary archive, validates it, checks
cancellation, and only then replaces the requested output. Existing output is
preserved on validation, cancellation, write, or replacement failure.

Analysis must retain the mandatory full-page image fallback for pages without a
usable text layer. Rendering is bounded by domain options; no OCR is part of
the current application.

## Tests and packaging

The tests cover queue admission/rejection, sequential state publication,
metadata and cover edits, freeze rules, conflict dismissal, progress,
failure/retry, cooperative close, and offscreen widget composition. Backend
tests separately cover PDF analysis, persistence, EPUB generation/validation,
cancellation, output preservation, and path safety.

Build the Windows one-folder release with:

```powershell
.\packaging\build_windows.ps1 -OutputRoot .\outputs -ForceOutput
```

The build audits the collected bundle before ZIP creation, then runs an
offscreen packaged startup smoke test. It keeps the three used PySide6
bindings, required PDF/image native dependencies, and only the approved
platform, image-format, and compatible style plugins. See
`packaging/audit_bundle.py` and [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)
for release details.

### GitHub release workflow

`.github/workflows/windows-release.yml` runs on pushes to `main` and on manual
dispatch; it does not run for tag pushes. The workflow uses one concurrency
group with `cancel-in-progress: false`, refreshes tags from `origin`
immediately before version calculation, and computes automatic release tags
from the highest remote stable `vMAJOR.MINOR.PATCH` tag. Pre-release and build
metadata tags are ignored for that baseline. If no stable tag exists, the
workflow uses the stable `[project].version` from `pyproject.toml`.

Manual dispatch accepts optional `release_tag`, `release_title`, and
`prerelease` inputs. A blank `release_tag` uses the automatic calculation; a
nonblank value must be a stable semantic version and is normalized to
`vX.Y.Z`. Duplicate local or remote tags fail before packaging. After the
tests, package audit, and smoke test pass, `gh release create` creates the tag
and release together while targeting the checked-out SHA explicitly. If another
actor creates the same tag between validation and publishing, the release step
fails without leaving a pre-build orphan tag.

## Troubleshooting

- **Startup returns code 2.** Read standard error; it identifies missing Qt,
  adapters, or application-data path failures.
- **A source is rejected.** Confirm it is a regular readable `.pdf`; folders,
  non-PDFs, missing files, and duplicates are intentionally rejected.
- **A row failed.** Read the row's stable reason and guidance, correct the
  source/output/metadata issue, then use **Retry failed**.
- **The queue is paused.** Resolve the current Replace/Skip/Cancel prompt;
  dismissal is intentionally Cancel.
- **A previous EPUB remains unchanged.** This is the expected safety behavior
  when validation, cancellation, writing, or replacement fails.
