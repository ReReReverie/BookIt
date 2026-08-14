# Architecture and domain contract review

## Verdict

| Area | Verdict | Reason |
| --- | --- | --- |
| Architecture | **FAIL** | The layer direction is sensible, but the asset/persistence transaction, relink/autosave state, EPUB validation boundary, and runnable/packaging composition root are not specified well enough to implement safely. |
| Domain contracts | **FAIL** | The models provide useful vocabulary and basic validation, but they do not enforce the page/chapter/export invariants promised by the architecture. Result, cancellation, serialization, and asset error semantics are incomplete. |

The domain package is correctly free of Qt/PDF/filesystem imports (`docs/architecture.md:11-12`, `src/pdf_to_epub_converter/domain/*`). The classification override, external asset IDs, fingerprint content comparison, and versioned envelope are good foundations. They are not sufficient as implementation contracts yet.

No builds or tests were run, as requested. The inspected `tests` tree contains only `tests/__init__.py` and `tests/fixtures/.gitkeep`.

## Blocking issues

### P0 — The application/package entry point is not present

`pyproject.toml:28-32` declares `pdf_to_epub_converter.app:main`, but there is no `src/pdf_to_epub_converter/app.py` in the inspected tree. `PyInstaller` is only an optional dependency (`pyproject.toml:19-25`); there is no spec/configuration or documented composition root. This contradicts the required UI/application boundary and PyInstaller deliverable (`docs/architecture.md:18-20`, `:11-12`). A later agent cannot produce a runnable Windows application from the current public surface.

Required correction: add and document the composition root that wires the analyzer, repository, asset store, EPUB exporter/validator, and PySide6 workers; make the declared entry point importable; add a reproducible PyInstaller configuration and a launch/package smoke acceptance case.

### P0 — Asset ownership and atomicity are not a usable contract

The architecture requires image references to survive autosave and be readable by EPUB export (`docs/architecture.md:59-62`, `:84-95`, `:143-146`). However:

- `AssetStore.put`/`read` (`src/pdf_to_epub_converter/domain/contracts.py:94-103`) have no project scope, existence check, delete, metadata lookup, or atomic/ durable-write guarantee. `read` returns bytes but not the stored MIME type.
- `ProjectRepository.save`/`delete` (`contracts.py:78-92`) have no relationship to the asset store, despite the architecture saying `delete` owns project assets.
- `EpubExporter.export` (`contracts.py:62-74`) does not accept an `AssetStore` or a validator. “Configured AssetStore” is mentioned only in prose (`docs/architecture.md:143-146`), so dependency injection and failure behavior are undefined.

This permits JSON to commit references before assets, orphaned assets after cancellation, and an exporter that cannot distinguish a missing asset from a bad image. It also leaves cover asset existence and MIME handling to undocumented conventions.

Required correction: define one explicit asset lifecycle boundary. It must specify project/asset ownership, put/read/delete/exists or equivalent operations, MIME behavior, missing-asset errors, durable ordering, cleanup, and whether project JSON plus assets are committed as one snapshot. Define how the exporter receives that dependency and how a failed/cancelled operation preserves the last valid project/output.

### P0 — Chapter semantics cannot produce a deterministic TOC

`ChapterDefinition` (`src/pdf_to_epub_converter/domain/models.py:328-347`) allows `end_page_index=None`, but neither the model nor `docs/architecture.md:63-66` defines whether that means “through the next chapter,” “through the last page,” or an incomplete edit. `ConversionProject.__post_init__` (`models.py:350-387`) checks only types and duplicate page indexes; it does not validate chapter order, bounds against analyzed pages, overlap/gaps, nesting, or unique IDs. Serialization preserves the ambiguity (`serialization.py:224-247`).

The exporter therefore cannot reliably apply inclusive ranges or construct navigation. The same problem exists for page lists: duplicate indexes are rejected, but source order/contiguity is not required. A `TEXT` page may contain image blocks, an `IMAGE` page may contain text blocks, and equal `reading_order` values are allowed (`models.py:187-250`) without a defined tie rule.

Required correction: define an explicit exportable chapter invariant. Recommended minimum: a chapter has a resolved inclusive end, indexes are within `[0, page_count - 1]`, ordering/overlap/gap rules are explicit, nesting levels and IDs are validated, and the no-chapter fallback is specified. Define exactly how effective `TEXT`, `IMAGE`, and `MIXED` classifications select or retain blocks, require deterministic reading-order tie behavior, and require the no-text fallback to contain a full-page image asset.

