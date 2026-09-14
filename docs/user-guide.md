# User guide

BookIT presents one queue workspace. It accepts several PDF files, lets you
make small per-book metadata and cover choices, then writes one EPUB 3.0 per
book into a selected folder. Conversion is offline and queued work is
strictly sequential.

## Add books

1. Choose an existing export folder.
2. Click **Choose PDF files** and select one or more PDFs, or drag files onto
   the drop target.
3. Inspect the queue rows. A source is admitted only once; folders and
   non-PDF files appear in the rejected-source feedback with a reason.

The queue accepts filesystem paths only. It does not import a folder or scan
directories recursively. A valid source already in the list is not removed
when another selected path is rejected.

## Edit the selected book

Select a row to edit its title, author, and language. The fields are local
queue values and are sent to the application facade when editing finishes.
The exporter still validates the final metadata before publishing an EPUB.

Choose one cover policy per row:

- **First page** is the default and uses the analyzed first-page asset.
- **Custom JPG/PNG** reads a bounded image into the active queue item.
- **No cover** omits the cover document.

Only the selected book has a cover preview. The facade generates it on demand;
there is no page-thumbnail strip, page review, or full-document preview.

## Start and monitor

Click **Start queue** after choosing a folder and adding at least one book.
Book metadata is read first, then each book is analyzed/exported in order. The
active row shows its stage and progress. Completed rows and output paths stay
visible while later rows run.

While the queue is reading metadata or converting, the source drop target,
folder picker, remove action, metadata fields, and cover controls are frozen.
The queue still exposes active progress and **Cancel**.

## Existing destinations

When an output filename already exists, BookIT pauses before replacement and
offers:

- **Replace** — atomically replace the existing EPUB after successful
  generation and validation;
- **Skip** — mark this book skipped and continue with the next one; or
- **Cancel** — stop the queue without replacing the destination.

Closing or dismissing the conflict dialog is equivalent to **Cancel**. The
dialog includes the item and operation identifiers internally so a stale
response cannot resolve a newer conflict.

## Failures and retry

A failed row stays in the queue with a stable reason and, when available,
repair guidance. Successful rows are not rerun. **Retry failed** sends only
failed rows back through the queue; it does not retry completed, skipped, or
pending rows. Rejected source feedback is separate from conversion failures.

EPUB output is built in a temporary archive, structurally validated, and
atomically replaced only after validation. Validation, cancellation, write,
or replacement failure leaves any existing EPUB untouched.

## Cancel and close

**Cancel** requests cooperative cancellation. The active adapter reaches its
next safe boundary, then the queue publishes a terminal/cancelled state and
leaves completed outputs intact. It does not perform an autosave.

Closing the window follows the same boundary: the controller requests cancel
when work is active, calls `facade.close(wait=True)`, and waits for worker
cleanup before the window closes. The application runtime then closes its
scheduler.

## Session lifetime and privacy

The application does not restore a prior project. Repository manifests,
staged image assets, and temporary files are an interrupted-session cache.
Startup removes old BookIT-owned project data before opening the workspace;
normal close removes it again. This cleanup never deletes the source PDFs or
the user-selected output folder/files.

The original PDF remains at its chosen path. There is no account, upload,
cloud project, telemetry, OCR, or network conversion service. A selected UNC
path may still be accessed by Windows as ordinary filesystem I/O.

## Intentionally removed workflows

The queue workspace does not expose autosave timers, draft recovery,
remembered folders, project history, page classification editing, manual
chapter controls, EPUB structure preview, relinking/reanalysis, page review,
or a multi-screen wizard. These are not hidden recovery paths; queue state is
transient by design.
