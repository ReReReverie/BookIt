"""Focused tests for the queue controller and single-workspace Qt view."""

from __future__ import annotations

import base64
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from pdf_to_epub_converter.ui.controller import MainWindowController
from pdf_to_epub_converter.ui.models import (
    ConflictAction,
    CoverChoice,
    CoverPreview,
    QueueConflict,
    QueueItemError,
    QueueItemStatus,
    QueueItemView,
    QueueProgress,
    QueueSnapshot,
    QueueState,
    RejectedSourceView,
)
from pdf_to_epub_converter.ui.qt_compat import QT_AVAILABLE, QtUnavailableError
from pdf_to_epub_converter.ui.widgets import MainWindow, create_main_window

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _item(
    item_id: str,
    path: str,
    *,
    status: QueueItemStatus = QueueItemStatus.READY,
    title: str = "",
    cover: CoverChoice | None = None,
    error: QueueItemError | None = None,
    progress: QueueProgress | None = None,
) -> QueueItemView:
    return QueueItemView(
        item_id=item_id,
        source_path=path,
        canonical_source_path=path.casefold(),
        status=status,
        title=title,
        author="Unknown",
        language="en",
        cover=cover or CoverChoice.first_page(),
        error=error,
        progress=progress,
    )


class FakeQueueFacade:
    """Small synchronous facade fake that publishes immutable queue snapshots."""

    def __init__(self, snapshot: QueueSnapshot | None = None) -> None:
        self._snapshot = snapshot or QueueSnapshot()
        self._listeners: list[Any] = []
        self.add_calls: list[tuple[str, ...]] = []
        self.folder_calls: list[str] = []
        self.update_calls: list[tuple[str, dict[str, object]]] = []
        self.remove_calls: list[str] = []
        self.start_calls = 0
        self.retry_calls = 0
        self.cancel_calls = 0
        self.resolve_calls: list[tuple[str, str, ConflictAction]] = []
        self.preview_calls: list[str] = []
        self.close_calls: list[bool] = []

    def snapshot(self) -> QueueSnapshot:
        return self._snapshot

    def subscribe(self, listener: Any) -> Any:
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def publish(self, snapshot: QueueSnapshot) -> None:
        self._snapshot = snapshot
        for listener in tuple(self._listeners):
            listener(snapshot)

    def add_sources(self, paths: tuple[str, ...]) -> QueueSnapshot:
        self.add_calls.append(paths)
        return self._snapshot

    def remove_item(self, item_id: str) -> QueueSnapshot:
        self.remove_calls.append(item_id)
        self._snapshot = replace(
            self._snapshot,
            items=tuple(item for item in self._snapshot.items if item.item_id != item_id),
        )
        return self._snapshot

    def update_item(self, item_id: str, **changes: object) -> QueueSnapshot:
        self.update_calls.append((item_id, changes))
        values = {key: value for key, value in changes.items() if value is not None}
        self._snapshot = replace(
            self._snapshot,
            items=tuple(
                replace(item, **values) if item.item_id == item_id else item
                for item in self._snapshot.items
            ),
        )
        return self._snapshot

    def set_export_folder(self, path: str) -> QueueSnapshot:
        self.folder_calls.append(path)
        self._snapshot = replace(self._snapshot, export_folder=path)
        return self._snapshot

    def start(self) -> QueueSnapshot:
        self.start_calls += 1
        return self._snapshot

    def retry_failed(self) -> QueueSnapshot:
        self.retry_calls += 1
        return self._snapshot

    def resolve_conflict(
        self, item_id: str, operation_id: str, action: ConflictAction
    ) -> QueueSnapshot:
        self.resolve_calls.append((item_id, operation_id, action))
        self._snapshot = replace(
            self._snapshot,
            state=QueueState.IDLE,
            conflict=None,
            active_item_id=None,
            active_operation_id=None,
        )
        return self._snapshot

    def preview_cover(self, item_id: str) -> CoverPreview:
        self.preview_calls.append(item_id)
        return CoverPreview(_PNG)

    def cancel(self) -> QueueSnapshot:
        self.cancel_calls += 1
        return self._snapshot

    def close(self, wait: bool = True) -> None:
        self.close_calls.append(wait)


