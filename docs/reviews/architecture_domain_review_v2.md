# Architecture and domain contract review v2

## Verdict

The previous review's missing-file and basic domain-contract findings are substantially addressed, but the contracts are not yet safe for independent downstream implementation. No prior finding is wholly unfixed; three P0s and all substantive P1s remain partially fixed because enforcement is still incomplete at mutation, transaction, or adapter boundaries.

## Prior finding status

| Prior finding | Status | Evidence and remaining gap |
| --- | --- | --- |
| P0: missing application/package entry point | **Fixed for the documented milestone** | `src/pdf_to_epub_converter/app.py:1-44` is import-safe, human-readable, and exposes the declared `main`; `packaging/pdf_to_epub_converter.spec:13-42` resolves the project-relative entry point; `pyproject.toml:28-29` matches it. The non-runnable placeholder is explicitly the current architecture milestone, not an accidental missing entry point. |
| P0: asset ownership and atomicity | **Partially fixed** | `domain/contracts.py:131-173, 176-192, 241-280` now define project-scoped readers, staged transactions, revisions, commit/abort, and repository ownership. The contract still does not require `commit` to prove that every `ConversionProject.asset_ids` reference is staged/present, require transaction/project IDs to match, or specify metadata/reference closure and cleanup failure behavior. `run_export` also accepts any `AssetReader` without checking `asset_reader.project_id` (`contracts.py:335-358`). |
| P0: chapter semantics and deterministic TOC | **Partially fixed** | `PageAnalysis` now enforces classification shapes and unique block order/IDs (`models.py:335-401`), while `ConversionProject` validates contiguous pages and chapter bounds/order/IDs/levels (`models.py:622-662`) and resolves sections (`models.py:723-748`). Gap sections at lines 735 and 747 omit `automatic=True`, so they do not represent the documented automatic `Untitled` sections. Mutable lists/fields can also be edited after `__post_init__` without revalidation. |
| P0: autosave last-good-state safety | **Partially fixed** | `ProjectRepository.save/save_draft` and CAS-shaped transactions exist (`contracts.py:152-173, 241-262`), and `IncompleteProjectError` plus strict result matrices exist (`contracts.py:94-101`; `models.py:859-965`). The protocol does not require `save`/`commit` to reject incomplete projects, define draft revision/cleanup semantics, or guarantee referenced assets are committed with JSON. `analysis_complete` and contained lists remain mutable after validation. |
| P1: result, cancellation, and exception semantics | **Partially fixed** | `AnalysisResult` and `ExportResult` enforce most required combinations (`models.py:859-965`), and `run_analysis/run_export` normalize cooperative cancellation (`contracts.py:303-369`). `ExportResult.validation_errors` is `list[str]` even though `EpubValidator` returns coded `ValidationIssue` values (`contracts.py:210-221`; `models.py:840-856`), and `_error_code_for` maps every `FileNotFoundError` to `SOURCE_MISSING` (`contracts.py:381-388`), including output/archive failures. Output preservation remains only a protocol promise. |
| P1: schema validation and migrations | **Partially fixed** | Recursive required/unknown-key checks, constructor wrapping, finite-number checks, duplicate-key rejection, v0-to-v1 migration, unsupported-version handling, and canonical serialization are implemented (`serialization.py:60-72, 146-152, 594-765, 794-845`). `next_version > version` is accepted instead of exactly `version + 1` (`serialization.py:756-764`); migration output is not rechecked against the current-version ceiling. Duplicate/non-finite errors lack a root/path prefix, and non-string `project_from_json` input raises `TypeError` before normalization (`serialization.py:828-845`). |
| P1: EPUB 3 and validation boundary | **Partially fixed** | EPUB version is constrained to `3.0` (`models.py:822-837`), and exporter/validator dependencies are explicit (`contracts.py:210-238`). `validate_epub=False` is still exposed although the architecture requires validation; result findings lose `ValidationIssue` code/path detail; and temporary-write, validation, cancellation, and atomic-replace behavior is documented but not enforceable from the protocol. |
| P1: source relinking/stale analysis | **Partially fixed** | `SourceRelinkResult`, content-based comparison, relink state, and export blocking are present (`models.py:515-542, 703-721`; `contracts.py:283-301`). `ConversionProject.__post_init__` permits `analysis_complete=True` with `source_link_status=MATCHED` but no source path/fingerprint, and permits `MOVED_SAME_CONTENT` without a fingerprint (`models.py:603-621`); `can_export` then treats those states as exportable (`models.py:684-690`). |
| P1: analysis options/resource limits | **Partially fixed** | `render_dpi`, ratio, booleans, and positive image limits are validated (`models.py:789-819`). `max_image_width`, `max_image_height`, and `max_image_pixels` have no upper bound, so callers can still configure effectively unbounded allocations. The `include_images=False` mandatory-fallback precedence remains an adapter-only promise (`docs/architecture.md:46-49`). |

