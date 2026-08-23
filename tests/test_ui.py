"""Headless workflow tests for the dependency-injected desktop UI."""

from __future__ import annotations

import os
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pdf_to_epub_converter.application.scheduler import _progress_event, _UiProgressReporterAdapter
from pdf_to_epub_converter.domain.models import ProgressStage, ProgressUpdate
from pdf_to_epub_converter.ui import (
    AnalysisOutput,
    AutosaveState,
    ChapterView,
    Classification,
    ErrorAction,
    ExportOutput,
    MetadataForm,
    OperationKind,
    OperationStatus,
    PageReviewItem,
    ProgressEvent,
    ProjectView,
    StructureItem,
    TaskFailure,
    ThumbnailView,
    UiScreen,
    UiState,
    ValidationView,
    WarningView,
)
from pdf_to_epub_converter.ui.controller import MainWindowController
from pdf_to_epub_converter.ui.models import CancellationToken, ProgressReporter
from pdf_to_epub_converter.ui.qt_compat import (
    QT_AVAILABLE,
    QtUnavailableError,
)
from pdf_to_epub_converter.ui.widgets import MainWindow, create_main_window


class FakeToken:
    """Small cancellation token used by the fake scheduler."""

    def __init__(self) -> None:
        self.cancelled = False

    @property
    def is_cancelled(self) -> bool:
        return self.cancelled

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise RuntimeError("cancelled")


class FakeProgressReporter:
    """Capture progress values emitted by a facade operation."""

    def __init__(self) -> None:
        self.events: list[ProgressEvent] = []

    def report(self, update: ProgressEvent) -> None:
        self.events.append(update)


class PendingOperation:
    """Controllable operation returned by :class:`FakeScheduler`."""

    def __init__(
        self,
        operation: Any,
        on_progress: Any,
        on_result: Any,
        on_error: Any,
        on_cancelled: Any,
    ) -> None:
        self.operation = operation
        self.on_progress = on_progress
        self.on_result = on_result
        self.on_error = on_error
        self.on_cancelled = on_cancelled
        self.token = FakeToken()
        self.reporter = FakeProgressReporter()
        self.cancel_calls = 0
        self.done = False

    def cancel(self) -> bool:
        if self.done:
            return False
        self.cancel_calls += 1
        self.token.cancelled = True
        return True

    def emit_progress(self, update: ProgressEvent) -> None:
        self.on_progress(update)

    def complete(self, result: object = None, *, use_operation: bool = False) -> object:
        if use_operation:
            result = self.operation(self.token, self.reporter)
        self.done = True
        self.on_result(result)
        return result

    def fail(self, failure: TaskFailure) -> None:
        self.done = True
        self.on_error(failure)

    def cancel_complete(self) -> None:
        self.done = True
        self.on_cancelled()


class FakeScheduler:
    """Manual scheduler that makes thread-boundary behavior deterministic."""

    def __init__(self) -> None:
        self.pending: list[PendingOperation] = []

    def submit(
        self,
        operation: Any,
        *,
        on_progress: Any,
        on_result: Any,
        on_error: Any,
        on_cancelled: Any,
    ) -> PendingOperation:
        pending = PendingOperation(operation, on_progress, on_result, on_error, on_cancelled)
        self.pending.append(pending)
        return pending

    @property
    def latest(self) -> PendingOperation:
        return self.pending[-1]


class FakeOpener:
    """Capture completed-file actions without invoking a platform shell."""

    def __init__(self) -> None:
        self.files: list[str] = []
        self.folders: list[str] = []

    def open_file(self, path: str) -> None:
        self.files.append(path)

    def open_folder(self, path: str) -> None:
        self.folders.append(path)


