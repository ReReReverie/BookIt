"""PySide6 widgets for the offline multi-book PDF-to-EPUB queue."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .controller import MainWindowController
from .models import (
    ConflictAction,
    CoverChoice,
    CoverChoiceKind,
    CoverPreview,
    QueueItemStatus,
    QueueItemView,
    QueueSnapshot,
    QueueState,
)
from .qt_compat import QT_AVAILABLE, QtCore, QtGui, QtWidgets, require_qt

if QT_AVAILABLE:

    def _theme_colors() -> dict[str, str]:
        """Return semantic colors with enough contrast in light and dark themes."""

        application = QtWidgets.QApplication.instance()
        palette = application.palette() if application is not None else QtGui.QPalette()
        dark = (
            palette.color(QtGui.QPalette.ColorRole.Window).lightness() < 128
            or palette.color(QtGui.QPalette.ColorRole.Base).lightness() < 128
        )
        if dark:
            return {
                "window": "#171a18",
                "surface": "#252a26",
                "alternate": "#2d332e",
                "foreground": "#f3f4ee",
                "secondary": "#b9c0b8",
                "border": "#4a534b",
                "accent": "#e39a78",
                "accent_hover": "#f0b08f",
                "selection": "#526b59",
                "selection_foreground": "#ffffff",
                "warning_surface": "#493c25",
                "warning_foreground": "#f5d58a",
                "error_surface": "#4a2c2b",
                "error_foreground": "#ffd4cb",
                "disabled_surface": "#303530",
                "disabled_foreground": "#aab0a8",
            }
        return {
            "window": "#f4f1ea",
            "surface": "#fffdf9",
            "alternate": "#f8f5ee",
            "foreground": "#272b27",
            "secondary": "#677168",
            "border": "#d9d5cc",
            "accent": "#a9563d",
            "accent_hover": "#8d432f",
            "selection": "#e6d7c7",
            "selection_foreground": "#34261f",
            "warning_surface": "#fff3d8",
            "warning_foreground": "#6b4c13",
            "error_surface": "#fff0ec",
            "error_foreground": "#863d31",
            "disabled_surface": "#ebe9e3",
            "disabled_foreground": "#686d67",
        }


    def _clear_layout(layout: Any) -> None:
        """Delete child widgets from a layout without assuming a concrete layout type."""

        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
            child_layout = item.layout()
            if child_layout is not None:
                _clear_layout(child_layout)


    def _make_label(text: str, *, object_name: str | None = None) -> Any:
        label = QtWidgets.QLabel(text)
        if object_name:
            label.setObjectName(object_name)
        label.setWordWrap(True)
        return label


    class DropZone(QtWidgets.QFrame):  # type: ignore[misc]
        """Accessible multi-file PDF drop target with a picker fallback."""

        files_dropped = QtCore.Signal(object)
        choose_requested = QtCore.Signal()

        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self.setAcceptDrops(True)
            self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
            self.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)
            self.setObjectName("dropZone")
            self._expanded_maximum_height = self.maximumHeight()
            self.setMinimumHeight(122)

            self._layout = QtWidgets.QVBoxLayout(self)
            self._layout.setContentsMargins(24, 18, 24, 18)
            self._layout.setSpacing(7)
            self._layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

            self.title_label = _make_label("Drop PDF files here")
            self.title_label.setObjectName("dropTitle")
            self.title_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            self.title_label.setAccessibleName("PDF drop target")
            self._layout.addWidget(self.title_label)

            self.detail_label = _make_label(
                "Add several books at once. Non-PDF files and duplicates are reported below."
            )
            self.detail_label.setObjectName("dropDetail")
            self.detail_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            self._layout.addWidget(self.detail_label)

            self.choose_button = QtWidgets.QPushButton("Choose PDF files")
            self.choose_button.setObjectName("chooseSourcesButton")
            self.choose_button.setAccessibleName("Choose PDF files")
            self.choose_button.clicked.connect(self.choose_requested.emit)
            self._layout.addWidget(
                self.choose_button, alignment=QtCore.Qt.AlignmentFlag.AlignCenter
            )

        def set_compact(self, compact: bool) -> None:
            """Keep adding files available without reserving the full empty-state panel."""

            self.title_label.setVisible(not compact)
            self.detail_label.setVisible(not compact)
            if compact:
                compact_height = max(
                    48,
                    self.choose_button.sizeHint().height() + 16,
                )
                self._layout.setContentsMargins(12, 8, 12, 8)
                self.setMinimumHeight(compact_height)
                self.setMaximumHeight(compact_height)
            else:
                self._layout.setContentsMargins(24, 18, 24, 18)
                self.setMaximumHeight(self._expanded_maximum_height)
                self.setMinimumHeight(122)

        def dragEnterEvent(self, event: Any) -> None:
            if event.mimeData().hasUrls():
                event.acceptProposedAction()
            else:
                event.ignore()

        def dragMoveEvent(self, event: Any) -> None:
            if event.mimeData().hasUrls():
                event.acceptProposedAction()
            else:
                event.ignore()

        def dropEvent(self, event: Any) -> None:
            if not event.mimeData().hasUrls():
                event.ignore()
                return
            paths: list[str] = []
            for url in event.mimeData().urls():
                local_path = url.toLocalFile()
                paths.append(local_path if local_path else url.toString())
            self.files_dropped.emit(paths)
            event.acceptProposedAction()

        def keyPressEvent(self, event: Any) -> None:
            if event.key() in (
                QtCore.Qt.Key.Key_Return,
                QtCore.Qt.Key.Key_Enter,
                QtCore.Qt.Key.Key_Space,
            ):
                self.choose_requested.emit()
                event.accept()
                return
            super().keyPressEvent(event)


    class ConflictDialog(QtWidgets.QDialog):  # type: ignore[misc]
        """Non-blocking overwrite prompt whose dismissal means cancel."""

        action_selected = QtCore.Signal(object)

        def __init__(self, snapshot_conflict: Any, parent: Any = None) -> None:
            super().__init__(parent)
            self._resolved = False
            self.setModal(False)
            self.setObjectName("conflictDialog")
            self.setWindowTitle("Replace existing EPUB?")
            self.setMinimumWidth(430)

            layout = QtWidgets.QVBoxLayout(self)
            title = _make_label("An EPUB with this name already exists.")
            title.setObjectName("conflictTitle")
            layout.addWidget(title)
            destination = _make_label(str(snapshot_conflict.output_path))
            destination.setObjectName("conflictPath")
            destination.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(destination)
            hint = _make_label("Replace it, skip this book, or cancel the queue.")
            hint.setObjectName("conflictHint")
            layout.addWidget(hint)

            buttons = QtWidgets.QDialogButtonBox()
            self.replace_button = buttons.addButton(
                "Replace", QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole
            )
            self.replace_button.setObjectName("replaceConflictButton")
            self.skip_button = buttons.addButton(
                "Skip", QtWidgets.QDialogButtonBox.ButtonRole.DestructiveRole
            )
            self.skip_button.setObjectName("skipConflictButton")
            self.cancel_button = buttons.addButton(
                "Cancel", QtWidgets.QDialogButtonBox.ButtonRole.RejectRole
            )
            self.cancel_button.setObjectName("cancelConflictButton")
            buttons.accepted.connect(lambda: self._choose(ConflictAction.REPLACE))
            buttons.rejected.connect(lambda: self._choose(ConflictAction.CANCEL))
            self.skip_button.clicked.connect(lambda: self._choose(ConflictAction.SKIP))
            layout.addWidget(buttons)

        def _choose(self, action: ConflictAction) -> None:
            if self._resolved:
                return
            self._resolved = True
            self.action_selected.emit(action)
            self.accept() if action is ConflictAction.REPLACE else self.reject()

        def dismiss_without_action(self) -> None:
            """Close during a state refresh without producing a second cancel."""

            self._resolved = True
            self.close()

        def reject(self) -> None:
            if not self._resolved:
                self._resolved = True
                self.action_selected.emit(ConflictAction.CANCEL)
            super().reject()

        def closeEvent(self, event: Any) -> None:
            if not self._resolved:
                self._resolved = True
                self.action_selected.emit(ConflictAction.CANCEL)
            event.accept()


    class MainWindow(QtWidgets.QMainWindow):  # type: ignore[misc]
        """Single-workspace queue window for selecting, editing, and exporting books."""

        snapshot_received = QtCore.Signal(object)

        def __init__(self, controller: MainWindowController, parent: Any = None) -> None:
            require_qt()
            super().__init__(parent)
            self.controller = controller
            self._snapshot = controller.snapshot
            self._syncing = False
            self._refreshing_table = False
            self._editor_item_id: str | None = None
            self._editor_dirty = False
            self._loaded_editor_signature: tuple[str, str, str, CoverChoice] | None = None
            self._cover_preview_item_id: str | None = None
            self._cover_preview_choice: CoverChoice | None = None
            self._cover_preview_attempt: tuple[str, CoverChoice, QueueItemStatus] | None = None
            self._conflict_dialog: ConflictDialog | None = None
            self._conflict_key: tuple[str, str] | None = None
            self._closed = False

            self.setObjectName("mainWindow")
            self.setWindowTitle("BookIT · PDF to EPUB")
            self.setMinimumSize(820, 720)
            self.resize(1080, 820)
            self._build_ui()
            self.snapshot_received.connect(
                self._render_snapshot,
                QtCore.Qt.ConnectionType.QueuedConnection,
            )
            self._unsubscribe = controller.subscribe(self._receive_snapshot)
            self._render_snapshot(self._snapshot)

        def _build_ui(self) -> None:
            colors = _theme_colors()
            central = QtWidgets.QWidget()
            central.setObjectName("workspace")
            self.setCentralWidget(central)
            root = QtWidgets.QVBoxLayout(central)
            root.setContentsMargins(20, 16, 20, 16)
            root.setSpacing(6)

            header = QtWidgets.QHBoxLayout()
            heading_column = QtWidgets.QVBoxLayout()
            heading_column.setSpacing(2)
            heading = _make_label("Convert books in one queue")
            heading.setObjectName("windowHeading")
            heading.setStyleSheet("font-size: 23px; font-weight: 700;")
            heading.setWordWrap(False)
            heading_column.addWidget(heading)
            subtitle = _make_label(
                "Choose PDFs, review lightweight metadata, and export sequentially."
            )
            subtitle.setObjectName("windowSubtitle")
            heading_column.addWidget(subtitle)
            header.addLayout(heading_column, stretch=1)
            privacy = _make_label("PRIVATE · OFFLINE")
            privacy.setObjectName("privacyLabel")
            privacy.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight)
            privacy.setWordWrap(False)
            header.addWidget(privacy, alignment=QtCore.Qt.AlignmentFlag.AlignTop)
            root.addLayout(header)

            folder_row = QtWidgets.QHBoxLayout()
            folder_label = _make_label("Export folder")
            folder_label.setObjectName("exportFolderCaption")
            folder_row.addWidget(folder_label)
            self.export_folder_label = _make_label("No folder selected")
            self.export_folder_label.setObjectName("exportFolderLabel")
            self.export_folder_label.setTextInteractionFlags(
                QtCore.Qt.TextInteractionFlag.TextSelectableByMouse
            )
            folder_row.addWidget(self.export_folder_label, stretch=1)
            self.export_folder_button = QtWidgets.QPushButton("Choose folder…")
            self.export_folder_button.setObjectName("exportFolderButton")
            self.export_folder_button.setAccessibleName("Choose export folder")
            self.export_folder_button.clicked.connect(self._choose_export_folder)
            folder_row.addWidget(self.export_folder_button)
            root.addLayout(folder_row)

            self.drop_zone = DropZone()
            self.source_drop_zone = self.drop_zone
            self.drop_zone.files_dropped.connect(self._on_sources_dropped)
            self.drop_zone.choose_requested.connect(self._choose_sources)
            root.addWidget(self.drop_zone)

            self.source_feedback = _make_label(" ", object_name="sourceFeedback")
            self.source_feedback.setMinimumHeight(20)
            root.addWidget(self.source_feedback)

            queue_header = QtWidgets.QHBoxLayout()
            queue_title = _make_label("Books in this queue")
            queue_title.setObjectName("queueHeading")
            queue_title.setStyleSheet("font-size: 16px; font-weight: 700;")
            queue_header.addWidget(queue_title)
            queue_header.addStretch(1)
            self.queue_count_label = _make_label("0 books", object_name="queueCount")
            queue_header.addWidget(self.queue_count_label)
            root.addLayout(queue_header)

            self.queue_table = QtWidgets.QTableWidget(0, 4)
            self.queue_list = self.queue_table
            self.queue_table.setObjectName("queueList")
            self.queue_table.setAccessibleName("PDF conversion queue")
            self.queue_table.setHorizontalHeaderLabels(("Book", "Status", "Progress", "Details"))
            self.queue_table.setSelectionBehavior(
                QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows
            )
            self.queue_table.setSelectionMode(
                QtWidgets.QAbstractItemView.SelectionMode.SingleSelection
            )
            self.queue_table.setVerticalScrollMode(
                QtWidgets.QAbstractItemView.ScrollMode.ScrollPerItem
            )
            self.queue_table.setEditTriggers(
                QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers
            )
            self.queue_table.setAlternatingRowColors(True)
            self.queue_table.setWordWrap(True)
            self.queue_table.verticalHeader().setVisible(False)
            header_view = self.queue_table.horizontalHeader()
            header_view.setStretchLastSection(True)
            header_view.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
            header_view.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
            header_view.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
            header_view.setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeMode.Stretch)
            self.queue_table.itemSelectionChanged.connect(self._on_table_selection_changed)
            root.addWidget(self.queue_table, stretch=2)

            self.rejected_list = QtWidgets.QListWidget()
            self.rejected_list.setObjectName("rejectedSources")
            self.rejected_list.setAccessibleName("Rejected source files")
            self.rejected_list.setMaximumHeight(74)
            self.rejected_list.setVisible(False)
            root.addWidget(self.rejected_list)

            self.selected_editor = QtWidgets.QGroupBox("Selected book")
            self.selected_editor.setObjectName("selectedBookEditor")
            editor_line_height = self.selected_editor.fontMetrics().lineSpacing()
            editor_control_height = max(32, editor_line_height + 14)
            editor_option_height = max(26, editor_line_height + 10)
            editor_layout = QtWidgets.QHBoxLayout(self.selected_editor)
            editor_layout.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
            editor_layout.setContentsMargins(16, editor_line_height + 14, 16, 16)
            editor_layout.setSpacing(16)
            form = QtWidgets.QFormLayout()
            form.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
            form.setFormAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
            form.setLabelAlignment(
                QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter
            )
            form.setHorizontalSpacing(14)
            form.setVerticalSpacing(8)

            self.title_edit = QtWidgets.QLineEdit()
            self.title_edit.setObjectName("titleEditor")
            self.title_edit.setAccessibleName("Book title")
            self.title_edit.setPlaceholderText("Title")
            self.title_edit.setMinimumHeight(editor_control_height)
            form.addRow("Title", self.title_edit)

            self.author_edit = QtWidgets.QLineEdit()
            self.author_edit.setObjectName("authorEditor")
            self.author_edit.setAccessibleName("Book author")
            self.author_edit.setPlaceholderText("Author")
            self.author_edit.setMinimumHeight(editor_control_height)
            form.addRow("Author", self.author_edit)

            self.language_edit = QtWidgets.QLineEdit()
            self.language_edit.setObjectName("languageEditor")
            self.language_edit.setAccessibleName("Book language")
            self.language_edit.setPlaceholderText("en")
            self.language_edit.setMinimumHeight(editor_control_height)
            self.language_edit.setMaximumWidth(180)
            form.addRow("Language", self.language_edit)
            for editor in (self.title_edit, self.author_edit, self.language_edit):
                label = form.labelForField(editor)
                if label is not None:
                    label.setMinimumHeight(editor_control_height)
            editor_layout.addLayout(form, stretch=2)

            cover_row = QtWidgets.QVBoxLayout()
            cover_row.setContentsMargins(0, 0, 0, 0)
            cover_row.setSpacing(4)
            cover_label = _make_label("Cover")
            cover_label.setObjectName("coverCaption")
            cover_label.setMinimumHeight(editor_line_height)
            cover_row.addWidget(cover_label)
            self.first_page_radio = QtWidgets.QRadioButton("First page")
            self.first_page_radio.setObjectName("firstPageCoverRadio")
            self.first_page_radio.setAccessibleName("Use first page as cover")
            self.first_page_radio.setMinimumHeight(editor_option_height)
            cover_row.addWidget(self.first_page_radio)
            self.custom_cover_radio = QtWidgets.QRadioButton("Custom JPG/PNG")
            self.custom_cover_radio.setObjectName("customCoverRadio")
            self.custom_cover_radio.setAccessibleName("Use custom image as cover")
            self.custom_cover_radio.setMinimumHeight(editor_option_height)
            cover_row.addWidget(self.custom_cover_radio)
            self.no_cover_radio = QtWidgets.QRadioButton("No cover")
            self.no_cover_radio.setObjectName("noCoverRadio")
            self.no_cover_radio.setAccessibleName("Do not include a cover")
            self.no_cover_radio.setMinimumHeight(editor_option_height)
            cover_row.addWidget(self.no_cover_radio)
            self.custom_cover_button = QtWidgets.QPushButton("Choose image…")
            self.custom_cover_button.setObjectName("customCoverButton")
            self.custom_cover_button.setAccessibleName("Choose custom cover image")
            self.custom_cover_button.setMinimumHeight(editor_control_height)
            cover_row.addWidget(self.custom_cover_button)
            editor_layout.addLayout(cover_row)

            self.cover_preview = QtWidgets.QLabel("Select a book to preview its cover")
            self.cover_preview.setObjectName("coverPreview")
            self.cover_preview.setAccessibleName("Selected cover preview")
            self.cover_preview.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            self.cover_preview.setMinimumHeight(106)
            self.cover_preview.setMaximumHeight(150)
            self.cover_preview.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)
            self.cover_preview.setScaledContents(False)
            editor_layout.addWidget(self.cover_preview, stretch=2)
            root.addWidget(self.selected_editor)

            action_row = QtWidgets.QHBoxLayout()
            self.start_button = QtWidgets.QPushButton("Start queue")
            self.start_button.setObjectName("startQueueButton")
            self.start_button.setAccessibleName("Start conversion queue")
            self.start_button.setDefault(True)
            self.start_button.clicked.connect(self._start_queue)
            action_row.addWidget(self.start_button)

            self.cancel_button = QtWidgets.QPushButton("Cancel")
            self.cancel_button.setObjectName("cancelQueueButton")
            self.cancel_button.setAccessibleName("Cancel conversion queue")
            self.cancel_button.clicked.connect(self._cancel_queue)
            action_row.addWidget(self.cancel_button)

            self.retry_button = QtWidgets.QPushButton("Retry failed")
            self.retry_button.setObjectName("retryFailedButton")
            self.retry_button.setAccessibleName("Retry failed books")
            self.retry_button.clicked.connect(self._retry_failed)
            action_row.addWidget(self.retry_button)

            self.remove_button = QtWidgets.QPushButton("Remove")
            self.remove_button.setObjectName("removeBookButton")
            self.remove_button.setAccessibleName("Remove selected book")
            self.remove_button.clicked.connect(self._remove_selected)
            action_row.addWidget(self.remove_button)
            action_row.addStretch(1)

            self.active_item_label = _make_label(" ", object_name="activeItemStatus")
            self.active_item_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight)
            action_row.addWidget(self.active_item_label, stretch=1)
            root.addLayout(action_row)

            self.progress_bar = QtWidgets.QProgressBar()
            self.progress_bar.setObjectName("queueProgress")
            self.progress_bar.setAccessibleName("Active book progress")
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(0)
            self.progress_bar.setTextVisible(True)
            root.addWidget(self.progress_bar)

            self.status_label = _make_label("Ready", object_name="queueStatus")
            self.status_label.setAccessibleName("Queue status")
            root.addWidget(self.status_label)

            self._connect_editor_signals()
            self.setStyleSheet(
                f"""
                QMainWindow, QWidget#workspace {{ background: {colors['window']}; color: {colors['foreground']}; }}
                QTableWidget, QListWidget, QLineEdit {{
                    background: {colors['surface']}; color: {colors['foreground']};
                    border: 1px solid {colors['border']}; border-radius: 6px;
                }}
                QGroupBox#selectedBookEditor {{
                    background: {colors['surface']}; color: {colors['foreground']};
                    border: 1px solid {colors['border']}; border-radius: 6px;
                    margin-top: {max(9, editor_line_height // 2 + 2)}px;
                }}
                QGroupBox#selectedBookEditor::title {{
                    subcontrol-origin: margin; subcontrol-position: top left;
                    left: 12px; padding: 0 6px;
                    background: {colors['surface']}; color: {colors['foreground']};
                }}
                QLineEdit {{ padding: 5px 8px; }}
                QFrame#dropZone {{
                    background: {colors['surface']}; color: {colors['foreground']};
                    border: 2px dashed {colors['accent']}; border-radius: 10px;
                }}
                QLabel#dropDetail, QLabel#windowSubtitle, QLabel#queueCount {{ color: {colors['secondary']}; }}
                QPushButton {{
                    background: {colors['surface']}; color: {colors['foreground']};
                    border: 1px solid {colors['border']}; border-radius: 6px; padding: 7px 13px;
                }}
                QPushButton:hover {{ border-color: {colors['accent']}; }}
                QPushButton#startQueueButton {{ background: {colors['accent']}; color: white; border: none; font-weight: 700; }}
                QPushButton#startQueueButton:hover {{ background: {colors['accent_hover']}; }}
                QHeaderView::section {{ background: {colors['alternate']}; color: {colors['foreground']}; padding: 6px; border: none; }}
                QTableWidget::item:selected {{ background: {colors['selection']}; color: {colors['selection_foreground']}; }}
                QListWidget#rejectedSources {{ background: {colors['warning_surface']}; color: {colors['warning_foreground']}; }}
                QProgressBar {{ border: 1px solid {colors['border']}; border-radius: 5px; text-align: center; }}
                QProgressBar::chunk {{ background: {colors['accent']}; border-radius: 4px; }}
                """
            )

        def _connect_editor_signals(self) -> None:
            self.title_edit.textChanged.connect(self._mark_editor_dirty)
            self.author_edit.textChanged.connect(self._mark_editor_dirty)
            self.language_edit.textChanged.connect(self._mark_editor_dirty)
            self.title_edit.editingFinished.connect(self._commit_metadata)
            self.author_edit.editingFinished.connect(self._commit_metadata)
            self.language_edit.editingFinished.connect(self._commit_metadata)
            self.first_page_radio.clicked.connect(
                lambda: self._choose_cover(CoverChoice.first_page())
            )
            self.custom_cover_radio.clicked.connect(self._choose_custom_cover)
            self.no_cover_radio.clicked.connect(
                lambda: self._choose_cover(CoverChoice.no_cover())
            )
            self.custom_cover_button.clicked.connect(self._choose_custom_cover_file)

        def _mark_editor_dirty(self) -> None:
            if not self._syncing:
                self._editor_dirty = True

        def _receive_snapshot(self, snapshot: QueueSnapshot) -> None:
            """Bridge facade callbacks to the window's owning Qt thread."""

            self.snapshot_received.emit(snapshot)

        def _render_snapshot(self, snapshot: object) -> None:
            if not isinstance(snapshot, QueueSnapshot) or self._closed:
                return
            self._snapshot = snapshot
            self._render_folder(snapshot)
            self._render_sources(snapshot)
            self._render_queue(snapshot)
            self._render_editor(snapshot)
            self._render_actions(snapshot)
            self._render_progress(snapshot)
            self._render_conflict(snapshot)

        def _render_folder(self, snapshot: QueueSnapshot) -> None:
            self.export_folder_label.setText(snapshot.export_folder or "No folder selected")
            self.export_folder_label.setToolTip(snapshot.export_folder or "")

        def _render_sources(self, snapshot: QueueSnapshot) -> None:
            self.queue_count_label.setText(
                f"{len(snapshot.items)} book" + ("" if len(snapshot.items) == 1 else "s")
            )
            self.drop_zone.set_compact(bool(snapshot.items))
            self.rejected_list.clear()
            for rejected in snapshot.rejected:
                self.rejected_list.addItem(f"{rejected.source_path}: {rejected.message}")
            has_rejections = bool(snapshot.rejected)
            self.rejected_list.setVisible(has_rejections)
            self.source_feedback.setVisible(has_rejections)
            if has_rejections:
                self.source_feedback.setText(
                    f"{len(snapshot.rejected)} source" + (" was" if len(snapshot.rejected) == 1 else "s were") + " not added."
                )
            else:
                self.source_feedback.clear()

        def _render_queue(self, snapshot: QueueSnapshot) -> None:
            selected_id = self.controller.selected_item_id
            if selected_id is None and snapshot.items:
                selected_id = snapshot.items[0].item_id
            self._refreshing_table = True
            self.queue_table.setUpdatesEnabled(False)
            try:
                self.queue_table.setRowCount(0)
                selected_row = -1
                for row, item in enumerate(snapshot.items):
                    self.queue_table.insertRow(row)
                    title = item.title.strip() or Path(item.source_path).stem or item.source_path
                    book_cell = QtWidgets.QTableWidgetItem(title)
                    book_cell.setToolTip(item.source_path)
                    book_cell.setData(QtCore.Qt.ItemDataRole.UserRole, item.item_id)
                    status_cell = QtWidgets.QTableWidgetItem(_status_text(item.status))
                    progress_cell = QtWidgets.QTableWidgetItem(_progress_text(item))
                    details = _details_text(item)
                    detail_cell = QtWidgets.QTableWidgetItem(details)
                    detail_cell.setToolTip(details)
                    self.queue_table.setItem(row, 0, book_cell)
                    self.queue_table.setItem(row, 1, status_cell)
                    self.queue_table.setItem(row, 2, progress_cell)
                    self.queue_table.setItem(row, 3, detail_cell)
                    self.queue_table.setRowHeight(row, 43 if not item.error else 59)
                    if item.item_id == selected_id:
                        selected_row = row
                if selected_row >= 0:
                    self.queue_table.selectRow(selected_row)
                visible_rows = min(4, len(snapshot.items))
                header_height = max(
                    self.queue_table.horizontalHeader().height(),
                    self.queue_table.horizontalHeader().sizeHint().height(),
                )
                rows_height = sum(
                    self.queue_table.rowHeight(row) for row in range(visible_rows)
                )
                frame_height = self.queue_table.frameWidth() * 2
                self.queue_table.setMinimumHeight(
                    max(70, header_height + rows_height + frame_height)
                )
            finally:
                self.queue_table.setUpdatesEnabled(True)
                self._refreshing_table = False

        def _render_editor(self, snapshot: QueueSnapshot) -> None:
            selected = self.controller.selected_item
            selected_id = None if selected is None else selected.item_id
            signature = _editor_signature(selected)
            if selected_id != self._editor_item_id or (
                not self._editor_dirty and signature != self._loaded_editor_signature
            ):
                self._load_editor(selected)
            elif (
                selected is not None
                and selected.cover.kind is not CoverChoiceKind.NONE
                and self._cover_preview_item_id is None
                and selected.status
                in {
                    QueueItemStatus.COMPLETED,
                    QueueItemStatus.FAILED,
                    QueueItemStatus.CANCELLED,
                    QueueItemStatus.SKIPPED,
                }
            ):
                self._request_cover_preview(selected)
            editable = selected is not None and not snapshot.editing_frozen
            self.selected_editor.setEnabled(editable)
            self.custom_cover_button.setEnabled(editable)

        def _load_editor(
            self,
            item: QueueItemView | None,
            *,
            request_preview: bool = True,
        ) -> None:
            self._syncing = True
            try:
                blocker_values = (
                    QtCore.QSignalBlocker(self.title_edit),
                    QtCore.QSignalBlocker(self.author_edit),
                    QtCore.QSignalBlocker(self.language_edit),
                    QtCore.QSignalBlocker(self.first_page_radio),
                    QtCore.QSignalBlocker(self.custom_cover_radio),
                    QtCore.QSignalBlocker(self.no_cover_radio),
                )
                del blocker_values
                self._editor_item_id = None if item is None else item.item_id
                self._editor_dirty = False
                self._loaded_editor_signature = _editor_signature(item)
                if item is None:
                    self.title_edit.clear()
                    self.author_edit.clear()
                    self.language_edit.setText("en")
                    self.first_page_radio.setChecked(False)
                    self.custom_cover_radio.setChecked(False)
                    self.no_cover_radio.setChecked(False)
                    self.cover_preview.setPixmap(QtGui.QPixmap())
                    self.cover_preview.setText("Select a book to preview its cover")
                    self._cover_preview_item_id = None
                    self._cover_preview_choice = None
                    self._cover_preview_attempt = None
                    return
                self.title_edit.setText(item.title)
                self.author_edit.setText(item.author)
                self.language_edit.setText(item.language)
                self.first_page_radio.setChecked(item.cover.kind is CoverChoiceKind.FIRST_PAGE)
                self.custom_cover_radio.setChecked(item.cover.kind is CoverChoiceKind.CUSTOM)
                self.no_cover_radio.setChecked(item.cover.kind is CoverChoiceKind.NONE)
                if request_preview:
                    self._request_cover_preview(item)
            finally:
                self._syncing = False

        def _render_actions(self, snapshot: QueueSnapshot) -> None:
            frozen = snapshot.editing_frozen
            closed = snapshot.state is QueueState.CLOSED
            has_items = bool(snapshot.items)
            has_pending = bool(snapshot.pending_items)
            self.drop_zone.setEnabled(not frozen and not closed)
            self.export_folder_button.setEnabled(not frozen and not closed)
            self.remove_button.setEnabled(
                not frozen and not closed and self.controller.selected_item is not None
            )
            self.start_button.setEnabled(
                not frozen
                and not closed
                and has_items
                and bool(snapshot.export_folder)
                and has_pending
            )
            self.cancel_button.setEnabled(snapshot.running and not closed)
            self.retry_button.setEnabled(
                not frozen and not closed and bool(snapshot.failed_items)
            )
            self.queue_table.setEnabled(not closed)

        def _render_progress(self, snapshot: QueueSnapshot) -> None:
            active = next(
                (item for item in snapshot.items if item.item_id == snapshot.active_item_id),
                None,
            )
            if active is not None:
                self.active_item_label.setText(Path(active.source_path).name)
            else:
                self.active_item_label.setText(" ")
            progress = None if active is None else active.progress
            if progress is not None and progress.total:
                percentage = round(progress.completed / progress.total * 100)
                self.progress_bar.setValue(percentage)
                self.progress_bar.setFormat(f"{progress.message or progress.stage} · %p%")
            else:
                self.progress_bar.setValue(0)
                self.progress_bar.setFormat("%p%")

            if self.controller.last_error:
                self.status_label.setText(f"Could not update queue: {self.controller.last_error}")
                return
            self.status_label.setText(_queue_status_text(snapshot))

        def _render_conflict(self, snapshot: QueueSnapshot) -> None:
            conflict = snapshot.conflict
            if snapshot.state is not QueueState.WAITING_CONFLICT or conflict is None:
                if self._conflict_dialog is not None:
                    self._conflict_dialog.dismiss_without_action()
                    self._conflict_dialog = None
                self._conflict_key = None
                return
            key = (conflict.item_id, conflict.operation_id)
            if self._conflict_dialog is not None and self._conflict_key == key:
                return
            if self._conflict_dialog is not None:
                self._conflict_dialog.dismiss_without_action()
            self._conflict_key = key
            dialog = ConflictDialog(conflict, self)
            self._conflict_dialog = dialog
            dialog.action_selected.connect(
                lambda action, item_id=conflict.item_id, operation_id=conflict.operation_id: self._resolve_conflict(
                    item_id, operation_id, action
                )
            )
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()

        def _on_table_selection_changed(self) -> None:
            if self._refreshing_table:
                return
            rows = self.queue_table.selectionModel().selectedRows()
            if not rows:
                return
            item = self.queue_table.item(rows[0].row(), 0)
            if item is None:
                return
            item_id = item.data(QtCore.Qt.ItemDataRole.UserRole)
            if isinstance(item_id, str):
                try:
                    self.controller.select_item(item_id)
                except (TypeError, ValueError):
                    return

        def _choose_sources(self) -> None:
            if self._snapshot.editing_frozen or self._closed:
                return
            paths, _selected_filter = QtWidgets.QFileDialog.getOpenFileNames(
                self,
                "Choose PDF files",
                "",
                "PDF files (*.pdf);;All files (*.*)",
            )
            if paths:
                self._on_sources_dropped(paths)

        def _on_sources_dropped(self, paths: object) -> None:
            if self._snapshot.editing_frozen or self._closed:
                return
            if not isinstance(paths, (list, tuple)):
                return
            try:
                self.controller.add_sources(tuple(str(path) for path in paths))
            except (TypeError, ValueError) as error:
                self.status_label.setText(str(error))

        def _choose_export_folder(self) -> None:
            if self._snapshot.editing_frozen or self._closed:
                return
            path = QtWidgets.QFileDialog.getExistingDirectory(
                self, "Choose export folder", ""
            )
            if not path:
                return
            try:
                self.controller.set_export_folder(path)
            except (TypeError, ValueError) as error:
                self.status_label.setText(str(error))

        def _commit_metadata(self) -> None:
            if self._syncing or self._editor_item_id is None or self._snapshot.editing_frozen:
                return
            title = self.title_edit.text()
            author = self.author_edit.text()
            language = self.language_edit.text()
            self.controller.update_item(
                self._editor_item_id,
                title=title,
                author=author,
                language=language,
            )
            selected = self.controller.selected_item
            if (
                selected is None
                or selected.item_id != self._editor_item_id
                or (selected.title, selected.author, selected.language)
                != (title, author, language)
            ):
                self._restore_editor()
                return
            self._editor_dirty = False
            self._loaded_editor_signature = _editor_signature(selected)

        def _choose_cover(self, cover: CoverChoice) -> None:
            if self._syncing or self._editor_item_id is None or self._snapshot.editing_frozen:
                return
            current = self.controller.selected_item
            if current is None or current.item_id != self._editor_item_id:
                self._restore_editor()
                return
            if current.cover == cover:
                return
            self.controller.update_item(self._editor_item_id, cover=cover)
            item = self.controller.selected_item
            if item is None or item.item_id != self._editor_item_id or item.cover != cover:
                self._restore_editor()
                return
            self._cover_preview_item_id = None
            self._request_cover_preview(item)

        def _choose_custom_cover(self) -> None:
            self._choose_custom_cover_file()

        def _choose_custom_cover_file(self) -> None:
            if self._syncing or self._editor_item_id is None or self._snapshot.editing_frozen:
                return
            path, _selected_filter = QtWidgets.QFileDialog.getOpenFileName(
                self,
                "Choose a custom cover image",
                "",
                "Images (*.jpg *.jpeg *.png)",
            )
            if not path:
                self._restore_editor()
                return
            try:
                data = Path(path).read_bytes()
            except OSError as error:
                self._restore_editor(f"Could not read cover image: {error}")
                return
            suffix = Path(path).suffix.casefold()
            if suffix == ".png":
                mime_type = "image/png"
            elif suffix in {".jpg", ".jpeg"}:
                mime_type = "image/jpeg"
            else:
                self._restore_editor("Choose a JPG or PNG cover image.")
                return
            try:
                custom_cover = CoverChoice.custom(data, mime_type)
                self.controller.update_item(
                    self._editor_item_id,
                    cover=custom_cover,
                )
            except (TypeError, ValueError) as error:
                self._restore_editor(str(error))
                return
            item = self.controller.selected_item
            if item is None or item.item_id != self._editor_item_id or item.cover != custom_cover:
                self._restore_editor()
                return
            self.custom_cover_radio.setChecked(True)
            self._cover_preview_item_id = None
            self._request_cover_preview(item)

        def _restore_editor(self, message: str | None = None) -> None:
            """Restore controls after a cancelled or rejected editor action."""

            selected = self.controller.selected_item
            preview_needed = selected is not None and selected.item_id != self._editor_item_id
            error = message or self.controller.last_error
            self._load_editor(selected, request_preview=preview_needed)
            if message:
                self.status_label.setText(message)
            elif error:
                self.status_label.setText(f"Could not update queue: {error}")

        def _request_cover_preview(self, item: QueueItemView) -> None:
            """Ask the facade for exactly one selected cover preview."""

            attempt = (item.item_id, item.cover, item.status)
            if item.cover.kind is CoverChoiceKind.NONE:
                self.cover_preview.setPixmap(QtGui.QPixmap())
                self.cover_preview.setText("No cover selected")
                self._cover_preview_item_id = item.item_id
                self._cover_preview_choice = item.cover
                self._cover_preview_attempt = attempt
                return
            if (
                self._cover_preview_item_id == item.item_id
                and self._cover_preview_choice == item.cover
            ) or self._cover_preview_attempt == attempt:
                return
            self._cover_preview_attempt = attempt
            try:
                preview = self.controller.preview_cover(item.item_id)
            except Exception as error:  # noqa: BLE001 - a preview is non-critical UI work
                self.cover_preview.setPixmap(QtGui.QPixmap())
                self.cover_preview.setText(f"Cover preview unavailable: {error}")
                self._cover_preview_item_id = None
                self._cover_preview_choice = None
                return
            self._display_cover_preview(preview)
            self._cover_preview_item_id = item.item_id
            self._cover_preview_choice = item.cover

        def _display_cover_preview(self, preview: CoverPreview) -> None:
            image = QtGui.QImage.fromData(preview.data)
            if image.isNull():
                self.cover_preview.setPixmap(QtGui.QPixmap())
                self.cover_preview.setText("Cover preview unavailable")
                return
            pixmap = QtGui.QPixmap.fromImage(image)
            available = self.cover_preview.size()
            if available.width() > 0 and available.height() > 0:
                pixmap = pixmap.scaled(
                    available,
                    QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                    QtCore.Qt.TransformationMode.SmoothTransformation,
                )
            self.cover_preview.setText("")
            self.cover_preview.setPixmap(pixmap)

        def _start_queue(self) -> None:
            try:
                self.controller.start()
            except (TypeError, ValueError, RuntimeError) as error:
                self.status_label.setText(str(error))

        def _cancel_queue(self) -> None:
            try:
                self.controller.cancel()
            except (TypeError, ValueError, RuntimeError) as error:
                self.status_label.setText(str(error))

        def _retry_failed(self) -> None:
            try:
                self.controller.retry_failed()
            except (TypeError, ValueError, RuntimeError) as error:
                self.status_label.setText(str(error))

        def _remove_selected(self) -> None:
            try:
                self.controller.remove_item()
            except (TypeError, ValueError, RuntimeError) as error:
                self.status_label.setText(str(error))

        def _resolve_conflict(
            self,
            item_id: str,
            operation_id: str,
            action: ConflictAction,
        ) -> None:
            try:
                self.controller.resolve_conflict(item_id, operation_id, action)
            except (TypeError, ValueError, RuntimeError) as error:
                self.status_label.setText(str(error))
            finally:
                self._conflict_dialog = None

        def closeEvent(self, event: Any) -> None:
            if self._closed:
                event.accept()
                return
            self._closed = True
            try:
                if self._conflict_dialog is not None:
                    self._conflict_dialog.close()
                    self._conflict_dialog = None
                self.controller.close(wait=True)
            finally:
                unsubscribe = getattr(self, "_unsubscribe", None)
                if callable(unsubscribe):
                    unsubscribe()
                event.accept()


    def _status_text(status: QueueItemStatus) -> str:
        return {
            QueueItemStatus.PENDING: "Pending",
            QueueItemStatus.READING_METADATA: "Reading metadata",
            QueueItemStatus.READY: "Ready",
            QueueItemStatus.RUNNING: "Converting",
            QueueItemStatus.WAITING_CONFLICT: "Needs decision",
            QueueItemStatus.COMPLETED: "Completed",
            QueueItemStatus.FAILED: "Failed",
            QueueItemStatus.CANCELLED: "Cancelled",
            QueueItemStatus.SKIPPED: "Skipped",
        }[status]


    def _progress_text(item: QueueItemView) -> str:
        if item.progress is None:
            return "—"
        if item.progress.total:
            return f"{item.progress.completed}/{item.progress.total}"
        return item.progress.stage.title()


    def _details_text(item: QueueItemView) -> str:
        if item.error is not None:
            guidance = f" {item.error.guidance}" if item.error.guidance else ""
            return f"{item.error.message}{guidance}"
        if item.output_path:
            return item.output_path
        if item.progress is not None and item.progress.message:
            return item.progress.message
        return item.source_path


    def _editor_signature(item: QueueItemView | None) -> tuple[str, str, str, CoverChoice] | None:
        if item is None:
            return None
        return item.title, item.author, item.language, item.cover


    def _queue_status_text(snapshot: QueueSnapshot) -> str:
        if snapshot.state is QueueState.IDLE:
            return "Ready — choose an export folder and add PDF files."
        if snapshot.state is QueueState.READING_METADATA:
            return "Reading book metadata…"
        if snapshot.state is QueueState.RUNNING:
            return "Converting books sequentially…"
        if snapshot.state is QueueState.WAITING_CONFLICT:
            return "Conversion paused — choose how to handle the existing EPUB."
        if snapshot.state is QueueState.CANCELLING:
            return "Cancelling safely…"
        if snapshot.state is QueueState.COMPLETED:
            failed = len(snapshot.failed_items)
            return "Queue complete." if not failed else f"Queue complete — {failed} book(s) failed."
        return "Queue closed."


else:

    class DropZone:  # type: ignore[no-redef]
        """Import-safe placeholder when PySide6 is unavailable."""

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            require_qt()


    class ConflictDialog:  # type: ignore[no-redef]
        """Import-safe placeholder when PySide6 is unavailable."""

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            require_qt()


    class MainWindow:  # type: ignore[no-redef]
        """Import-safe placeholder when PySide6 is unavailable."""

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            require_qt()


def create_main_window(controller: MainWindowController, parent: Any = None) -> Any:
    """Create the queue window, raising a clear error when Qt is unavailable."""

    require_qt()
    return MainWindow(controller, parent)


__all__ = ["ConflictDialog", "DropZone", "MainWindow", "create_main_window"]