def test_controller_accepts_multi_select_and_drop_paths_without_wizard_state(
    tmp_path: Path,
) -> None:
    facade = FakeQueueFacade()
    controller = MainWindowController(facade)
    first = tmp_path / "one.pdf"
    second = tmp_path / "two.pdf"

    snapshot = controller.add_sources((first, second))

    assert snapshot is facade.snapshot()
    assert facade.add_calls == [(str(first), str(second))]
    assert controller.state is snapshot
    assert controller.handle_drop(("unsupported.txt", "book.pdf")) is snapshot
    assert facade.add_calls[-1] == ("unsupported.txt", "book.pdf")


def test_controller_normalises_paths_and_preserves_facade_rejection_snapshot() -> None:
    rejected = RejectedSourceView("folder", "directory", "Folders are not supported")
    snapshot = QueueSnapshot(rejected=(rejected,))
    facade = FakeQueueFacade(snapshot)
    controller = MainWindowController(facade)

    controller.add_sources(("book.pdf", "folder"))

    assert controller.snapshot.rejected == (rejected,)
    assert controller.snapshot.items == ()


def test_controller_routes_metadata_cover_folder_and_retry_commands() -> None:
    book = _item("book-1", "book.pdf")
    facade = FakeQueueFacade(QueueSnapshot(items=(book,)))
    controller = MainWindowController(facade)

    controller.set_export_folder("exports")
    controller.update_item(
        "book-1",
        title="Edited",
        author="Reader",
        language="fil",
        cover=CoverChoice.no_cover(),
    )
    controller.retry_failed()

    assert facade.folder_calls == ["exports"]
    assert facade.update_calls[0][0] == "book-1"
    assert facade.update_calls[0][1]["cover"] == CoverChoice.no_cover()
    assert facade.retry_calls == 1


def test_controller_close_cancels_active_work_then_closes_facade() -> None:
    active = _item("book-1", "book.pdf", status=QueueItemStatus.RUNNING)
    facade = FakeQueueFacade(
        QueueSnapshot(
            state=QueueState.RUNNING,
            items=(active,),
            active_item_id="book-1",
            active_operation_id="operation-1",
            close_ready=False,
        )
    )
    controller = MainWindowController(facade)

    controller.close()
    controller.close()

    assert facade.cancel_calls == 1
    assert facade.close_calls == [True]
    assert controller.is_closed


def test_controller_rejects_invalid_conflict_action_and_cover_preview_type() -> None:
    facade = FakeQueueFacade(QueueSnapshot(items=(_item("book-1", "book.pdf"),)))
    controller = MainWindowController(facade)

    with pytest.raises(TypeError):
        controller.resolve_conflict("book-1", "op-1", "cancel")  # type: ignore[arg-type]
    assert controller.preview_cover().data == _PNG
    assert facade.preview_calls == ["book-1"]


@pytest.fixture
def qt_app() -> Any:
    if not QT_AVAILABLE:
        pytest.skip("PySide6 is not installed")
    from PySide6 import QtWidgets

    application = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield application


def _window_with_books() -> tuple[FakeQueueFacade, MainWindowController, Any]:
    first = _item("book-1", "one.pdf", title="One")
    second = _item("book-2", "two.pdf", title="Two")
    facade = FakeQueueFacade(QueueSnapshot(items=(first, second), export_folder="exports"))
    controller = MainWindowController(facade)
    window = MainWindow(controller)
    return facade, controller, window