class FakeFacade:
    """UI-only facade fake that records every edit boundary call."""

    def __init__(self, project: ProjectView) -> None:
        self.project = project
        self.metadata_calls: list[MetadataForm] = []
        self.classification_calls: list[tuple[int, Classification]] = []
        self.chapter_calls: list[tuple[Any, ...]] = []
        self.export_calls: list[tuple[str, bool]] = []
        self.relink_calls: list[str] = []
        self.save_calls = 0
        self.analysis_calls: list[str] = []
        self.output_already_exists = False
        self.next_export_output: ExportOutput | None = None
        self.analysis_output = AnalysisOutput(OperationStatus.COMPLETED, project)
        self.preview_items: tuple[StructureItem, ...] = ()
        self.preview_calls = 0

    def analyze(
        self, source_path: str, *, progress: ProgressReporter, cancellation: CancellationToken
    ) -> AnalysisOutput:
        del progress, cancellation
        self.analysis_calls.append(source_path)
        return self.analysis_output

    def update_metadata(self, project: object, metadata: MetadataForm) -> ProjectView:
        assert project is self.project.project_token
        self.metadata_calls.append(metadata)
        self.project = replace(self.project, metadata=metadata)
        return self.project

    def update_page_classification(
        self,
        project: object,
        page_index: int,
        classification: Classification,
    ) -> ProjectView:
        assert project is self.project.project_token
        self.classification_calls.append((page_index, classification))
        pages = list(self.project.pages)
        pages[page_index] = replace(pages[page_index], selected_classification=classification)
        self.project = replace(self.project, pages=tuple(pages))
        return self.project

    def add_chapter(
        self,
        project: object,
        title: str,
        start_page_index: int,
        end_page_index: int,
        level: int,
    ) -> ProjectView:
        assert project is self.project.project_token
        self.chapter_calls.append(("add", title, start_page_index, end_page_index, level))
        chapter = ChapterView(
            chapter_id=f"chapter-{len(self.project.chapters) + 1}",
            title=title,
            start_page_index=start_page_index,
            end_page_index=end_page_index,
            level=level,
        )
        self.project = replace(self.project, chapters=self.project.chapters + (chapter,))
        return self.project

    def remove_chapter(self, project: object, chapter_id: str) -> ProjectView:
        assert project is self.project.project_token
        self.chapter_calls.append(("remove", chapter_id))
        self.project = replace(
            self.project,
            chapters=tuple(
                chapter for chapter in self.project.chapters if chapter.chapter_id != chapter_id
            ),
        )
        return self.project

    def rename_chapter(self, project: object, chapter_id: str, title: str) -> ProjectView:
        assert project is self.project.project_token
        self.chapter_calls.append(("rename", chapter_id, title))
        chapters = tuple(
            replace(chapter, title=title) if chapter.chapter_id == chapter_id else chapter
            for chapter in self.project.chapters
        )
        self.project = replace(self.project, chapters=chapters)
        return self.project

    def reorder_chapter(self, project: object, chapter_id: str, new_index: int) -> ProjectView:
        assert project is self.project.project_token
        self.chapter_calls.append(("reorder", chapter_id, new_index))
        chapters = list(self.project.chapters)
        chapter = next(chapter for chapter in chapters if chapter.chapter_id == chapter_id)
        chapters.remove(chapter)
        chapters.insert(new_index, chapter)
        self.project = replace(self.project, chapters=tuple(chapters))
        return self.project

    def assign_chapter_start(
        self,
        project: object,
        chapter_id: str,
        start_page_index: int,
    ) -> ProjectView:
        assert project is self.project.project_token
        self.chapter_calls.append(("start", chapter_id, start_page_index))
        chapters = tuple(
            replace(chapter, start_page_index=start_page_index)
            if chapter.chapter_id == chapter_id
            else chapter
            for chapter in self.project.chapters
        )
        self.project = replace(self.project, chapters=chapters)
        return self.project

    def update_chapter(
        self,
        project: object,
        chapter_id: str,
        *,
        title: str,
        start_page_index: int,
        end_page_index: int,
        level: int,
    ) -> ProjectView:
        assert project is self.project.project_token
        self.chapter_calls.append(
            ("update", chapter_id, title, start_page_index, end_page_index, level)
        )
        chapters = tuple(
            replace(
                chapter,
                title=title,
                start_page_index=start_page_index,
                end_page_index=end_page_index,
                level=level,
            )
            if chapter.chapter_id == chapter_id
            else chapter
            for chapter in self.project.chapters
        )
        self.project = replace(self.project, chapters=chapters)
        return self.project

    def preview_structure(self, project: object) -> tuple[Any, ...]:
        assert project is self.project.project_token
        self.preview_calls += 1
        return self.preview_items

    def output_exists(self, output_path: str) -> bool:
        del output_path
        return self.output_already_exists

    def export(
        self,
        project: object,
        output_path: str,
        *,
        replace_existing: bool,
        progress: ProgressReporter,
        cancellation: CancellationToken,
    ) -> ExportOutput:
        del progress, cancellation
        assert project is self.project.project_token
        self.export_calls.append((output_path, replace_existing))
        if self.next_export_output is not None:
            return self.next_export_output
        return ExportOutput(
            status=OperationStatus.COMPLETED,
            output_path=output_path,
            output_committed=True,
        )

    def save_draft(self, project: object) -> None:
        assert project is self.project.project_token
        self.save_calls += 1

    def relink_source(
        self,
        project: object,
        source_path: str,
        *,
        progress: ProgressReporter,
        cancellation: CancellationToken,
    ) -> ProjectView:
        del progress, cancellation
        assert project is self.project.project_token
        self.relink_calls.append(source_path)
        self.project = replace(
            self.project, source_path=source_path, source_status="matched", can_export=True
        )
        return self.project


