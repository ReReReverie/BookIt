"""Stateful workflow boundary between the desktop widgets and the facade.

``MainWindowController`` is deliberately free of Qt.  It owns one active
project, translates user commands into facade calls, and delegates every
potentially slow call to an injected :class:`OperationScheduler`.  This keeps
the same workflow testable without a display and prevents conversion work
from accidentally running on the GUI thread.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from ..infrastructure.filenames import suggested_epub_filename
from .models import (
    AnalysisOutput,
    AutosaveState,
    CancelRequested,
    ChapterAddRequested,
    ChapterRemoveRequested,
    ChapterRenameRequested,
    ChapterReorderRequested,
    ChapterStartRequested,
    ChapterUpdateRequested,
    Classification,
    ClassificationEdited,
    CloseRequested,
    CloseResult,
    ConversionFacade,
    DropValidation,
    ErrorAction,
    ErrorView,
    ExportOutput,
    ExportRequested,
    ExternalOpener,
    ImportRequested,
    MetadataEdited,
    MetadataForm,
    OpenCompletedFileRequested,
    OpenCompletedFolderRequested,
    OperationHandle,
    OperationKind,
    OperationScheduler,
    OperationStatus,
    OutputPathEdited,
    ProgressEvent,
    ProgressView,
    ProjectView,
    ReanalyzeRequested,
    RelinkRequested,
    RetryRequested,
    StructureItem,
    TaskFailure,
    UiEvent,
    UiScreen,
    UiState,
)


class MainWindowController:
    """Coordinate the single-project desktop workflow.

    The controller never constructs a domain project.  Every edit is routed
    through ``ConversionFacade`` and the returned immutable ``ProjectView`` is
    the only project state retained by the UI.
    """

    def __init__(
        self,
        facade: ConversionFacade,
        scheduler: OperationScheduler,
        *,
        opener: ExternalOpener | None = None,
    ) -> None:
        self._facade = facade
        self._scheduler = scheduler
        self._opener = opener
        self._state = UiState()
        self._listeners: list[Callable[[UiState], None]] = []
        self._project: ProjectView | None = None
        self._preview_structure_project: ProjectView | None = None
        self._preview_structure_cache: tuple[StructureItem, ...] = ()
        self._active_handle: OperationHandle | None = None
        self._active_operation_id: int | None = None
        self._next_operation_id = 0
        self._active_kind: OperationKind | None = None
        self._autosave_handle: OperationHandle | None = None
        self._autosave_operation_id: int | None = None
        self._next_autosave_id = 0
        self._autosave_pending = False
        self._edit_generation = 0
        self._saved_generation = 0
        self._autosave_generation: int | None = None
        self._close_waiting = False
        self._last_retry: Callable[[], object] | None = None
        self._pending_relink_path: str | None = None
        self._pending_import_path: str | None = None

    @property
    def state(self) -> UiState:
        """Return the latest immutable state rendered by the window."""

        return self._state

    @property
    def active_operation(self) -> OperationKind | None:
        """Return the active operation kind, if any."""

        return self._active_kind

    @property
    def has_active_operation(self) -> bool:
        """Return whether analysis, export, or relink work is running."""

        return self._active_operation_id is not None

    def restore_project(self, project: ProjectView) -> None:
        """Install a project recovered by the application composition root."""

        if not isinstance(project, ProjectView):
            raise TypeError("project must be a ProjectView")
        self._project = project
        self._preview_structure_project = None
        self._preview_structure_cache = ()
        self._pending_relink_path = None
        self._pending_import_path = None
        self._autosave_pending = False
        self._edit_generation = 0
        self._saved_generation = 0
        self._autosave_generation = None
        self._replace_state(
            screen=UiScreen.REVIEW,
            project=project,
            metadata=project.metadata,
            pages=project.pages,
            chapters=project.chapters,
            warnings=project.warnings,
            structure=(),
            validation_issues=(),
            error=None,
            autosave=AutosaveState.CLEAN,
            busy=False,
            close_ready=False,
            output_path=self._suggested_output_path(project.source_path),
            completed_output_path=None,
            replace_required_path=None,
            operation=None,
        )

    def subscribe(self, listener: Callable[[UiState], None]) -> Callable[[], None]:
        """Subscribe to state changes and return an unsubscribe callback."""

        if not callable(listener):
            raise TypeError("listener must be callable")
        self._listeners.append(listener)

        def unsubscribe() -> None:
            try:
                self._listeners.remove(listener)
            except ValueError:
                return

        return unsubscribe

    # ------------------------------------------------------------------
    # Import and source handling

    @staticmethod
    def validate_pdf_path(source_path: str) -> DropValidation:
        """Validate one selected or dropped PDF without touching adapters."""

        if not isinstance(source_path, str) or not source_path.strip():
            return DropValidation(False, "Choose a PDF file to begin.")

        normalized_path = source_path.strip()
        if Path(normalized_path).suffix.casefold() != ".pdf":
            return DropValidation(False, "Only PDF files can be imported.")
        if not Path(normalized_path).is_file():
            return DropValidation(False, "The selected PDF could not be found.")
        return DropValidation(True, "PDF ready for analysis.", normalized_path)

    @classmethod
    def validate_drop(cls, paths: Sequence[str]) -> DropValidation:
        """Validate a drop and reject directories or multi-file selections."""

        candidates = tuple(path for path in paths if isinstance(path, str) and path.strip())
        if len(candidates) != 1:
            return DropValidation(False, "Drop exactly one PDF file at a time.")
        return cls.validate_pdf_path(candidates[0])

    def import_pdf(self, source_path: str) -> bool:
        """Start background analysis for one PDF after validating the path."""

        validation = self.validate_pdf_path(source_path)
        if not validation.accepted or validation.source_path is None:
            self._show_error(
                ErrorView(
                    code="invalid_source",
                    message=validation.message,
                    actions=(),
                ),
                preserve_operation=self.has_active_operation,
            )
            return False
        if self.has_active_operation:
            self._show_error(
                ErrorView(
                    code="operation_in_progress",
                    message="Wait for the current operation to finish before importing another PDF.",
                    actions=(),
                ),
                preserve_operation=True,
            )
            return False

        normalized_path = validation.source_path
        if self._project is not None and (
            self._autosave_pending or self._autosave_operation_id is not None
        ):
            self._pending_import_path = normalized_path
            self._last_retry = self.flush_autosave
            if self._autosave_operation_id is None:
                self.flush_autosave()
            return False

        return self._start_analysis(normalized_path)

    def _start_analysis(self, normalized_path: str) -> bool:
        """Submit validated analysis after any replacement save boundary."""

        self._pending_import_path = None
        self._last_retry = lambda: self.import_pdf(normalized_path)
        self._pending_relink_path = None
        self._submit_operation(
            OperationKind.ANALYSIS,
            lambda cancellation, progress: self._facade.analyze(
                normalized_path,
                progress=progress,
                cancellation=cancellation,
            ),
            self._handle_analysis_output,
            initial_message="Preparing PDF analysis…",
        )
        return True

    def handle_drop(self, paths: Sequence[str]) -> bool:
        """Validate a drop and import it when exactly one PDF was provided."""

        validation = self.validate_drop(paths)
        if not validation.accepted or validation.source_path is None:
            self._show_error(
                ErrorView("invalid_drop", validation.message),
                preserve_operation=self.has_active_operation,
            )
            return False
        return self.import_pdf(validation.source_path)

    # ------------------------------------------------------------------
    # Immutable project edits

    def edit_metadata(self, metadata: MetadataForm) -> bool:
        """Apply metadata through the facade and schedule a draft save."""

        if not isinstance(metadata, MetadataForm):
            raise TypeError("metadata must be a MetadataForm")
        project = self._require_project("Import and analyze a PDF before editing metadata.")
        if project is None:
            return False
        try:
            updated = self._facade.update_metadata(project.project_token, metadata)
            self._install_project(updated)
        except Exception as error:  # noqa: BLE001 - facade boundary becomes UI state
            self._show_exception(error, code="metadata_edit_failed")
            return False
        self._mark_autosave_pending()
        return True

    def update_metadata(
        self,
        metadata: MetadataForm | None = None,
        **changes: object,
    ) -> bool:
        """Convenience method for form tests and non-Qt composition code."""

        if metadata is None:
            current = self._state.metadata
            allowed = {"title", "author", "language", "cover_page_index"}
            unexpected = set(changes) - allowed
            if unexpected:
                names = ", ".join(sorted(unexpected))
                raise TypeError(f"unexpected metadata fields: {names}")
            values: dict[str, Any] = {
                "title": current.title,
                "author": current.author,
                "language": current.language,
                "cover_page_index": current.cover_page_index,
            }
            values.update(changes)
            metadata = MetadataForm(**values)
        elif changes:
            raise TypeError("changes cannot be combined with a MetadataForm")
        return self.edit_metadata(metadata)

    def edit_classification(self, page_index: int, classification: Classification | str) -> bool:
        """Apply a page classification override through the facade."""

        project = self._require_project("Import and analyze a PDF before reviewing pages.")
        if project is None:
            return False
        try:
            normalized = self._normalize_classification(classification)
            updated = self._facade.update_page_classification(
                project.project_token,
                page_index,
                normalized,
            )
            self._install_project(updated)
        except Exception as error:  # noqa: BLE001 - facade boundary becomes UI state
            self._show_exception(error, code="classification_edit_failed")
            return False
        self._mark_autosave_pending()
        return True

    def set_page_classification(
        self, page_index: int, classification: Classification | str
    ) -> bool:
        """Alias used by the review widget."""

        return self.edit_classification(page_index, classification)

    def add_chapter(
        self,
        title: str,
        start_page_index: int,
        end_page_index: int,
        level: int = 1,
    ) -> bool:
        """Add a chapter through the facade."""

        project = self._require_project("Import and analyze a PDF before editing chapters.")
        if project is None:
            return False
        try:
            updated = self._facade.add_chapter(
                project.project_token,
                title,
                start_page_index,
                end_page_index,
                level,
            )
            self._install_project(updated)
        except Exception as error:  # noqa: BLE001 - facade boundary becomes UI state
            self._show_exception(error, code="chapter_add_failed")
            return False
        self._mark_autosave_pending()
        return True

    def remove_chapter(self, chapter_id: str) -> bool:
        """Remove one chapter through the facade."""

        project = self._require_project("Import and analyze a PDF before editing chapters.")
        if project is None:
            return False
        try:
            updated = self._facade.remove_chapter(project.project_token, chapter_id)
            self._install_project(updated)
        except Exception as error:  # noqa: BLE001 - facade boundary becomes UI state
            self._show_exception(error, code="chapter_remove_failed")
            return False
        self._mark_autosave_pending()
        return True

    def rename_chapter(self, chapter_id: str, title: str) -> bool:
        """Rename one chapter through the facade."""

        project = self._require_project("Import and analyze a PDF before editing chapters.")
        if project is None:
            return False
        try:
            updated = self._facade.rename_chapter(project.project_token, chapter_id, title)
            self._install_project(updated)
        except Exception as error:  # noqa: BLE001 - facade boundary becomes UI state
            self._show_exception(error, code="chapter_rename_failed")
            return False
        self._mark_autosave_pending()
        return True

    def reorder_chapter(self, chapter_id: str, new_index: int) -> bool:
        """Move one chapter to a new ordered position through the facade."""

        project = self._require_project("Import and analyze a PDF before editing chapters.")
        if project is None:
            return False
        try:
            updated = self._facade.reorder_chapter(project.project_token, chapter_id, new_index)
            self._install_project(updated)
        except Exception as error:  # noqa: BLE001 - facade boundary becomes UI state
            self._show_exception(error, code="chapter_reorder_failed")
            return False
        self._mark_autosave_pending()
        return True

    def assign_chapter_start(self, chapter_id: str, start_page_index: int) -> bool:
        """Assign one chapter's starting page through the facade."""

        project = self._require_project("Import and analyze a PDF before editing chapters.")
        if project is None:
            return False
        try:
            updated = self._facade.assign_chapter_start(
                project.project_token,
                chapter_id,
                start_page_index,
            )
            self._install_project(updated)
        except Exception as error:  # noqa: BLE001 - facade boundary becomes UI state
            self._show_exception(error, code="chapter_start_failed")
            return False
        self._mark_autosave_pending()
        return True

    def update_chapter(
        self,
        chapter_id: str,
        *,
        title: str,
        start_page_index: int,
        end_page_index: int,
        level: int,
    ) -> bool:
        """Apply one complete chapter row through the facade atomically."""

        project = self._require_project("Import and analyze a PDF before editing chapters.")
        if project is None:
            return False
        try:
            updated = self._facade.update_chapter(
                project.project_token,
                chapter_id,
                title=title,
                start_page_index=start_page_index,
                end_page_index=end_page_index,
                level=level,
            )
            self._install_project(updated)
        except Exception as error:  # noqa: BLE001 - facade boundary becomes UI state
            self._show_exception(error, code="chapter_update_failed")
            return False
        self._mark_autosave_pending()
        return True

    # ------------------------------------------------------------------
    # Preview and export

    def show_preview(self) -> bool:
        """Load the facade's EPUB structure and show the preview screen."""

        project = self._require_project("Import and analyze a PDF before previewing export.")
        if project is None:
            return False
        if self._preview_structure_project is project:
            structure = self._preview_structure_cache
        else:
            try:
                structure = tuple(self._facade.preview_structure(project.project_token))
                if not all(isinstance(item, StructureItem) for item in structure):
                    raise TypeError("preview_structure must return StructureItem values")
            except Exception as error:  # noqa: BLE001 - facade boundary becomes UI state
                self._show_exception(error, code="preview_failed")
                return False
            self._preview_structure_project = project
            self._preview_structure_cache = structure
        self._replace_state(
            screen=UiScreen.PREVIEW,
            structure=structure,
            error=None,
            replace_required_path=None,
        )
        return True

    def show_screen(self, screen: UiScreen) -> bool:
        """Navigate to a workspace screen without exposing state mutation."""

        if not isinstance(screen, UiScreen):
            raise TypeError("screen must be a UiScreen")
        if screen is UiScreen.PREVIEW:
            return self.show_preview()
        if screen is UiScreen.IMPORT:
            self._replace_state(screen=screen, error=None)
            return True
        if self._project is None:
            self._show_error(ErrorView("project_required", "Import and analyze a PDF first."))
            return False
        if screen is UiScreen.PROGRESS and not self.has_active_operation:
            return False
        if screen is UiScreen.COMPLETED and self._state.completed_output_path is None:
            return False
        self._replace_state(screen=screen, error=None)
        return True

    def set_output_path(self, output_path: str) -> bool:
        """Update the destination field without starting export."""

        if not isinstance(output_path, str):
            raise TypeError("output_path must be a string")
        self._replace_state(output_path=output_path.strip(), replace_required_path=None)
        return True

    @staticmethod
    def _suggested_output_path(source_path: str) -> str:
        source = Path(source_path)
        return str(source.with_name(suggested_epub_filename(source.name)))

    def export(self, output_path: str | None = None, *, replace_existing: bool = False) -> bool:
        """Validate the destination and submit a non-blocking export."""

        project = self._require_project("Import and analyze a PDF before exporting.")
        if project is None:
            return False
        destination = (output_path if output_path is not None else self._state.output_path).strip()
        if not destination:
            self._show_error(
                ErrorView(
                    code="output_required",
                    message="Choose where the EPUB should be saved.",
                    actions=(),
                )
            )
            return False
        if Path(destination).suffix.casefold() != ".epub":
            self._show_error(
                ErrorView(
                    code="invalid_output",
                    message="The output filename must use the .epub extension.",
                    actions=(),
                )
            )
            return False
        if not project.can_export:
            self._show_error(
                ErrorView(
                    code="not_exportable",
                    message="Complete analysis and resolve the PDF source before exporting.",
                    actions=(ErrorAction.REANALYZE, ErrorAction.RELINK),
                )
            )
            return False
        if self.has_active_operation:
            self._show_error(
                ErrorView(
                    code="operation_in_progress",
                    message="Wait for the current operation to finish before exporting.",
                    actions=(),
                ),
                preserve_operation=True,
            )
            return False
        try:
            if not replace_existing and self._facade.output_exists(destination):
                self._last_retry = lambda: self.export(destination, replace_existing=True)
                self._replace_state(
                    screen=UiScreen.PREVIEW,
                    error=ErrorView(
                        code="output_exists",
                        message="An EPUB already exists at that location.",
                        actions=(ErrorAction.CONFIRM_REPLACE,),
                    ),
                    replace_required_path=destination,
                    output_path=destination,
                )
                return False
        except Exception as error:  # noqa: BLE001 - facade boundary becomes UI state
            self._show_exception(error, code="output_check_failed")
            return False

        self._last_retry = lambda: self.export(destination, replace_existing=replace_existing)
        self._replace_state(
            output_path=destination,
            error=None,
            replace_required_path=None,
            validation_issues=(),
        )
        project_token = project.project_token
        self._submit_operation(
            OperationKind.EXPORT,
            lambda cancellation, progress: self._facade.export(
                project_token,
                destination,
                replace_existing=replace_existing,
                progress=progress,
                cancellation=cancellation,
            ),
            self._handle_export_output,
            initial_message="Preparing EPUB export…",
        )
        return True

    def confirm_replace(self) -> bool:
        """Continue a previously paused export after user confirmation."""

        destination = self._state.replace_required_path
        if destination is None:
            return False
        return self.export(destination, replace_existing=True)

    # ------------------------------------------------------------------
    # Relinking, cancellation, retry, and shell actions

    def relink_source(self, source_path: str) -> bool:
        """Relink the active project in a worker and surface changed-source state."""

        validation = self.validate_pdf_path(source_path)
        if not validation.accepted or validation.source_path is None:
            self._show_error(ErrorView("invalid_relink_source", validation.message))
            return False
        project = self._require_project("Import and analyze a PDF before relinking its source.")
        if project is None:
            return False
        if self.has_active_operation:
            self._show_error(
                ErrorView(
                    "operation_in_progress",
                    "Wait for the current operation to finish before relinking the source.",
                    (),
                ),
                preserve_operation=True,
            )
            return False

        normalized_path = validation.source_path
        self._pending_relink_path = normalized_path
        self._last_retry = lambda: self.relink_source(normalized_path)
        project_token = project.project_token
        self._submit_operation(
            OperationKind.RELINK,
            lambda cancellation, progress: self._facade.relink_source(
                project_token,
                normalized_path,
                progress=progress,
                cancellation=cancellation,
            ),
            self._handle_relink_output,
            initial_message="Checking the replacement PDF…",
        )
        return True

    def reanalyze(self) -> bool:
        """Re-run analysis for the active source after a source-change warning."""

        if self._pending_relink_path is not None:
            source_path = self._pending_relink_path
        elif self._project is not None:
            source_path = self._project.source_path
        else:
            source_path = None
        if source_path is None:
            self._show_error(ErrorView("source_required", "Choose a PDF to analyze again."))
            return False
        return self.import_pdf(source_path)

    def cancel_operation(self) -> bool:
        """Request cooperative cancellation without blocking the GUI thread."""

        handle = self._active_handle
        if handle is None:
            return False
        cancelled = handle.cancel()
        if cancelled:
            progress = self._state.progress
            if progress is not None:
                self._replace_state(
                    progress=replace(progress, message="Cancellation requested…"),
                )
        return cancelled

    def retry_last_operation(self) -> bool:
        """Retry the last failed or cancelled operation, if one is available."""

        if self._autosave_pending and self._state.autosave is AutosaveState.FAILED:
            return self.flush_autosave()
        retry = self._last_retry
        if retry is None:
            return False
        retry()
        return True

    def open_completed_file(self) -> bool:
        """Open the completed EPUB through the injected shell boundary."""

        output_path = self._state.completed_output_path
        if output_path is None:
            self._show_error(ErrorView("output_unavailable", "No completed EPUB is available yet."))
            return False
        if self._opener is None:
            self._show_error(ErrorView("open_unavailable", "Opening files is not configured."))
            return False
        try:
            self._opener.open_file(output_path)
        except Exception as error:  # noqa: BLE001 - shell boundary becomes UI state
            self._show_exception(error, code="open_file_failed")
            return False
        return True

    def open_completed_folder(self) -> bool:
        """Open the folder containing the completed EPUB."""

        output_path = self._state.completed_output_path
        if output_path is None:
            self._show_error(ErrorView("output_unavailable", "No completed EPUB is available yet."))
            return False
        if self._opener is None:
            self._show_error(ErrorView("open_unavailable", "Opening folders is not configured."))
            return False
        try:
            self._opener.open_folder(str(Path(output_path).parent))
        except Exception as error:  # noqa: BLE001 - shell boundary becomes UI state
            self._show_exception(error, code="open_folder_failed")
            return False
        return True

    # ------------------------------------------------------------------
    # Draft persistence and close boundary

    def flush_autosave(self) -> bool:
        """Submit pending draft persistence without waiting for its result."""

        project = self._project
        if project is None or not self._autosave_pending:
            return False
        if self._autosave_handle is not None or self.has_active_operation:
            return False

        self._replace_state(autosave=AutosaveState.SAVING)
        project_token = project.project_token
        self._next_autosave_id += 1
        autosave_id = self._next_autosave_id
        self._autosave_operation_id = autosave_id
        save_generation = self._edit_generation
        self._autosave_generation = save_generation

        def on_result(_result: object) -> None:
            if self._autosave_operation_id != autosave_id:
                return
            self._autosave_operation_id = None
            self._autosave_handle = None
            self._autosave_generation = None
            self._saved_generation = max(self._saved_generation, save_generation)
            self._autosave_pending = self._saved_generation < self._edit_generation
            if self._autosave_pending:
                self._replace_state(autosave=AutosaveState.SCHEDULED, error=None)
                self.flush_autosave()
                return
            self._replace_state(autosave=AutosaveState.SAVED, error=None)
            self._continue_after_autosave()

        def on_error(failure: TaskFailure) -> None:
            if self._autosave_operation_id != autosave_id:
                return
            self._autosave_operation_id = None
            self._autosave_handle = None
            self._autosave_generation = None
            self._last_retry = self.flush_autosave
            self._replace_state(
                autosave=AutosaveState.FAILED,
                error=ErrorView(
                    code=failure.code,
                    message=f"Draft autosave failed: {failure.message}",
                    actions=(ErrorAction.RETRY,),
                    detail=failure.detail,
                ),
            )

        def on_cancelled() -> None:
            if self._autosave_operation_id != autosave_id:
                return
            self._autosave_operation_id = None
            self._autosave_handle = None
            self._autosave_generation = None
            self._replace_state(autosave=AutosaveState.SCHEDULED)
            self._finish_close_if_waiting()

        try:
            handle = self._scheduler.submit(
                lambda _cancellation, _progress: self._facade.save_draft(project_token),
                on_progress=lambda _progress: None,
                on_result=on_result,
                on_error=on_error,
                on_cancelled=on_cancelled,
            )
            if self._autosave_operation_id == autosave_id:
                self._autosave_handle = handle
        except Exception as error:  # noqa: BLE001 - scheduler boundary becomes UI state
            self._autosave_operation_id = None
            self._autosave_handle = None
            self._autosave_generation = None
            self._last_retry = self.flush_autosave
            self._replace_state(
                autosave=AutosaveState.FAILED,
                error=ErrorView(
                    code="autosave_submit_failed",
                    message=f"Draft autosave could not start: {self._exception_message(error)}",
                    actions=(ErrorAction.RETRY,),
                ),
            )
            return False
        return True

    def request_close(self) -> CloseResult:
        """Request close, waiting for cancellation and draft autosave if needed."""

        self._replace_state(close_ready=False)
        self._close_waiting = True
        self._pending_import_path = None
        if self.has_active_operation:
            self.cancel_operation()
            return CloseResult.WAITING
        self._finish_close_if_waiting()
        if self._state.close_ready:
            return CloseResult.READY
        if (
            self._autosave_pending
            and self._state.autosave is AutosaveState.FAILED
            and self._autosave_operation_id is None
        ):
            return CloseResult.BLOCKED
        return CloseResult.WAITING

    def dispatch(self, event: UiEvent) -> object:
        """Dispatch one immutable UI event at the controller boundary."""

        if isinstance(event, ImportRequested):
            return self.import_pdf(event.source_path)
        if isinstance(event, MetadataEdited):
            return self.edit_metadata(event.metadata)
        if isinstance(event, ClassificationEdited):
            return self.edit_classification(event.page_index, event.classification)
        if isinstance(event, ChapterAddRequested):
            return self.add_chapter(
                event.title,
                event.start_page_index,
                event.end_page_index,
                event.level,
            )
        if isinstance(event, ChapterRemoveRequested):
            return self.remove_chapter(event.chapter_id)
        if isinstance(event, ChapterRenameRequested):
            return self.rename_chapter(event.chapter_id, event.title)
        if isinstance(event, ChapterReorderRequested):
            return self.reorder_chapter(event.chapter_id, event.new_index)
        if isinstance(event, ChapterStartRequested):
            return self.assign_chapter_start(event.chapter_id, event.start_page_index)
        if isinstance(event, ChapterUpdateRequested):
            return self.update_chapter(
                event.chapter_id,
                title=event.title,
                start_page_index=event.start_page_index,
                end_page_index=event.end_page_index,
                level=event.level,
            )
        if isinstance(event, OutputPathEdited):
            return self.set_output_path(event.output_path)
        if isinstance(event, ExportRequested):
            return self.export(event.output_path, replace_existing=event.replace_existing)
        if isinstance(event, CancelRequested):
            return self.cancel_operation()
        if isinstance(event, RetryRequested):
            return self.retry_last_operation()
        if isinstance(event, RelinkRequested):
            return self.relink_source(event.source_path)
        if isinstance(event, ReanalyzeRequested):
            return self.reanalyze()
        if isinstance(event, OpenCompletedFileRequested):
            return self.open_completed_file()
        if isinstance(event, OpenCompletedFolderRequested):
            return self.open_completed_folder()
        if isinstance(event, CloseRequested):
            return self.request_close()
        raise TypeError(f"unsupported UI event: {type(event).__name__}")

    # ------------------------------------------------------------------
    # Scheduler callbacks and state helpers

    def _submit_operation(
        self,
        kind: OperationKind,
        operation: Callable[[Any, Any], object],
        result_handler: Callable[[object], None],
        *,
        initial_message: str,
    ) -> None:
        self._next_operation_id += 1
        operation_id = self._next_operation_id
        self._active_operation_id = operation_id
        self._active_kind = kind
        self._active_handle = None
        self._replace_state(
            screen=UiScreen.PROGRESS,
            busy=True,
            operation=kind,
            progress=ProgressView(kind, kind.value, message=initial_message),
            error=None,
            close_ready=False,
        )

        def on_progress(progress: ProgressEvent) -> None:
            if self._active_operation_id != operation_id:
                return
            current = self._state.progress
            if current is not None:
                if progress.stage == current.stage:
                    completed = max(current.completed, progress.completed)
                    total = max(current.total, progress.total)
                else:
                    completed = progress.completed
                    total = progress.total
                if total and completed > total:
                    completed = total
                self._replace_state(
                    progress=ProgressView(
                        kind=kind,
                        stage=progress.stage,
                        completed=completed,
                        total=total,
                        message=progress.message,
                        current_page_index=progress.current_page_index,
                    )
                )

        def on_result(result: object) -> None:
            if self._active_operation_id != operation_id:
                return
            self._clear_active_operation(operation_id)
            result_handler(result)

        def on_error(failure: TaskFailure) -> None:
            if self._active_operation_id != operation_id:
                return
            self._clear_active_operation(operation_id)
            self._handle_task_failure(kind, failure)

        def on_cancelled() -> None:
            if self._active_operation_id != operation_id:
                return
            self._clear_active_operation(operation_id)
            self._handle_cancelled(kind)

        try:
            handle = self._scheduler.submit(
                cast(Any, operation),
                on_progress=on_progress,
                on_result=on_result,
                on_error=on_error,
                on_cancelled=on_cancelled,
            )
        except Exception as error:  # noqa: BLE001 - scheduler boundary becomes UI state
            if self._active_operation_id == operation_id:
                self._clear_active_operation(operation_id)
                self._handle_task_failure(
                    kind,
                    TaskFailure(
                        message=f"Could not start {kind.value}: {self._exception_message(error)}",
                        code="operation_submit_failed",
                    ),
                )
            return

        if self._active_operation_id == operation_id:
            self._active_handle = handle

    def _clear_active_operation(self, operation_id: int) -> None:
        if self._active_operation_id != operation_id:
            return
        self._active_operation_id = None
        self._active_handle = None
        self._active_kind = None
        self._replace_state(busy=False, operation=None)

    def _handle_analysis_output(self, raw_output: object) -> None:
        if not isinstance(raw_output, AnalysisOutput):
            self._show_error(
                ErrorView(
                    "invalid_analysis_result", "The analysis service returned an invalid result."
                )
            )
            return
        if raw_output.status is OperationStatus.CANCELLED:
            self._handle_cancelled(OperationKind.ANALYSIS)
            return
        if raw_output.status is OperationStatus.FAILED:
            self._show_error(
                self._error_for_operation(
                    OperationKind.ANALYSIS,
                    raw_output.error_code or "analysis_failed",
                    raw_output.error_message or "PDF analysis failed.",
                )
            )
            return
        if raw_output.project is None:
            self._show_error(
                ErrorView(
                    "invalid_analysis_result", "Analysis completed without a project snapshot."
                )
            )
            return

        self._project = raw_output.project
        self._preview_structure_project = None
        self._preview_structure_cache = ()
        warnings = self._merge_warnings(raw_output.project.warnings, raw_output.warnings)
        self._replace_state(
            screen=UiScreen.REVIEW,
            project=raw_output.project,
            metadata=raw_output.project.metadata,
            pages=raw_output.project.pages,
            chapters=raw_output.project.chapters,
            warnings=warnings,
            structure=(),
            validation_issues=(),
            progress=ProgressView(OperationKind.ANALYSIS, "complete", 1, 1, "Analysis complete."),
            error=None,
            autosave=AutosaveState.SCHEDULED,
            output_path=self._suggested_output_path(raw_output.project.source_path),
            completed_output_path=None,
            replace_required_path=None,
        )
        self._mark_autosave_pending()
        self._pending_relink_path = None
        self._finish_close_if_waiting()

    def _handle_export_output(self, raw_output: object) -> None:
        if not isinstance(raw_output, ExportOutput):
            self._show_error(
                ErrorView("invalid_export_result", "The export service returned an invalid result.")
            )
            return
        if raw_output.status is OperationStatus.CANCELLED:
            self._handle_cancelled(OperationKind.EXPORT)
            return
        if raw_output.status is OperationStatus.FAILED:
            self._replace_state(
                screen=UiScreen.PREVIEW,
                validation_issues=raw_output.validation_issues,
                warnings=self._merge_warnings(self._state.warnings, raw_output.warnings),
                error=self._error_for_operation(
                    OperationKind.EXPORT,
                    raw_output.error_code or "export_failed",
                    raw_output.error_message or "EPUB export failed.",
                ),
            )
            return
        if not raw_output.output_path or not raw_output.output_committed:
            self._show_error(
                ErrorView(
                    "invalid_export_result", "Export completed without a committed output file."
                )
            )
            return
        self._replace_state(
            screen=UiScreen.COMPLETED,
            output_path=raw_output.output_path,
            completed_output_path=raw_output.output_path,
            validation_issues=raw_output.validation_issues,
            warnings=self._merge_warnings(self._state.warnings, raw_output.warnings),
            progress=ProgressView(OperationKind.EXPORT, "complete", 1, 1, "EPUB export complete."),
            error=None,
            replace_required_path=None,
        )

    def _handle_relink_output(self, raw_output: object) -> None:
        if not isinstance(raw_output, ProjectView):
            self._show_error(
                ErrorView("invalid_relink_result", "The relink service returned an invalid result.")
            )
            return
        self._project = raw_output
        self._preview_structure_project = None
        self._preview_structure_cache = ()
        warnings = raw_output.warnings
        source_status = raw_output.source_status.casefold()
        if "changed" in source_status or not raw_output.can_export:
            error = ErrorView(
                code="source_changed",
                message="The selected PDF is different from the analyzed source. Re-analysis is required.",
                actions=(ErrorAction.REANALYZE, ErrorAction.RELINK),
            )
            screen = UiScreen.REVIEW
        else:
            error = None
            screen = UiScreen.REVIEW
        self._replace_state(
            screen=screen,
            project=raw_output,
            metadata=raw_output.metadata,
            pages=raw_output.pages,
            chapters=raw_output.chapters,
            warnings=warnings,
            error=error,
            autosave=AutosaveState.SCHEDULED,
        )
        self._mark_autosave_pending()

    def _handle_task_failure(self, kind: OperationKind, failure: TaskFailure) -> None:
        self._show_error(
            self._error_for_operation(kind, failure.code, failure.message, failure.detail)
        )

    def _handle_cancelled(self, kind: OperationKind) -> None:
        self._show_error(
            ErrorView(
                code="cancelled",
                message=f"{kind.value.title()} was cancelled.",
                actions=(ErrorAction.RETRY,),
            )
        )
        if self._close_waiting:
            self._finish_close_if_waiting()

    def _error_for_operation(
        self,
        kind: OperationKind,
        code: str,
        message: str,
        detail: str | None = None,
    ) -> ErrorView:
        normalized_code = code.casefold()
        actions: list[ErrorAction] = [ErrorAction.RETRY]
        if self._project is not None and (
            kind is OperationKind.ANALYSIS or kind is OperationKind.RELINK
        ):
            if "missing" in normalized_code or "source" in normalized_code:
                actions.append(ErrorAction.RELINK)
            if "changed" in normalized_code or kind is OperationKind.ANALYSIS:
                actions.append(ErrorAction.REANALYZE)
        if kind is OperationKind.EXPORT and normalized_code in {
            "output_exists",
            "output_replace_failed",
        }:
            actions.append(ErrorAction.CONFIRM_REPLACE)
        return ErrorView(
            code=code, message=message, actions=tuple(dict.fromkeys(actions)), detail=detail
        )

    def _install_project(self, project: ProjectView) -> None:
        if not isinstance(project, ProjectView):
            raise TypeError("facade edit methods must return ProjectView")
        self._project = project
        self._preview_structure_project = None
        self._preview_structure_cache = ()
        self._replace_state(
            project=project,
            metadata=project.metadata,
            pages=project.pages,
            chapters=project.chapters,
            warnings=project.warnings,
            error=None,
        )

    def _mark_autosave_pending(self) -> None:
        self._edit_generation += 1
        self._autosave_pending = True
        self._replace_state(autosave=AutosaveState.SCHEDULED)

    def _finish_close_if_waiting(self) -> None:
        if not self._close_waiting or self.has_active_operation:
            return
        if self._autosave_operation_id is not None or self._autosave_handle is not None:
            return
        if self._autosave_pending:
            if self._state.autosave is not AutosaveState.FAILED:
                self.flush_autosave()
            return
        self._close_waiting = False
        self._replace_state(close_ready=True)

    def _continue_after_autosave(self) -> None:
        """Resume the close or import command that was waiting for a clean draft."""

        if self._close_waiting:
            self._finish_close_if_waiting()
            return
        pending_import_path = self._pending_import_path
        if pending_import_path is not None:
            self._pending_import_path = None
            self._start_analysis(pending_import_path)

    def _require_project(self, message: str) -> ProjectView | None:
        if self._project is not None:
            return self._project
        self._show_error(ErrorView("project_required", message))
        return None

    def _show_error(self, error: ErrorView, *, preserve_operation: bool = False) -> None:
        if preserve_operation:
            self._replace_state(error=error)
            return
        self._replace_state(error=error, busy=False, operation=None)

    def _show_exception(self, error: Exception, *, code: str) -> None:
        self._show_error(ErrorView(code=code, message=self._exception_message(error)))

    @staticmethod
    def _exception_message(error: Exception) -> str:
        message = str(error).strip()
        return message or error.__class__.__name__

    @staticmethod
    def _normalize_classification(value: Classification | str) -> Classification:
        if isinstance(value, Classification):
            return value
        if isinstance(value, str):
            try:
                return Classification(value.casefold())
            except ValueError as error:
                raise ValueError(f"unknown page classification: {value!r}") from error
        raise TypeError("classification must be a Classification or string")

    @staticmethod
    def _merge_warnings(*groups: Sequence[Any]) -> tuple[Any, ...]:
        merged: list[Any] = []
        seen: set[tuple[str, str, int | None, str, str | None]] = set()
        for group in groups:
            for warning in group:
                key = (
                    warning.code,
                    warning.message,
                    warning.page_index,
                    warning.severity,
                    warning.block_id,
                )
                if key not in seen:
                    seen.add(key)
                    merged.append(warning)
        return tuple(merged)

    def _replace_state(self, **changes: object) -> None:
        typed_changes = cast(dict[str, Any], changes)
        self._state = replace(self._state, **typed_changes)
        for listener in tuple(self._listeners):
            self._notify_listener(listener)

    def _notify_listener(self, listener: Callable[[UiState], None]) -> None:
        """Keep a stale view listener from stranding an operation callback."""

        try:
            listener(self._state)
        except Exception as error:  # noqa: BLE001 - listeners are outside the workflow boundary
            del error


__all__ = ["MainWindowController"]