def test_offscreen_window_exposes_one_queue_workspace_and_multi_drop(qt_app: Any) -> None:
    facade, controller, window = _window_with_books()
    qt_app.processEvents()

    assert window.queue_list.rowCount() == 2
    assert hasattr(window, "drop_zone")
    assert not hasattr(window, "review_page")
    assert not hasattr(window, "chapter_page")
    assert not hasattr(window, "preview_page")
    assert not hasattr(window, "autosave_timer")
    from PySide6 import QtWidgets

    assert window.findChild(QtWidgets.QWidget, "autosaveStatus") is None

    window.drop_zone.files_dropped.emit(["third.pdf", "notes.txt"])
    qt_app.processEvents()
    assert facade.add_calls[-1] == ("third.pdf", "notes.txt")
    window.close()
    assert controller.is_closed


def test_offscreen_window_freezes_editors_folder_add_remove_but_keeps_cancel(
    qt_app: Any,
) -> None:
    facade, _controller, window = _window_with_books()
    active = _item(
        "book-1",
        "one.pdf",
        status=QueueItemStatus.RUNNING,
        title="One",
        progress=QueueProgress("export", 2, 4, "Writing"),
    )
    facade.publish(
        QueueSnapshot(
            state=QueueState.RUNNING,
            items=(active, _item("book-2", "two.pdf", title="Two")),
            export_folder="exports",
            active_item_id="book-1",
            active_operation_id="op-1",
        )
    )
    qt_app.processEvents()

    assert not window.drop_zone.isEnabled()
    assert not window.export_folder_button.isEnabled()
    assert not window.remove_button.isEnabled()
    assert not window.selected_editor.isEnabled()
    assert window.cancel_button.isEnabled()
    assert window.progress_bar.value() == 50
    window.close()


def test_offscreen_window_shows_failure_reason_and_retries_failed_only(qt_app: Any) -> None:
    failure = QueueItemError(
        "validation_failed",
        "EPUB validation failed",
        "Check the source and retry this book.",
    )
    snapshot = QueueSnapshot(
        state=QueueState.COMPLETED,
        items=(
            _item("done", "done.pdf", status=QueueItemStatus.COMPLETED, title="Done"),
            _item("failed", "failed.pdf", status=QueueItemStatus.FAILED, error=failure),
        ),
        export_folder="exports",
    )
    facade = FakeQueueFacade(snapshot)
    controller = MainWindowController(facade)
    window = MainWindow(controller)
    qt_app.processEvents()

    assert "EPUB validation failed" in window.queue_list.item(1, 3).text()
    assert "Check the source" in window.queue_list.item(1, 3).text()
    window.retry_button.click()
    assert facade.retry_calls == 1
    window.close()


def test_offscreen_window_requests_cover_preview_only_for_selected_book(qt_app: Any) -> None:
    facade, _controller, window = _window_with_books()
    qt_app.processEvents()
    assert facade.preview_calls == ["book-1"]

    window.queue_list.selectRow(1)
    qt_app.processEvents()

    assert facade.preview_calls == ["book-1", "book-2"]
    assert not hasattr(window, "page_thumbnail_list")
    window.close()


def test_selected_book_editor_keeps_title_and_controls_clear_of_border(qt_app: Any) -> None:
    _facade, _controller, window = _window_with_books()
    window.show()
    qt_app.processEvents()

    group = window.selected_editor
    layout = group.layout()
    margins = layout.contentsMargins()
    line_height = group.fontMetrics().lineSpacing()

    assert margins.left() >= 12
    assert margins.right() >= 12
    assert margins.bottom() >= 12
    assert margins.top() >= line_height + 10
    assert "QGroupBox#selectedBookEditor::title" in window.styleSheet()
    assert "subcontrol-origin: margin" in window.styleSheet()

    safe_interior = group.rect().adjusted(10, line_height + 8, -10, -10)
    controls = (
        window.title_edit,
        window.author_edit,
        window.language_edit,
        window.first_page_radio,
        window.custom_cover_radio,
        window.no_cover_radio,
        window.custom_cover_button,
        window.cover_preview,
    )
    for control in controls:
        top_left = control.mapTo(group, control.rect().topLeft())
        bottom_right = control.mapTo(group, control.rect().bottomRight())
        assert safe_interior.contains(top_left)
        assert safe_interior.contains(bottom_right)

    for control in (
        window.title_edit,
        window.author_edit,
        window.language_edit,
        window.custom_cover_button,
    ):
        assert control.height() >= control.fontMetrics().lineSpacing() + 12
    for control in (
        window.first_page_radio,
        window.custom_cover_radio,
        window.no_cover_radio,
    ):
        assert control.height() >= control.fontMetrics().lineSpacing() + 8

    window.close()


