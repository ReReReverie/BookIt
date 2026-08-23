# User guide

This guide records the Windows desktop workflow exposed by the widget and
controller code, together with behavior enforced by the backend contracts.
`app.py` composes the Qt event loop, repository, conversion adapters, scheduler,
facade, controller, and window. The source entry point starts this desktop
application when its runtime dependencies and Windows application-data paths
are available.

## Import a PDF

1. On the Import screen, choose or drop one PDF file from a filesystem path.
2. The application fingerprints the file and reads its metadata, text layer,
   image regions, and page geometry.
3. Wait for analysis to finish. Progress reports the pages being read and
   rendered; the application does not run PDF work on the GUI thread.

The selected path must resolve to a regular readable PDF. Reachable UNC paths
are not explicitly rejected, so choosing one may cause ordinary Windows access
to a network share. The application does not upload the source or copy it into
the project repository. Encrypted PDFs are not supported because there is no
password prompt. A missing, unreadable, or corrupt file must be fixed or
relinked before export.

## Review and edit

The Review workspace presents page thumbnails, detected page modes, extracted
text, image content, and warnings. Metadata fields include title, author,
language, and cover selection. The export adapter requires a non-empty title,
at least one author, a structurally valid language tag, and a valid optional
publication date.

Project edits are immutable snapshots. The UI/caller owns the debounce timer,
schedules a pending draft after an edit, and calls the autosave flush. The
autosave helper itself owns no timer. The last committed complete snapshot
stays separate from any incomplete recovery draft.

### Page modes

- **Text** keeps headings and paragraphs as selectable, reflowable EPUB text.
- **Image** keeps one full-page image followed by a page break. It is the
  required fallback for a page without usable text.
- **Mixed** keeps text and extracted illustration crops in their detected
  reading order.

The analyzer chooses a mode from text volume, image coverage, overlap, and
document-wide heuristics. A user override changes the effective classification
only when the page content still satisfies the model invariants. Selecting a
different mode does not create text where the PDF has no text layer; OCR is
not available.

### Cover selection

Choose a page number from the cover selector, or choose **No cover**. The UI
does not offer arbitrary image assets: its value is the page index. The
application resolves the selected page to the internal image asset reference
used for export; it does not make a second copy. A valid selection produces a
cover XHTML document, cover metadata, and a non-linear cover spine item. A page
without an image is rejected as a cover selection. Choose **No cover** to emit
the EPUB without a cover document.

### Chapters and page ranges

The analyzer proposes chapter entries from heading candidates. In the
Chapters workspace, the intended controls allow a user to add, remove, rename,
reorder, and assign chapter starts, with title, inclusive start/end page
ranges, and positive levels.

Chapter ranges are zero-based internally and inclusive at both ends. They must
be ordered and non-overlapping. A level cannot jump by more than one, and the
first level is 1. Pages between chapter ranges become automatic `Untitled`
sections. With no chapter entries, all pages become one automatic `Untitled`
section.

## Preview the package structure

The Preview workspace is intended to show the deterministic EPUB member
outline: section documents, navigation, package metadata, cover (when
selected), styles, and image resources. It is a structure preview, not a
promise that every source PDF layout will look identical after reflow.

## Export and validation

1. Select an `.epub` destination.
2. If that path already exists, confirm replacement explicitly.
3. Start export and watch generation and validation progress.
4. Review warnings and any validation findings. A successful result reports
   the committed output path and enables Open EPUB/Open folder actions.

The exporter builds a temporary archive beside the destination, validates its
ZIP, EPUB container, package metadata, manifest, spine, navigation, XHTML,
resource links, and cover relationships, and only then atomically replaces the
destination. A failed validation, I/O error, replacement error, or
cancellation leaves an existing destination untouched.

## Open the result

On Windows, Open EPUB uses the registered application for the output file and
Open folder opens its containing directory in Explorer. These helpers use
Windows ShellExecute and are not cross-platform UI behavior.

## Relink and reanalyze

If the source moved, use Relink PDF and select the candidate file. The
comparison uses file size and SHA-256 content identity:

- `MATCHED`: the same path and content remain available;
- `MOVED_SAME_CONTENT`: the path changed but the content matches, so the
  analysis can be reused;
- `MISSING`: no readable candidate was selected, so export is blocked; and
- `CHANGED_REQUIRES_REANALYSIS`: content differs, so the old page analysis may
  not be reused.

Use Re-analyze after selecting a changed source. A changed source keeps the
old analyzed fingerprint until a new analysis is committed; this prevents
exporting stale content. Reanalysis can produce new warnings, chapters, and
assets.

## Autosave and session cleanup

Autosave can debounce edits and write an incomplete `draft.json` under the
project directory. The UI/caller owns the timer, records the pending edit, and
invokes the flush. `DraftAutosave` only coalesces the supplied project values;
it does not create or own a timer or background thread. A draft does not
replace `project.json` and cannot make an incomplete project exportable.

When closing while a draft write is pending or active, the controller flushes
or waits for it and reports that closing is blocked if the write fails. After
the worker scheduler has stopped, the application removes its transient
project manifests, drafts, and extracted assets. A later launch always opens
the blank Import workspace, including after a prior build or an interrupted
session. This cleanup never touches the source PDF or the selected EPUB path.

## Warnings and fallbacks

Warnings are attached to the project or a page and should remain visible in
Review and after export. Common conditions include:

- `no_text_layer`: the page is retained as a full-page image;
- `ambiguous_image_overlap` or `low_text_volume`: the detector could not
  safely separate text from a page-scale image;
- `image_crop_failed`: an illustration could not be cropped and may be
  omitted from a mixed page;
- repeated margin/page-number removal: repeated headers, footers, or
  conventional page numbers were omitted from selectable text; and
- cross-page continuation/dehyphenation: the analyzer detected a likely
  paragraph continuation and may add a visible marker or remove a line-break
  hyphen.

Warnings do not mean that OCR will be attempted. Inspect the generated EPUB
when the source uses unusual reading order, decorative text, complex tables,
or scanned pages.

## Cancel an operation

The primary Cancel action requests cooperative cancellation of analysis or
export. The worker checks between pages, assets, archive members, and before
output replacement, so cancellation may wait for the current PDF or filesystem
operation. A cancelled export has no committed output and does not replace an
existing file. A cancelled analysis is not a complete project and does not
promise a recovery draft. Autosave has a separate pending/write lifecycle and
is not part of this cancellation guarantee; only an explicitly scheduled
autosave flush can create or update `draft.json`.

## Privacy and local data

The application is designed for offline conversion. It has no account, cloud
project, upload, or telemetry workflow in the current source. The project
directory stores the selected source path, size/SHA-256 fingerprint, metadata,
warnings, JSON state, and extracted image assets. The original PDF stays at its
selected path. Application project data and temporary archives use the Windows
application-data directories. A selected source or output may be on a reachable
UNC path because those paths are not currently rejected; that filesystem access
is controlled by Windows, not by an application upload service. Use appropriate
Windows permissions and cleanup practices for sensitive documents.