## Human-readability gate

**Pass; not a blocker.** The inspected sources and documents are readable when decoded as UTF-8, including `app.py`, the PyInstaller spec, and the domain modules. The apparent mojibake in default PowerShell output is a display/encoding mode artifact, not stored file content. The placeholder application's message is explicit and actionable (`app.py:32-40`).

## Remaining independently editable slices

### A. Domain models and invariants

- Make page/project invariants durable after edits, either with immutable snapshots or validated mutation/replacement APIs; cover classification overrides, block lists, chapters, warnings, and metadata.
- Set `automatic=True` for gap-generated `ExportSection` values (`models.py:735,747`).
- Enforce the source-link state matrix: current/moved states require a path and fingerprint; missing/changed states must not become exportable; a changed source must retain the analyzed fingerprint until reanalysis.
- Define cover/image asset-reference invariants, including MIME consistency and mandatory scanned-page fallback semantics.

### B. Serialization and migrations

- Require each migration to advance exactly one version and reject migration output above the current version (`serialization.py:720-765`).
- Normalize every malformed-input path, including non-string input, duplicate keys, and non-finite constants, to path-bearing `ProjectSerializationError` values (`serialization.py:815-845`).
- Add explicit canonical v0 fixtures and verify idempotent migration plus strict v1 reserialization.

### C. Contracts, transactions, and results

- Require transaction/project identity equality and closure of every `project.asset_ids` reference before commit; specify staged metadata, abort cleanup, durable ordering, and CAS behavior for both complete snapshots and drafts (`contracts.py:152-173, 241-262`).
- Make `save`/`commit` reject incomplete projects and define `save_draft`'s revision and recovery semantics.
- Scope `run_export` to the supplied project's `AssetReader`, preserve coded `ValidationIssue` findings in `ExportResult`, and map source, asset, validation, output, and replacement failures without the context-free `FileNotFoundError` mapping (`contracts.py:335-388`; `models.py:915-965`).
- Resolve whether validation is mandatory; if so, remove or constrain `ExportOptions.validate_epub` (`models.py:822-837`).

### D. Architecture, composition, and packaging

- No milestone blocker remains in the inspected composition root or spec: the placeholder is intentionally import-safe and the paths are project-relative.
- Future work still needs the factory that wires analyzer, repository transaction/source, exporter, validator, workers, and Qt event loop as described by `docs/architecture.md:192-201`; add hidden imports only when those modules exist.

### E. Tests

- Add contract tests for A-C before adapters are implemented: post-construction mutation, fallback/classification, chapters/automatic gaps, source-state matrices, asset-reference closure, CAS/draft preservation, result matrices, error-code mapping, strict JSON, and one-step migrations.
- Add adapter acceptance tests for atomic project/assets, validation-before-replace, cancellation/output preservation, worker threading, and the PyInstaller smoke path required by `docs/architecture.md:203-210`.

## Downstream readiness

**No, not for independent end-to-end implementation yet.** The composition/package milestone and human-readable entry point are ready, and a non-behavioral UI shell may be prepared. Analysis, persistence, EPUB, and UI integration should wait for the A-C contract fixes and their E coverage; otherwise implementers would still have to guess about asset closure, draft safety, source validity, migration guarantees, and validator result propagation.

No tests, builds, or other non-reading tools were run, per instruction.