def test_minimum_window_keeps_four_queue_rows_visible_and_scrollable(qt_app: Any) -> None:
    books = tuple(
        _item(f"book-{index}", f"book-{index}.pdf", title=f"Book {index}")
        for index in range(9)
    )
    facade = FakeQueueFacade(QueueSnapshot(items=books, export_folder="exports"))
    window = MainWindow(MainWindowController(facade))
    window.resize(window.minimumSize())
    window.show()
    qt_app.processEvents()

    assert window.height() <= 720
    assert window.drop_zone.height() < 122
    assert window.drop_zone.choose_button.isVisible()

    table = window.queue_table
    viewport_rect = table.viewport().rect()
    assert table.horizontalHeader().isVisible()
    for row in range(4):
        item = table.item(row, 0)
        assert item is not None
        item_rect = table.visualItemRect(item)
        assert viewport_rect.contains(item_rect.topLeft())
        assert viewport_rect.contains(item_rect.bottomRight())
    assert table.verticalScrollBar().maximum() > 0

    assert table.geometry().bottom() < window.selected_editor.geometry().top()
    assert window.selected_editor.geometry().bottom() < window.start_button.geometry().top()

    window.close()


def test_drop_zone_restores_expanded_height_and_content(qt_app: Any) -> None:
    _facade, _controller, window = _window_with_books()
    window.show()
    qt_app.processEvents()
    drop_zone = window.drop_zone

    drop_zone.set_compact(True)
    qt_app.processEvents()
    assert drop_zone.maximumHeight() < 122
    assert drop_zone.choose_button.isVisible()
    assert not drop_zone.title_label.isVisible()
    assert not drop_zone.detail_label.isVisible()

    drop_zone.set_compact(False)
    qt_app.processEvents()
    assert drop_zone.minimumHeight() == 122
    assert drop_zone.maximumHeight() > 122
    assert drop_zone.title_label.isVisible()
    assert drop_zone.detail_label.isVisible()
    assert drop_zone.choose_button.isVisible()

    window.close()


def test_conflict_dialog_dismissal_resolves_current_conflict_as_cancel(qt_app: Any) -> None:
    facade, _controller, window = _window_with_books()
    conflict = QueueConflict(
        item_id="book-1",
        operation_id="operation-9",
        source_path="one.pdf",
        output_path="exports/one.epub",
    )
    facade.publish(
        QueueSnapshot(
            state=QueueState.WAITING_CONFLICT,
            items=(_item("book-1", "one.pdf", status=QueueItemStatus.WAITING_CONFLICT),),
            export_folder="exports",
            active_item_id="book-1",
            active_operation_id="operation-9",
            conflict=conflict,
        )
    )
    qt_app.processEvents()
    assert window._conflict_dialog is not None

    window._conflict_dialog.reject()
    qt_app.processEvents()

    assert facade.resolve_calls == [("book-1", "operation-9", ConflictAction.CANCEL)]
    window.close()


def test_widget_factory_and_import_guard() -> None:
    if QT_AVAILABLE:
        return
    with pytest.raises(QtUnavailableError):
        create_main_window(MainWindowController(FakeQueueFacade()))