### P0 — Autosave safety is stated but not representable

The architecture says cancellation or partial analysis must not overwrite the last completed project (`docs/architecture.md:92-95`, `:134-139`). `AnalysisResult` allows a partial project on cancellation, but its constructor (`models.py:499-532`) does not enforce `CANCELLED => project is incomplete`; `ProjectRepository.save` (`contracts.py:78-82`) accepts any `ConversionProject` and has no revision, snapshot, or compare-and-swap token. `ConversionProject.analysis_complete` is just a mutable boolean (`models.py:350-387`).

An implementation can accidentally autosave a cancelled partial result over a completed project and still satisfy the current protocol types.

Required correction: make the last-good-state rule an explicit orchestration/repository contract. Define whether incomplete analysis may ever be saved, add a revision/snapshot guard or a separate draft/commit operation, and specify the atomic sequence for autosave, cancellation, and relink. Add a test that cancels after at least one page and proves the prior completed JSON remains intact.

### P1 — Result, cancellation, and exception semantics are inconsistent

`CancellationRequested` and `CancellationToken` (`contracts.py:23-36`) define a possible exception, while `ProjectAnalyzer.analyze` and `EpubExporter.export` promise `AnalysisResult`/`ExportResult` (`contracts.py:48-74`) without saying whether adapters catch cancellation or propagate it. The analyzer docstring says “without blocking the UI thread's caller” (`contracts.py:51-59`), which conflicts with the stated synchronous operation model (`docs/architecture.md:39-41`): the caller must run it in a worker.

The result constructors do not encode the architecture’s state matrix. `AnalysisResult` permits a completed project with an error message and a cancelled result with `analysis_complete=True`; `ExportResult` permits successful output with validation errors, cancelled output paths, and failed validation with an empty `validation_errors` list (`models.py:499-569`). There is also no typed contract for missing source, missing asset, invalid metadata, output replacement failure, or validator failure.

Required correction: document and enforce a state matrix. At minimum, adapters should convert cooperative cancellation to `CANCELLED`, return a partial-but-incomplete analysis only when defined, never report a cancelled/failed output as committed, and provide actionable typed or stable-coded errors. Make validation failure distinguishable from I/O failure.

### P1 — Schema validation and migration behavior do not match the architecture

The architecture promises rejection of malformed data and a migration step before constructing current models (`docs/architecture.md:97-117`). Current code has several gaps:

- `project_from_dict` accepts only exactly `CURRENT_PROJECT_SCHEMA_VERSION` (`serialization.py:30`, `:405-415`); there is no migration registry, old-version fixture, or defined migration policy.
- Required v1 fields are silently defaulted in `_project_from_dict` (`serialization.py:364-390`), `_page_from_dict` (`:313-348`), `_warning_from_dict` (`:152-162`), `_chapter_from_dict` (`:234-247`), and `_block_from_dict` (`:272-295`). A truncated or misspelled v1 document can become a different valid project.
- Unknown object keys are ignored throughout `_mapping`-based parsing. The contract does not say whether that is intentional forward compatibility or an error.
- Model constructor errors can escape as plain `ValueError` from `_box_from_dict` and the other `*_from_dict` helpers, although `ProjectSerializationError` is documented as the malformed-payload error (`serialization.py:33-38`, `:424-433`).
- `_number` (`serialization.py:79-89`) does not itself reject non-finite values, and `json.loads` is not configured to reject non-standard `NaN`/`Infinity` constants.

Required correction: specify the v1 required/optional field set and unknown-key policy; reject non-finite/non-standard JSON; wrap all model validation failures with a path-bearing `ProjectSerializationError`; add a version migration registry with idempotent migrations, unsupported-old and unsupported-future behavior, and canonical reserialization tests.

### P1 — EPUB 3 and validation are under-constrained

`ExportOptions.epub_version` accepts any non-empty string (`models.py:478-492`), including an EPUB 2 value, although the architecture requires EPUB 3 (`docs/architecture.md:141-160`). The exporter contract does not expose the asset store, validation operation, validator result, temporary output, or replacement guarantee. `ExportResult.validation_errors` is only a free-form list (`models.py:534-569`), with no invariant tying it to `FAILED`.

Required correction: constrain the supported EPUB version(s), define the structural validator interface and error codes, require validation before success, and require generation into a temporary archive followed by cancellation-safe replacement. Acceptance must prove that a validation failure does not replace an existing destination.

### P1 — Source relinking/staleness has no domain state or service contract