def make_project(source_path: str) -> ProjectView:
    """Create a compact project presentation with an explicit no-text warning."""

    no_text_warning = WarningView(
        code="no_text_layer",
        message="No text layer was detected; this page will use image fallback.",
        page_index=1,
    )
    # The opaque token is stable while the facade returns edited snapshots.
    # It is assigned below so every snapshot shares the same identity.
    token = object()
    pages = (
        PageReviewItem(
            page_index=0,
            detected_classification=Classification.TEXT,
            selected_classification=Classification.TEXT,
            text_character_count=420,
            text_preview="A short page preview",
        ),
        PageReviewItem(
            page_index=1,
            detected_classification=Classification.IMAGE,
            selected_classification=Classification.IMAGE,
            warnings=(no_text_warning,),
            has_text_layer=False,
        ),
    )
    return ProjectView(
        project_token=token,
        project_id="project-1",
        source_path=source_path,
        metadata=MetadataForm(title="Draft title", author="Author", language="en"),
        pages=pages,
        warnings=(no_text_warning,),
        can_export=True,
    )


def analyze_project(
    controller: MainWindowController,
    scheduler: FakeScheduler,
    facade: FakeFacade,
    source_path: str,
) -> None:
    """Drive the analysis operation to completion."""

    assert controller.import_pdf(source_path)
    scheduler.latest.complete(facade.analysis_output, use_operation=False)


def test_startup_import_signals_and_drop_validation(tmp_path: Path) -> None:
    source = tmp_path / "book.PDF"
    source.write_bytes(b"pdf")
    project = make_project(str(source))
    facade = FakeFacade(project)
    scheduler = FakeScheduler()
    controller = MainWindowController(facade, scheduler)

    assert controller.state.screen.value == UiScreen.IMPORT.value
    assert not controller.validate_drop([str(source), str(source)]).accepted
    assert not controller.validate_drop([str(tmp_path / "book.txt")]).accepted
    assert controller.validate_drop([str(source)]).accepted

    assert controller.handle_drop([str(source)])
    assert controller.active_operation is OperationKind.ANALYSIS
    scheduler.latest.complete(use_operation=True)
    assert facade.analysis_calls == [str(source)]
    assert controller.state.screen.value == UiScreen.REVIEW.value
    assert controller.state.project == project


def test_pdf_name_becomes_default_epub_name_after_analysis_and_restore(tmp_path: Path) -> None:
    source = tmp_path / "Quarterly Report.PDF"
    source.write_bytes(b"pdf")
    project = make_project(str(source))
    facade = FakeFacade(project)
    scheduler = FakeScheduler()
    controller = MainWindowController(facade, scheduler)

    analyze_project(controller, scheduler, facade, str(source))

    expected_output = str(tmp_path / "Quarterly Report.epub")
    assert controller.state.output_path == expected_output

    restored_controller = MainWindowController(facade, scheduler)
    restored_controller.restore_project(project)
    assert restored_controller.state.output_path == expected_output


def test_metadata_edits_and_classification_changes_cross_facade_boundary(tmp_path: Path) -> None:
    source = tmp_path / "book.pdf"
    source.write_bytes(b"pdf")
    project = make_project(str(source))
    facade = FakeFacade(project)
    scheduler = FakeScheduler()
    controller = MainWindowController(facade, scheduler)
    analyze_project(controller, scheduler, facade, str(source))

    assert controller.update_metadata(title="Updated title", author="New author")
    assert facade.metadata_calls[-1] == MetadataForm(
        title="Updated title",
        author="New author",
        language="en",
    )
    assert controller.state.metadata.title == "Updated title"
    assert controller.edit_classification(0, "mixed")
    assert facade.classification_calls[-1] == (0, Classification.MIXED)
    assert controller.state.pages[0].selected_classification == Classification.MIXED
    assert controller.state.autosave == AutosaveState.SCHEDULED


def test_chapter_add_remove_rename_start_assignment_and_reordering(tmp_path: Path) -> None:
    source = tmp_path / "book.pdf"
    source.write_bytes(b"pdf")
    facade = FakeFacade(make_project(str(source)))
    scheduler = FakeScheduler()
    controller = MainWindowController(facade, scheduler)
    analyze_project(controller, scheduler, facade, str(source))

    assert controller.add_chapter("First", 0, 0)
    assert controller.add_chapter("Second", 1, 1)
    second_id = controller.state.chapters[1].chapter_id
    first_id = controller.state.chapters[0].chapter_id
    assert controller.rename_chapter(first_id, "Renamed")
    assert controller.assign_chapter_start(second_id, 1)
    assert controller.reorder_chapter(second_id, 0)
    assert controller.state.chapters[0].chapter_id == second_id
    assert controller.remove_chapter(first_id)
    assert controller.state.chapters[0].title == "Second"
    assert ("reorder", second_id, 0) in facade.chapter_calls
    assert ("start", second_id, 1) in facade.chapter_calls


def test_progress_and_cancellation_are_non_blocking(tmp_path: Path) -> None:
    source = tmp_path / "book.pdf"
    source.write_bytes(b"pdf")
    facade = FakeFacade(make_project(str(source)))
    scheduler = FakeScheduler()
    controller = MainWindowController(facade, scheduler)
    assert controller.import_pdf(str(source))
    scheduler.latest.emit_progress(ProgressEvent("analysis", 2, 4, "Reading pages", 1))
    assert controller.state.busy
    assert controller.state.progress is not None
    assert controller.state.progress.completed == 2
    assert controller.cancel_operation()
    assert scheduler.latest.cancel_calls == 1
    scheduler.latest.cancel_complete()
    assert controller.state.error is not None
    assert controller.state.error.code == "cancelled"
    assert ErrorAction.RETRY in controller.state.error.actions


def test_scheduler_progress_adapter_preserves_ui_progress_shape_and_rejects_domain_values() -> None:
    delivered: list[ProgressEvent] = []
    adapter = _UiProgressReporterAdapter(delivered.append)
    determinate = ProgressEvent("analysis", 1, 2, "Read page 1 of 2", 0)
    indeterminate = ProgressEvent("analysis", 0, 0, "Preparing PDF analysis")

    adapter.report(determinate)
    adapter.report(indeterminate)

    assert delivered == [determinate, indeterminate]
    assert (delivered[0].completed, delivered[0].total) == (1, 2)
    assert (delivered[1].completed, delivered[1].total) == (0, 0)
    with pytest.raises(TypeError, match="ProgressEvent"):
        adapter.report(cast(ProgressEvent, ProgressUpdate(ProgressStage.ANALYSIS, 1, 2)))

    domain_update = ProgressUpdate(
        ProgressStage.ANALYSIS,
        completed=1,
        total=2,
        message="Read page 1 of 2",
        current_page_index=0,
    )
    assert _progress_event(domain_update) == determinate


def test_errors_warnings_and_actionable_reanalysis_relink_state(tmp_path: Path) -> None:
    source = tmp_path / "book.pdf"
    source.write_bytes(b"pdf")
    facade = FakeFacade(make_project(str(source)))
    facade.analysis_output = AnalysisOutput(
        status=OperationStatus.FAILED,
        error_code="source_changed",
        error_message="The PDF changed since the last analysis.",
    )
    scheduler = FakeScheduler()
    controller = MainWindowController(facade, scheduler)
    assert controller.import_pdf(str(source))
    scheduler.latest.complete(use_operation=True)
    assert controller.state.error is not None
    assert controller.state.error.code == "source_changed"
    assert controller.state.error.actions == (ErrorAction.RETRY,)

    facade.analysis_output = AnalysisOutput(OperationStatus.COMPLETED, facade.project)
    assert controller.retry_last_operation()
    scheduler.latest.complete(use_operation=True)
    assert controller.state.warnings[0].code == "no_text_layer"
    assert controller.state.pages[1].warnings[0].message.startswith("No text layer")


def test_autosave_generation_preserves_edits_made_while_saving(tmp_path: Path) -> None:
    source = tmp_path / "book.pdf"
    source.write_bytes(b"pdf")
    facade = FakeFacade(make_project(str(source)))
    scheduler = FakeScheduler()
    controller = MainWindowController(facade, scheduler)
    analyze_project(controller, scheduler, facade, str(source))

    assert controller.flush_autosave()
    first_save = scheduler.latest
    assert controller.update_metadata(title="Edited during save")
    first_save.complete(use_operation=True)

    assert scheduler.latest is not first_save
    assert controller.state.autosave is AutosaveState.SAVING
    scheduler.latest.complete(use_operation=True)
    assert facade.save_calls == 2
    assert controller.state.autosave.value == AutosaveState.SAVED.value


def test_close_after_cancellation_waits_until_dirty_draft_is_saved(tmp_path: Path) -> None:
    source = tmp_path / "book.pdf"
    source.write_bytes(b"pdf")
    output = tmp_path / "book.epub"
    facade = FakeFacade(make_project(str(source)))
    scheduler = FakeScheduler()
    controller = MainWindowController(facade, scheduler)
    analyze_project(controller, scheduler, facade, str(source))
    assert controller.export(str(output))
    export_operation = scheduler.latest

    assert controller.request_close().value == "waiting"
    export_operation.cancel_complete()
    assert not controller.state.close_ready
    autosave_operation = scheduler.latest
    assert autosave_operation is not export_operation
    autosave_operation.complete(use_operation=True)
    assert controller.state.close_ready


def test_autosave_retry_retries_save_and_initial_analysis_has_valid_action(
    tmp_path: Path,
) -> None:
    source = tmp_path / "book.pdf"
    source.write_bytes(b"pdf")
    facade = FakeFacade(make_project(str(source)))
    scheduler = FakeScheduler()
    controller = MainWindowController(facade, scheduler)
    analyze_project(controller, scheduler, facade, str(source))
    assert controller.flush_autosave()
    scheduler.latest.fail(TaskFailure("disk unavailable", "autosave_failed"))
    assert controller.retry_last_operation()
    scheduler.latest.complete(use_operation=True)
    assert facade.save_calls == 1

    second_controller = MainWindowController(facade, scheduler)
    facade.analysis_output = AnalysisOutput(
        OperationStatus.FAILED,
        error_code="analysis_failed",
        error_message="Could not analyze the PDF.",
    )
    assert second_controller.import_pdf(str(source))
    scheduler.latest.complete(use_operation=True)
    assert second_controller.state.error is not None
    assert second_controller.state.error.actions == (ErrorAction.RETRY,)