`SourceFingerprint.has_same_content_as` is a useful primitive (`models.py:296-326`), but `ConversionProject` independently allows `source_path=None` and a fingerprint, or a path that disagrees with `source_fingerprint.source_path` (`models.py:350-387`). There is no stale/relinked state or operation contract even though the UI is required to block reuse after a content mismatch (`docs/architecture.md:119-122`).

Required correction: define whether relink status is domain state or UI/application state, expose a comparison/relink result with stable outcomes, and ensure changed content cannot be exported or reused without reanalysis. Test same digest at a new path, changed digest with same path, and missing path.

### P1 — Analysis options conflict with the no-text fallback and resource limits

`AnalysisOptions.include_images=False` (`models.py:452-475`) conflicts with the mandatory scanned-page behavior (`docs/architecture.md:126-132`) unless the option is explicitly ignored for fallback pages. `render_dpi` has no upper bound, which conflicts with the requirement to avoid unbounded image rendering (`docs/architecture.md:162-166`). The meaning of `minimum_image_area_ratio=0` and whether it applies to full-page renders is also unspecified.

Required correction: resolve the `include_images` precedence, bound or centrally clamp rendering settings, and document the image-detection policy in the contract.

## Missing tests and acceptance cases

There are no domain tests despite the architecture explicitly promising them (`docs/architecture.md:169-172`). The following cases are required before implementation can be considered contract-safe:

- Model invariants: non-finite/negative boxes, zero-sized boxes, blank identifiers, invalid metadata, page index uniqueness/order, block IDs and reading-order determinism, chapter range/order/level rules, and cover references.
- Classification: detector value versus override precedence, reset behavior, text/image/mixed block export semantics, equal reading-order handling, and scanned-page `has_text_layer=False` plus exactly one full-page fallback asset and `no_text_layer` warning.
- Results and progress: every status combination for analysis/export; cancellation after a page and before output replacement; failed validation versus I/O failure; progress totals, stages, current page, monotonicity, and callback failure handling.
- Serialization: complete JSON-safe round trip including metadata, fingerprint, all block kinds, warnings, chapters, cover, and overrides; missing required fields; wrong types; unknown keys; invalid enums; invalid geometry; duplicate indexes; NaN/Infinity; stable path-bearing errors; old-version migration; future-version rejection; and canonical reserialization.
- Persistence/assets: atomic project writes, crash/replace behavior, asset-before-reference ordering, missing/corrupt assets, deletion/garbage collection, autosave debounce, and preservation of the last completed snapshot after cancellation.
- Relinking: missing path, same content at a new path, changed content, and refusal to reuse stale analysis.
- EPUB: text reflow, image and cropped-image placement, mixed reading order, full-page fallback, cover, metadata rejection, chapter/TOC nesting and inclusive ranges, default all-page document, missing asset, validation failure, cancellation, progress, and preservation of an existing destination.
- Packaging/UI: importable `app:main`, PyInstaller smoke package, one-PDF-at-a-time orchestration, and proof that PDF/EPUB work does not run on the GUI thread.

## Required corrections, ordered by severity

1. Add the missing composition root/entry point and PyInstaller configuration.
2. Decide and document the asset/repository transaction and dependency-injection boundary, including MIME, ownership, cleanup, and missing-asset errors.
3. Make page, block, chapter, cover, and source-link invariants explicit and enforce them before export/persistence; resolve classification and chapter `None` semantics.
4. Define the autosave last-good-state protocol and the cancellation/result state matrix, then enforce it in the models or orchestration boundary.
5. Replace the current implicit schema behavior with explicit v1 validation and a migration registry; normalize all malformed-input failures to the documented serialization error type.
6. Define a real EPUB 3 validator/export transaction contract, constrain `ExportOptions`, and add validation/cancellation/output-preservation tests.
7. Resolve analysis option bounds and relink/stale-state ownership; remove silent collection coercions or document them as intentional API behavior.
8. Add the domain, adapter, persistence, EPUB, worker, and packaging acceptance coverage listed above before allowing parallel implementation.

## Can later agents safely implement against these contracts?

**No.** Later agents can reuse the current names and basic value objects as provisional vocabulary, but implementing adapters or UI against them now would require guessing at chapter boundaries, classification semantics, asset lifetime, cancellation behavior, stale-source handling, and schema evolution. After corrections 1–6 are agreed and the corresponding domain/contract tests pass, later agents can safely implement the analysis, persistence, EPUB, infrastructure, and UI layers independently.