def test_busy_rejection_preserves_operation_and_cancel_handle(tmp_path: Path) -> None:
    first = tmp_path / "first.pdf"
    second = tmp_path / "second.pdf"
    first.write_bytes(b"pdf")
    second.write_bytes(b"pdf")
    facade = FakeFacade(make_project(str(first)))
    scheduler = FakeScheduler()
    controller = MainWindowController(facade, scheduler)
    assert controller.import_pdf(str(first))
    active = scheduler.latest

    assert not controller.import_pdf(str(second))
    assert controller.state.busy
    assert controller.state.operation is OperationKind.ANALYSIS
    assert controller.cancel_operation()
    assert active.cancel_calls == 1


def test_dirty_reimport_waits_for_save_and_preserves_project_on_failure(tmp_path: Path) -> None:
    first = tmp_path / "first.pdf"
    second = tmp_path / "second.pdf"
    first.write_bytes(b"pdf")
    second.write_bytes(b"pdf")
    original = make_project(str(first))
    facade = FakeFacade(original)
    scheduler = FakeScheduler()
    controller = MainWindowController(facade, scheduler)
    analyze_project(controller, scheduler, facade, str(first))

    assert not controller.import_pdf(str(second))
    save_operation = scheduler.latest
    save_operation.fail(TaskFailure("disk full", "autosave_failed"))
    assert controller.state.project == original
    assert facade.analysis_calls == []
    assert controller.retry_last_operation()
    scheduler.latest.complete(use_operation=True)
    analysis_operation = scheduler.latest
    assert analysis_operation is not save_operation
    facade.analysis_output = AnalysisOutput(
        OperationStatus.COMPLETED,
        replace(facade.project, source_path=str(second)),
    )
    analysis_operation.complete(use_operation=True)
    assert facade.analysis_calls == [str(second)]


def test_complete_chapter_update_and_completion_keep_warnings(tmp_path: Path) -> None:
    source = tmp_path / "book.pdf"
    source.write_bytes(b"pdf")
    output = tmp_path / "book.epub"
    facade = FakeFacade(make_project(str(source)))
    scheduler = FakeScheduler()
    controller = MainWindowController(facade, scheduler)
    analyze_project(controller, scheduler, facade, str(source))
    assert controller.add_chapter("Draft", 0, 0)
    chapter_id = controller.state.chapters[0].chapter_id
    assert controller.update_chapter(
        chapter_id,
        title="Final",
        start_page_index=0,
        end_page_index=1,
        level=2,
    )
    assert controller.state.chapters[0] == ChapterView(chapter_id, "Final", 0, 1, 2)
    assert controller.export(str(output))
    scheduler.latest.complete(use_operation=True)
    assert controller.state.screen is UiScreen.COMPLETED
    assert controller.state.warnings[0].code == "no_text_layer"


def test_export_confirmation_validation_display_and_completed_open_actions(tmp_path: Path) -> None:
    source = tmp_path / "book.pdf"
    source.write_bytes(b"pdf")
    output = tmp_path / "book.epub"
    facade = FakeFacade(make_project(str(source)))
    facade.output_already_exists = True
    scheduler = FakeScheduler()
    opener = FakeOpener()
    controller = MainWindowController(facade, scheduler, opener=opener)
    analyze_project(controller, scheduler, facade, str(source))
    assert controller.show_preview()
    controller.set_output_path(str(output))
    assert not controller.export()
    assert controller.state.error is not None
    assert controller.state.error.code == "output_exists"
    assert ErrorAction.CONFIRM_REPLACE in controller.state.error.actions
    assert controller.confirm_replace()
    scheduler.latest.complete(use_operation=True)
    assert facade.export_calls[-1] == (str(output), True)

    validation_issue = ValidationView("missing-resource", "A resource is missing", "OEBPS/a.xhtml")
    facade.next_export_output = ExportOutput(
        status=OperationStatus.FAILED,
        error_code="validation_failed",
        error_message="EPUB validation failed.",
        validation_issues=(validation_issue,),
    )
    assert controller.export(str(output), replace_existing=True)
    scheduler.latest.complete(use_operation=True)
    assert controller.state.screen.value == UiScreen.PREVIEW.value
    assert controller.state.validation_issues == (validation_issue,)
    assert controller.state.error is not None
    assert controller.state.error.code == "validation_failed"

    facade.next_export_output = None
    assert controller.export(str(output), replace_existing=True)
    scheduler.latest.complete(use_operation=True)
    assert controller.state.screen.value == UiScreen.COMPLETED.value
    assert controller.state.completed_output_path == str(output)
    assert controller.open_completed_file()
    assert controller.open_completed_folder()
    assert opener.files == [str(output)]
    assert opener.folders == [str(tmp_path)]


def test_close_requests_autosave_and_waits_for_completion(tmp_path: Path) -> None:
    source = tmp_path / "book.pdf"
    source.write_bytes(b"pdf")
    facade = FakeFacade(make_project(str(source)))
    scheduler = FakeScheduler()
    controller = MainWindowController(facade, scheduler)
    analyze_project(controller, scheduler, facade, str(source))
    controller.update_metadata(title="Changed")
    assert controller.state.autosave.value == AutosaveState.SCHEDULED.value

    result = controller.request_close()
    assert result.value == "waiting"
    assert controller.state.autosave.value == AutosaveState.SAVING.value
    scheduler.latest.complete(None, use_operation=True)
    assert facade.save_calls == 1
    saved_state: UiState = controller.state
    assert saved_state.autosave == AutosaveState.SAVED
    assert saved_state.close_ready


def test_headless_import_guard_is_graceful_when_pyside6_is_unavailable() -> None:
    if QT_AVAILABLE:
        pytest.skip("PySide6 is installed; the guard is only exercised without Qt")
    controller = cast(Any, object())
    with pytest.raises(QtUnavailableError, match="PySide6"):
        MainWindow(controller)
    with pytest.raises(QtUnavailableError, match="PySide6"):
        create_main_window(controller)


def test_offscreen_window_and_drop_signals_when_qt_is_available(tmp_path: Path) -> None:
    """Exercise widget construction and import/drop signal wiring when Qt exists."""

    if not QT_AVAILABLE:
        pytest.skip("PySide6 is not installed")
    from PySide6 import QtWidgets

    application = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    source = tmp_path / "signal-book.pdf"
    source.write_bytes(b"pdf")
    controller = MainWindowController(
        FakeFacade(make_project(str(source))),
        FakeScheduler(),
    )
    window = MainWindow(controller)
    assert window.findChild(QtWidgets.QFrame, "header") is None
    assert window.findChild(QtWidgets.QLabel, "sourceStatus") is None
    assert window.findChild(QtWidgets.QLabel, "autosaveStatus") is None
    assert window.import_page.drop_zone.findChild(QtWidgets.QPushButton, "primaryButton") is not None
    assert window.autosave_timer.isSingleShot()
    controller.restore_project(make_project(str(source)))
    window.review_page.refresh(controller.state)
    assert window.review_page.findChild(QtWidgets.QListWidget, "reviewWarnings") is None
    assert window.review_page.next_step_card.objectName() == "nextStepCard"
    assert window.review_page.next_step_summary.text().startswith("1 warning noted above")
    chapter_buttons = [
        button
        for button in window.review_page.findChildren(QtWidgets.QPushButton)
        if button.text() == "Build chapters"
    ]
    assert chapter_buttons == [window.review_page.chapters_button]
    chapter_requests: list[bool] = []
    window.review_page.chapters_requested.connect(lambda: chapter_requests.append(True))
    window.review_page.chapters_button.click()
    application.processEvents()
    assert chapter_requests == [True]
    assert controller.state.screen is UiScreen.CHAPTERS
    controller.restore_project(make_project(str(source)))
    imported_paths: list[str] = []
    dropped_paths: list[tuple[str, ...]] = []
    window.import_page.import_requested.connect(imported_paths.append)
    window.import_page.drop_requested.connect(dropped_paths.append)

    window.import_page.import_requested.emit(str(source))
    window.import_page.drop_zone.files_dropped.emit([str(source)])
    controller.restore_project(make_project(str(source)))
    window.preview_page.refresh(controller.state)
    output_paths: list[str] = []
    window.preview_page.output_path_changed.connect(output_paths.append)
    window.preview_page.output_edit.setText(str(tmp_path / "typed.epub"))
    window.preview_page.output_edit.editingFinished.emit()
    application.processEvents()

    assert imported_paths == [str(source)]
    assert dropped_paths == [(str(source),)]
    assert output_paths == [str(tmp_path / "typed.epub")]
    assert window.preview_page.warning_list.count() == 1
    first_review_row = window.review_page.page_list.itemWidget(window.review_page.page_list.item(0))
    assert first_review_row is not None
    assert any(
        label.text() == "Detected: Text"
        for label in first_review_row.findChildren(QtWidgets.QLabel)
    )
    window.close()


def _large_ui_state() -> UiState:
    """Build a realistic offscreen workload for render-cache regression tests."""

    from PySide6 import QtCore, QtGui

    image = QtGui.QImage(80, 96, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor("#5478b4"))
    buffer = QtCore.QBuffer()
    buffer.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
    cast(Any, image).save(buffer, "PNG")
    thumbnail = ThumbnailView(bytes(cast(Any, buffer.data())), "image/png")

    warnings = tuple(
        WarningView("synthetic-warning", "Synthetic conversion warning", page_index)
        for page_index in range(0, 217, 43)
    )
    pages = tuple(
        PageReviewItem(
            page_index=index,
            detected_classification=Classification.TEXT,
            selected_classification=Classification.TEXT,
            thumbnail=thumbnail,
            warnings=(warnings[index // 43],) if index % 43 == 0 else (),
            text_character_count=420,
            text_preview="Synthetic page preview for performance coverage",
        )
        for index in range(217)
    )
    chapters = tuple(
        ChapterView(
            chapter_id=f"chapter-{index + 1}",
            title=f"Chapter {index + 1}",
            start_page_index=index * 10,
            end_page_index=min(index * 10 + 9, 216),
            level=(index % 3) + 1,
        )
        for index in range(22)
    )
    structure = tuple(
        entry
        for index in range(217)
        for entry in (
            StructureItem(
                f"OEBPS/chapters/{index:03d}.xhtml",
                f"Chapter {index + 1}",
                "chapter",
            ),
            StructureItem(
                f"OEBPS/chapters/{index:03d}.xhtml#page-{index + 1:04d}",
                f"Page {index + 1}",
                "page",
                1,
            ),
            StructureItem(
                f"OEBPS/chapters/{index:03d}.xhtml#page-{index + 1:04d}#block-1",
                f"Block {index + 1}",
                "paragraph",
                2,
            ),
        )
    )
    project = ProjectView(
        project_token=object(),
        project_id="large-project",
        source_path="large.pdf",
        metadata=MetadataForm("Synthetic book", "Author"),
        pages=pages,
        chapters=chapters,
        warnings=warnings,
        can_export=True,
    )
    return UiState(
        screen=UiScreen.REVIEW,
        project=project,
        metadata=project.metadata,
        pages=pages,
        chapters=chapters,
        structure=structure,
        warnings=warnings,
        validation_issues=(ValidationView("synthetic", "Synthetic validation finding"),),
        autosave=AutosaveState.CLEAN,
    )


def _contrast_ratio(foreground: Any, background: Any) -> float:
    """Calculate WCAG relative luminance contrast for two QColor values."""

    def luminance(color: Any) -> float:
        channels = []
        for value in (color.red(), color.green(), color.blue()):
            normalized = value / 255
            channels.append(
                normalized / 12.92
                if normalized <= 0.04045
                else ((normalized + 0.055) / 1.055) ** 2.4
            )
        return float(0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2])

    lighter = max(luminance(foreground), luminance(background))
    darker = min(luminance(foreground), luminance(background))
    return (lighter + 0.05) / (darker + 0.05)


def test_offscreen_item_contrast_is_explicit_in_light_and_dark_palettes() -> None:
    """Tree/table/list text remains readable without inherited platform colors."""

    if not QT_AVAILABLE:
        pytest.skip("PySide6 is not installed")
    from PySide6 import QtGui, QtWidgets

    application = cast(
        QtWidgets.QApplication,
        QtWidgets.QApplication.instance() or QtWidgets.QApplication([]),
    )
    original_palette = application.palette()
    project = replace(
        make_project("contrast.pdf"),
        chapters=(ChapterView("chapter-1", "Chapter 1", 0, 1, 1),),
    )
    structure = (
        StructureItem("OEBPS/content.opf", "Package metadata", "package"),
        StructureItem("OEBPS/content.opf#title", "Title", "metadata", 1),
        StructureItem("OEBPS/nav.xhtml", "Navigation", "navigation"),
    )
    try:
        for dark in (False, True):
            palette = QtGui.QPalette()
            values = {
                QtGui.QPalette.ColorRole.Window: "#111827" if dark else "#f5f7fb",
                QtGui.QPalette.ColorRole.Base: "#1f2937" if dark else "#ffffff",
                QtGui.QPalette.ColorRole.AlternateBase: "#273449" if dark else "#f7f9fc",
                QtGui.QPalette.ColorRole.Text: "#f3f4f6" if dark else "#172033",
                QtGui.QPalette.ColorRole.WindowText: "#f3f4f6" if dark else "#172033",
                QtGui.QPalette.ColorRole.Button: "#374151" if dark else "#e8edf5",
                QtGui.QPalette.ColorRole.ButtonText: "#f3f4f6" if dark else "#172033",
                QtGui.QPalette.ColorRole.Highlight: "#3b6edb" if dark else "#cfe0ff",
                QtGui.QPalette.ColorRole.HighlightedText: "#ffffff" if dark else "#102a56",
            }
            for role, color in values.items():
                palette.setColor(role, color)
            application.setPalette(palette)

            facade = FakeFacade(project)
            facade.preview_items = structure
            controller = MainWindowController(facade, FakeScheduler())
            controller.restore_project(project)
            window = MainWindow(controller)
            assert controller.show_screen(UiScreen.CHAPTERS)
            application.processEvents()
            assert window.chapter_page.table.rowCount() == 1
            window.chapter_page.table.selectRow(0)
            assert controller.show_preview()
            application.processEvents()

            tree = window.preview_page.structure_list
            assert tree.topLevelItemCount() == 2
            assert tree.topLevelItem(0).text(0) == "OEBPS/content.opf"
            stylesheet = window.styleSheet()
            assert "QTreeWidget::item" in stylesheet
            assert "QHeaderView::section" in stylesheet
            assert "#validationList" in stylesheet
            for widget, background_role, foreground_role in (
                (tree, QtGui.QPalette.ColorRole.Base, QtGui.QPalette.ColorRole.Text),
                (
                    tree,
                    QtGui.QPalette.ColorRole.Highlight,
                    QtGui.QPalette.ColorRole.HighlightedText,
                ),
                (
                    tree.header(),
                    QtGui.QPalette.ColorRole.Button,
                    QtGui.QPalette.ColorRole.ButtonText,
                ),
                (
                    window.chapter_page.table,
                    QtGui.QPalette.ColorRole.Base,
                    QtGui.QPalette.ColorRole.Text,
                ),
                (
                    window.chapter_page.table,
                    QtGui.QPalette.ColorRole.Highlight,
                    QtGui.QPalette.ColorRole.HighlightedText,
                ),
                (
                    window.chapter_page.table.horizontalHeader(),
                    QtGui.QPalette.ColorRole.Button,
                    QtGui.QPalette.ColorRole.ButtonText,
                ),
                (
                    window.preview_page.validation_list,
                    QtGui.QPalette.ColorRole.Base,
                    QtGui.QPalette.ColorRole.Text,
                ),
                (
                    window.preview_page.warning_list,
                    QtGui.QPalette.ColorRole.Base,
                    QtGui.QPalette.ColorRole.Text,
                ),
            ):
                widget_palette = widget.palette()
                background = widget_palette.color(
                    QtGui.QPalette.ColorGroup.Active,
                    background_role,
                )
                foreground = widget_palette.color(
                    QtGui.QPalette.ColorGroup.Active,
                    foreground_role,
                )
                assert background.alpha() > 0
                assert foreground.alpha() > 0
                assert _contrast_ratio(foreground, background) >= 4.5

            disabled_palette = tree.palette()
            disabled_background = disabled_palette.color(
                QtGui.QPalette.ColorGroup.Disabled,
                QtGui.QPalette.ColorRole.Base,
            )
            disabled_foreground = disabled_palette.color(
                QtGui.QPalette.ColorGroup.Disabled,
                QtGui.QPalette.ColorRole.Text,
            )
            assert _contrast_ratio(disabled_foreground, disabled_background) >= 4.5
            window.close()
    finally:
        application.setPalette(original_palette)


def test_offscreen_large_project_tab_switches_use_cached_widgets() -> None:
    """A 217-page project keeps navigation under the interactive 100 ms target."""

    if not QT_AVAILABLE:
        pytest.skip("PySide6 is not installed")
    from PySide6 import QtWidgets

    application = cast(
        QtWidgets.QApplication,
        QtWidgets.QApplication.instance() or QtWidgets.QApplication([]),
    )
    state = _large_ui_state()
    assert state.project is not None
    facade = FakeFacade(state.project)
    facade.preview_items = state.structure
    controller = MainWindowController(facade, FakeScheduler())
    controller.restore_project(state.project)
    controller._replace_state(
        structure=state.structure,
        validation_issues=state.validation_issues,
    )
    window = MainWindow(controller)
    application.processEvents()
    assert window.review_page.page_list.count() == 217
    page_row = window.review_page.page_list.itemWidget(window.review_page.page_list.item(40))
    assert page_row is not None

    assert controller.show_screen(UiScreen.CHAPTERS)
    application.processEvents()
    chapter_item = window.chapter_page.table.item(0, 0)
    assert chapter_item is not None
    window.chapter_page.table.selectRow(4)

    assert controller.show_preview()
    application.processEvents()
    structure_item = window.preview_page.structure_list.topLevelItem(0)
    assert structure_item is not None
    structure_item.setExpanded(True)
    selected_item = structure_item.child(0)
    assert selected_item is not None
    window.preview_page.structure_list.setCurrentItem(selected_item)

    timings_ms: list[float] = []
    for screen in (
        UiScreen.REVIEW,
        UiScreen.CHAPTERS,
        UiScreen.PREVIEW,
        UiScreen.REVIEW,
        UiScreen.CHAPTERS,
        UiScreen.PREVIEW,
    ):
        started = time.perf_counter()
        assert controller.show_preview() if screen is UiScreen.PREVIEW else controller.show_screen(screen)
        application.processEvents()
        timings_ms.append((time.perf_counter() - started) * 1000)

    assert max(timings_ms) < 100
    assert facade.preview_calls == 1
    assert window.review_page.page_list.itemWidget(window.review_page.page_list.item(40)) is page_row
    assert window.chapter_page.table.item(0, 0) is chapter_item
    assert window.preview_page.structure_list.topLevelItem(0) is structure_item
    assert structure_item.isExpanded()
    assert window.preview_page.structure_list.currentItem() is selected_item
    window.close()


def test_ui_state_is_immutable_and_operation_events_are_typed() -> None:
    state = UiState()
    with pytest.raises(AttributeError):
        state.screen = UiScreen.REVIEW  # type: ignore[misc]
    progress = ProgressEvent("export", 1, 2, "Writing")
    assert progress.completed == 1
