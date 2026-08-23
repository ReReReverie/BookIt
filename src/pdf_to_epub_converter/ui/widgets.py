"""PySide6 widgets for the offline PDF-to-EPUB desktop workflow."""

from __future__ import annotations

from typing import Any

from .controller import MainWindowController
from .models import (
    AutosaveState,
    ChapterView,
    Classification,
    ErrorAction,
    MetadataForm,
    PageReviewItem,
    ProgressView,
    UiScreen,
    UiState,
)
from .qt_compat import QT_AVAILABLE, QtCore, QtGui, QtWidgets, require_qt

if QT_AVAILABLE:

    _MISSING_THUMBNAIL = object()

    def _theme_colors() -> dict[str, str]:
        """Return the warm editorial palette for the active Qt theme.

        The application can inherit either a light or dark Windows palette.  The
        UI still owns the semantic colors so that paper surfaces, warnings, and
        disabled controls keep their contrast when the platform palette changes.
        """

        application = QtWidgets.QApplication.instance()
        palette = application.palette() if application is not None else QtGui.QPalette()
        window = palette.color(QtGui.QPalette.ColorGroup.Active, QtGui.QPalette.ColorRole.Window)
        base = palette.color(QtGui.QPalette.ColorGroup.Active, QtGui.QPalette.ColorRole.Base)
        is_dark = window.lightness() < 128 or base.lightness() < 128
        if is_dark:
            return {
                "window": "#171915",
                "surface": "#252822",
                "alternate": "#2d312a",
                "foreground": "#f1ede5",
                "secondary": "#bbc0b6",
                "border": "#4a4e45",
                "header_surface": "#353a31",
                "selection": "#657565",
                "selection_foreground": "#fffdf8",
                "accent": "#d18a70",
                "accent_hover": "#e0a18a",
                "sage": "#9eaf9d",
                "disabled_surface": "#30332f",
                "disabled_foreground": "#a2a79d",
                "warning_surface": "#403625",
                "warning_foreground": "#f1cc82",
                "error_surface": "#402827",
                "error_border": "#b96e62",
                "error_foreground": "#ffd1c8",
            }
        return {
            "window": "#f4f0e8",
            "surface": "#fffdf9",
            "alternate": "#f8f4ec",
            "foreground": "#272924",
            "secondary": "#687067",
            "border": "#ddd7cd",
            "header_surface": "#eee7dc",
            "selection": "#e6d6c5",
            "selection_foreground": "#3f3128",
            "accent": "#b7654a",
            "accent_hover": "#9f4e3a",
            "sage": "#718175",
            "disabled_surface": "#ebe7df",
            "disabled_foreground": "#5e625c",
            "warning_surface": "#fff4dc",
            "warning_foreground": "#775317",
            "error_surface": "#fff0ed",
            "error_border": "#d9a59a",
            "error_foreground": "#8b3d31",
        }

    def _set_item_palette(widget: Any, colors: dict[str, str]) -> None:
        """Pin item and disabled roles so platform palettes cannot erase cell text."""

        palette = widget.palette()
        active_groups = (
            QtGui.QPalette.ColorGroup.Active,
            QtGui.QPalette.ColorGroup.Inactive,
        )
        for group in active_groups:
            palette.setColor(group, QtGui.QPalette.ColorRole.Base, colors["surface"])
            palette.setColor(group, QtGui.QPalette.ColorRole.AlternateBase, colors["alternate"])
            palette.setColor(group, QtGui.QPalette.ColorRole.Text, colors["foreground"])
            palette.setColor(group, QtGui.QPalette.ColorRole.WindowText, colors["foreground"])
            palette.setColor(group, QtGui.QPalette.ColorRole.Highlight, colors["selection"])
            palette.setColor(
                group,
                QtGui.QPalette.ColorRole.HighlightedText,
                colors["selection_foreground"],
            )
        palette.setColor(
            QtGui.QPalette.ColorGroup.Disabled,
            QtGui.QPalette.ColorRole.Base,
            colors["disabled_surface"],
        )
        palette.setColor(
            QtGui.QPalette.ColorGroup.Disabled,
            QtGui.QPalette.ColorRole.AlternateBase,
            colors["disabled_surface"],
        )
        palette.setColor(
            QtGui.QPalette.ColorGroup.Disabled,
            QtGui.QPalette.ColorRole.Text,
            colors["disabled_foreground"],
        )
        palette.setColor(
            QtGui.QPalette.ColorGroup.Disabled,
            QtGui.QPalette.ColorRole.WindowText,
            colors["disabled_foreground"],
        )
        palette.setColor(
            QtGui.QPalette.ColorGroup.Disabled,
            QtGui.QPalette.ColorRole.Highlight,
            colors["selection"],
        )
        palette.setColor(
            QtGui.QPalette.ColorGroup.Disabled,
            QtGui.QPalette.ColorRole.HighlightedText,
            colors["selection_foreground"],
        )
        widget.setPalette(palette)

    def _set_header_palette(header: Any, colors: dict[str, str]) -> None:
        """Give table/tree headers their own readable background and text roles."""

        palette = header.palette()
        for group in (
            QtGui.QPalette.ColorGroup.Active,
            QtGui.QPalette.ColorGroup.Inactive,
        ):
            palette.setColor(group, QtGui.QPalette.ColorRole.Button, colors["header_surface"])
            palette.setColor(group, QtGui.QPalette.ColorRole.ButtonText, colors["foreground"])
            palette.setColor(group, QtGui.QPalette.ColorRole.WindowText, colors["foreground"])
            palette.setColor(group, QtGui.QPalette.ColorRole.Text, colors["foreground"])
        palette.setColor(
            QtGui.QPalette.ColorGroup.Disabled,
            QtGui.QPalette.ColorRole.Button,
            colors["disabled_surface"],
        )
        palette.setColor(
            QtGui.QPalette.ColorGroup.Disabled,
            QtGui.QPalette.ColorRole.ButtonText,
            colors["disabled_foreground"],
        )
        header.setPalette(palette)

    def _clear_layout(layout: Any) -> None:
        """Remove all child widgets from a layout and release their parents."""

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
        """Keyboard-accessible PDF drop target with a file-picker fallback."""

        files_dropped = QtCore.Signal(object)
        choose_requested = QtCore.Signal()

        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self.setAcceptDrops(True)
            self.setProperty("dragActive", False)
            self.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)
            self.setObjectName("dropZone")
            self.setMinimumHeight(248)

            layout = QtWidgets.QVBoxLayout(self)
            layout.setContentsMargins(40, 34, 40, 34)
            layout.setSpacing(11)
            layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

            kicker = _make_label("PRIVATE · OFFLINE", object_name="dropKicker")
            kicker.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(kicker)

            icon_label = QtWidgets.QLabel("PDF")
            icon_label.setObjectName("dropIcon")
            icon_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(icon_label)

            self.title_label = _make_label("Drop one PDF here")
            self.title_label.setObjectName("dropTitle")
            self.title_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(self.title_label)

            self.detail_label = _make_label(
                "Drop one file or browse your computer to begin.",
                object_name="dropDetail",
            )
            self.detail_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(self.detail_label)

            choose_button = QtWidgets.QPushButton("Choose PDF…")
            choose_button.setObjectName("primaryButton")
            choose_button.setAccessibleName("Choose a PDF file")
            choose_button.setToolTip("Open a PDF from this computer (Ctrl+O)")
            choose_button.clicked.connect(self.choose_requested.emit)
            layout.addWidget(choose_button, alignment=QtCore.Qt.AlignmentFlag.AlignCenter)

        def _set_drag_active(self, active: bool) -> None:
            self.setProperty("dragActive", active)
            style = self.style()
            style.unpolish(self)
            style.polish(self)
            self.update()

        def dragEnterEvent(self, event: Any) -> None:
            mime_data = event.mimeData()
            if mime_data.hasUrls():
                self._set_drag_active(True)
                event.acceptProposedAction()
            else:
                event.ignore()

        def dragMoveEvent(self, event: Any) -> None:
            if event.mimeData().hasUrls():
                self._set_drag_active(True)
                event.acceptProposedAction()
            else:
                event.ignore()

        def dragLeaveEvent(self, event: Any) -> None:
            self._set_drag_active(False)
            event.accept()

        def dropEvent(self, event: Any) -> None:
            paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
            self._set_drag_active(False)
            event.acceptProposedAction()
            self.files_dropped.emit(paths)

    class ImportPage(QtWidgets.QWidget):  # type: ignore[misc]
        """Empty and loading state for the one-project import workflow."""

        import_requested = QtCore.Signal(str)
        drop_requested = QtCore.Signal(object)

        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            layout = QtWidgets.QVBoxLayout(self)
            layout.setContentsMargins(26, 24, 26, 24)
            layout.setSpacing(10)

            eyebrow = _make_label("STEP 01  /  IMPORT", object_name="sectionEyebrow")
            layout.addWidget(eyebrow)
            heading = _make_label("Open a PDF", object_name="pageHeading")
            layout.addWidget(heading)
            self.source_label = _make_label(
                "Nothing is open yet. Your source stays on this computer.",
                object_name="pageIntro",
            )
            layout.addWidget(self.source_label)

            self.drop_zone = DropZone(self)
            self.drop_zone.files_dropped.connect(self._files_dropped)
            self.drop_zone.choose_requested.connect(self.choose_file)
            layout.addWidget(self.drop_zone)
            layout.addStretch(1)

        def choose_file(self) -> None:
            path, _filter = QtWidgets.QFileDialog.getOpenFileName(
                self,
                "Choose a PDF",
                "",
                "PDF files (*.pdf);;All files (*.*)",
            )
            if path:
                self.import_requested.emit(path)

        def _files_dropped(self, paths: object) -> None:
            if isinstance(paths, (tuple, list)):
                self.drop_requested.emit(tuple(path for path in paths if isinstance(path, str)))

        def refresh(self, state: UiState) -> None:
            if state.busy and state.operation is not None:
                self.source_label.setText(f"{state.operation.value.title()} is running…")
            elif state.project is not None:
                self.source_label.setText(f"Active source: {state.project.source_path}")
            else:
                self.source_label.setText("Nothing is open. Your PDF stays on this computer.")

    class MetadataEditor(QtWidgets.QGroupBox):  # type: ignore[misc]
        """Form controls for title, author, language, and cover page."""

        metadata_changed = QtCore.Signal(object)

        def __init__(self, parent: Any = None) -> None:
            super().__init__("Book metadata", parent)
            self.setObjectName("metadataCard")
            form = QtWidgets.QFormLayout(self)
            form.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
            form.setContentsMargins(18, 25, 18, 18)
            form.setHorizontalSpacing(18)
            form.setVerticalSpacing(11)

            self.title_edit = QtWidgets.QLineEdit()
            self.title_edit.setPlaceholderText("Book title")
            self.title_edit.setAccessibleName("Book title")
            self.title_edit.setToolTip("The title displayed in the EPUB library")
            form.addRow("Title", self.title_edit)

            self.author_edit = QtWidgets.QLineEdit()
            self.author_edit.setPlaceholderText("Author name")
            self.author_edit.setAccessibleName("Book author")
            self.author_edit.setToolTip("Enter the primary author")
            form.addRow("Author", self.author_edit)

            self.language_edit = QtWidgets.QLineEdit("en")
            self.language_edit.setPlaceholderText("en")
            self.language_edit.setAccessibleName("Book language")
            self.language_edit.setToolTip("BCP 47 language tag, for example en or en-GB")
            form.addRow("Language", self.language_edit)

            self.cover_page_combo = QtWidgets.QComboBox()
            self.cover_page_combo.setAccessibleName("Cover page")
            self.cover_page_combo.setToolTip("Select an image page to use as the EPUB cover")
            form.addRow("Cover page", self.cover_page_combo)

            self.title_edit.editingFinished.connect(self._emit_current)
            self.author_edit.editingFinished.connect(self._emit_current)
            self.language_edit.editingFinished.connect(self._emit_current)
            self.cover_page_combo.currentIndexChanged.connect(self._emit_current)

        def set_form(self, metadata: MetadataForm, page_count: int) -> None:
            """Render a form snapshot without triggering edit callbacks."""

            widgets = (self.title_edit, self.author_edit, self.language_edit, self.cover_page_combo)
            for widget in widgets:
                widget.blockSignals(True)
            try:
                self.title_edit.setText(metadata.title)
                self.author_edit.setText(metadata.author)
                self.language_edit.setText(metadata.language)
                self.cover_page_combo.clear()
                self.cover_page_combo.addItem("No cover", None)
                for page_index in range(page_count):
                    self.cover_page_combo.addItem(f"Page {page_index + 1}", page_index)
                index = self.cover_page_combo.findData(metadata.cover_page_index)
                self.cover_page_combo.setCurrentIndex(max(0, index))
            finally:
                for widget in widgets:
                    widget.blockSignals(False)

        def _emit_current(self, *_args: object) -> None:
            cover_page_index = self.cover_page_combo.currentData()
            if not isinstance(cover_page_index, int):
                cover_page_index = None
            self.metadata_changed.emit(
                MetadataForm(
                    title=self.title_edit.text(),
                    author=self.author_edit.text(),
                    language=self.language_edit.text(),
                    cover_page_index=cover_page_index,
                )
            )

    class PageReviewRow(QtWidgets.QFrame):  # type: ignore[misc]
        """Compact page row with thumbnail, classification, and warnings."""

        classification_changed = QtCore.Signal(object)

        def __init__(
            self,
            page: PageReviewItem,
            parent: Any = None,
            *,
            thumbnail_cache: dict[bytes, Any] | None = None,
        ) -> None:
            super().__init__(parent)
            self.page_index = page.page_index
            self.setObjectName("pageReviewRow")
            layout = QtWidgets.QHBoxLayout(self)
            layout.setContentsMargins(12, 10, 12, 10)
            layout.setSpacing(14)

            thumbnail_label = QtWidgets.QLabel()
            thumbnail_label.setFixedSize(82, 104)
            thumbnail_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            thumbnail_label.setObjectName("thumbnail")
            if page.thumbnail is not None:
                data = page.thumbnail.data
                cached_pixmap = None
                if thumbnail_cache is not None:
                    cached_pixmap = thumbnail_cache.get(data, _MISSING_THUMBNAIL)
                if cached_pixmap is _MISSING_THUMBNAIL or cached_pixmap is None:
                    pixmap = QtGui.QPixmap()
                    if pixmap.loadFromData(data):
                        cached_pixmap = pixmap.scaled(
                            thumbnail_label.size(),
                            QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                            QtCore.Qt.TransformationMode.SmoothTransformation,
                        )
                    else:
                        cached_pixmap = None
                    if thumbnail_cache is not None:
                        thumbnail_cache[data] = cached_pixmap
                if cached_pixmap is not None:
                    thumbnail_label.setPixmap(cached_pixmap)
                else:
                    thumbnail_label.setText("Preview\nunavailable")
            else:
                thumbnail_label.setText("No preview")
            layout.addWidget(thumbnail_label)

            details_layout = QtWidgets.QVBoxLayout()
            details_layout.setSpacing(4)
            page_label = _make_label(f"Page {page.page_index + 1}")
            page_label.setObjectName("rowTitle")
            details_layout.addWidget(page_label)

            description = (
                f"{page.text_character_count:,} text characters"
                if page.has_text_layer
                else "No text layer detected"
            )
            details_layout.addWidget(_make_label(description, object_name="secondaryText"))
            details_layout.addWidget(
                _make_label(
                    f"Detected: {page.detected_classification.display_name}",
                    object_name="secondaryText",
                )
            )
            if page.text_preview:
                preview = page.text_preview.replace("\n", " ").strip()
                details_layout.addWidget(_make_label(preview[:180], object_name="secondaryText"))
            if page.warnings:
                warning_text = " ".join(f"⚠ {warning.message}" for warning in page.warnings)
                warning_label = _make_label(warning_text, object_name="warningText")
                details_layout.addWidget(warning_label)
            layout.addLayout(details_layout, stretch=1)

            classification_layout = QtWidgets.QVBoxLayout()
            classification_layout.setSpacing(6)
            classification_layout.addWidget(_make_label("CONVERT AS", object_name="fieldCaption"))
            classification_combo = QtWidgets.QComboBox()
            classification_combo.setObjectName("classificationControl")
            classification_combo.setAccessibleName(f"Classification for page {page.page_index + 1}")
            classification_combo.setToolTip("Choose how this page should be converted")
            for classification in Classification:
                classification_combo.addItem(classification.display_name, classification.value)
            selected_index = classification_combo.findData(page.selected_classification.value)
            classification_combo.setCurrentIndex(max(0, selected_index))
            classification_combo.currentIndexChanged.connect(
                lambda _index: self.classification_changed.emit(
                    (self.page_index, classification_combo.currentData())
                )
            )
            classification_layout.addWidget(classification_combo)
            layout.addLayout(classification_layout)

    class ReviewPage(QtWidgets.QWidget):  # type: ignore[misc]
        """Metadata and page classification workspace."""

        metadata_changed = QtCore.Signal(object)
        classification_changed = QtCore.Signal(object)
        chapters_requested = QtCore.Signal()
        preview_requested = QtCore.Signal()

        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self._rendered_metadata: MetadataForm | None = None
            self._rendered_page_count: int | None = None
            self._rendered_pages: tuple[PageReviewItem, ...] | None = None
            self._thumbnail_cache: dict[bytes, Any] = {}
            layout = QtWidgets.QVBoxLayout(self)
            layout.setContentsMargins(26, 24, 26, 24)
            layout.setSpacing(10)

            layout.addWidget(_make_label("STEP 02  /  REVIEW", object_name="sectionEyebrow"))
            heading = _make_label("Review the book", object_name="pageHeading")
            layout.addWidget(heading)
            layout.addWidget(
                _make_label(
                    "Tune metadata and page modes before shaping the table of contents. "
                    "Pages without text are called out explicitly.",
                    object_name="pageIntro",
                )
            )
            self.summary_label = _make_label("No pages analyzed yet", object_name="summaryText")
            layout.addWidget(self.summary_label)

            self.metadata_editor = MetadataEditor(self)
            self.metadata_editor.metadata_changed.connect(self.metadata_changed.emit)
            layout.addWidget(self.metadata_editor)

            splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
            self.page_list = QtWidgets.QListWidget()
            self.page_list.setObjectName("pageList")
            self.page_list.setSpacing(5)
            self.page_list.setAlternatingRowColors(True)
            self.page_list.setAccessibleName("Analyzed page list")
            splitter.addWidget(self.page_list)

            self.next_step_card = QtWidgets.QFrame()
            self.next_step_card.setObjectName("nextStepCard")
            self.next_step_card.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)
            next_step_layout = QtWidgets.QVBoxLayout(self.next_step_card)
            next_step_layout.setContentsMargins(16, 18, 16, 16)
            next_step_layout.setSpacing(9)
            next_step_layout.addWidget(_make_label("NEXT STEP", object_name="fieldCaption"))
            next_step_layout.addWidget(
                _make_label("Build chapters", object_name="nextStepTitle")
            )
            next_step_layout.addWidget(
                _make_label(
                    "Turn reviewed pages into a clear reading order.",
                    object_name="secondaryText",
                )
            )
            self.next_step_summary = _make_label(
                "No warnings outstanding. Ready to build chapters.",
                object_name="nextStepSummary",
            )
            next_step_layout.addWidget(self.next_step_summary)
            next_step_layout.addStretch(1)
            self.chapters_button = QtWidgets.QPushButton("Build chapters")
            self.chapters_button.setObjectName("primaryButton")
            self.chapters_button.setAccessibleName("Build chapters")
            self.chapters_button.setToolTip("Open the chapter editor")
            self.chapters_button.clicked.connect(self.chapters_requested.emit)
            next_step_layout.addWidget(self.chapters_button)
            splitter.addWidget(self.next_step_card)
            splitter.setStretchFactor(0, 3)
            splitter.setStretchFactor(1, 1)
            splitter.setCollapsible(0, False)
            splitter.setCollapsible(1, False)
            layout.addWidget(splitter, stretch=1)

            actions = QtWidgets.QHBoxLayout()
            actions.addStretch(1)
            preview_button = QtWidgets.QPushButton("Preview export")
            preview_button.setObjectName("primaryButton")
            preview_button.setToolTip("Review the EPUB structure and choose an output path")
            preview_button.clicked.connect(self.preview_requested.emit)
            actions.addWidget(preview_button)
            layout.addLayout(actions)

        def refresh(self, state: UiState) -> None:
            page_count = len(state.pages)
            if (
                self._rendered_metadata is not state.metadata
                and self._rendered_metadata != state.metadata
            ) or self._rendered_page_count != page_count:
                self.metadata_editor.set_form(state.metadata, page_count)
                self._rendered_metadata = state.metadata
                self._rendered_page_count = page_count

            warning_count = len(state.warnings)
            summary = f"{page_count:,} pages analyzed"
            if warning_count:
                summary += f"  ·  {warning_count} warning{'s' if warning_count != 1 else ''} to review"
            else:
                summary += "  ·  No warnings"
            if self.summary_label.text() != summary:
                self.summary_label.setText(summary)
            next_step_summary = (
                f"{warning_count} warning{'s' if warning_count != 1 else ''} noted above. "
                "Review inline details before continuing."
                if warning_count
                else "No warnings outstanding. Ready to build chapters."
            )
            if self.next_step_summary.text() != next_step_summary:
                self.next_step_summary.setText(next_step_summary)

            if self._rendered_pages is not state.pages and self._rendered_pages != state.pages:
                selected_page = self.page_list.currentRow()
                self.page_list.setUpdatesEnabled(False)
                signals_blocked = self.page_list.blockSignals(True)
                try:
                    self.page_list.clear()
                    for page in state.pages:
                        row = PageReviewRow(page, thumbnail_cache=self._thumbnail_cache)
                        row.classification_changed.connect(self.classification_changed.emit)
                        item = QtWidgets.QListWidgetItem()
                        item.setSizeHint(row.sizeHint())
                        self.page_list.addItem(item)
                        self.page_list.setItemWidget(item, row)
                    if 0 <= selected_page < self.page_list.count():
                        self.page_list.setCurrentRow(selected_page)
                finally:
                    self.page_list.blockSignals(signals_blocked)
                    self.page_list.setUpdatesEnabled(True)
                self._rendered_pages = state.pages

    class ChapterPage(QtWidgets.QWidget):  # type: ignore[misc]
        """Chapter add/remove/rename/reorder and start assignment editor."""

        chapter_add_requested = QtCore.Signal(object)
        chapter_remove_requested = QtCore.Signal(str)
        chapter_rename_requested = QtCore.Signal(object)
        chapter_reorder_requested = QtCore.Signal(object)
        chapter_start_requested = QtCore.Signal(object)
        chapter_update_requested = QtCore.Signal(object)

        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self._updating_table = False
            self._page_count = 0
            self._chapters: tuple[ChapterView, ...] = ()
            layout = QtWidgets.QVBoxLayout(self)
            layout.setContentsMargins(26, 24, 26, 24)
            layout.setSpacing(10)

            layout.addWidget(_make_label("STEP 03  /  CHAPTERS", object_name="sectionEyebrow"))
            layout.addWidget(_make_label("Shape the reading order", object_name="pageHeading"))
            layout.addWidget(
                _make_label(
                    "Create an ordered table of contents. Reader-friendly page numbers are shown "
                    "here even though the export model stays zero-based.",
                    object_name="pageIntro",
                )
            )

            self.table = QtWidgets.QTableWidget(0, 4)
            self.table.setObjectName("chapterTable")
            self.table.setHorizontalHeaderLabels(
                ["Chapter title", "Start page", "End page", "Level"]
            )
            self.table.horizontalHeader().setStretchLastSection(False)
            self.table.horizontalHeader().setSectionResizeMode(
                0, QtWidgets.QHeaderView.ResizeMode.Stretch
            )
            for column in (1, 2, 3):
                self.table.horizontalHeader().setSectionResizeMode(
                    column, QtWidgets.QHeaderView.ResizeMode.ResizeToContents
                )
            self.table.setSelectionBehavior(
                QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows
            )
            self.table.setAlternatingRowColors(True)
            self.table.setAccessibleName("Chapter editor table")
            self.table.setToolTip(
                "Edit chapter title, start page, end page, and level; use the arrows to reorder"
            )
            self.table.itemChanged.connect(self._item_changed)
            layout.addWidget(self.table, stretch=1)

            controls = QtWidgets.QHBoxLayout()
            controls.setSpacing(8)
            controls.setObjectName("chapterToolbar")
            add_button = QtWidgets.QPushButton("Add chapter")
            add_button.setObjectName("primaryButton")
            add_button.setToolTip("Add a new chapter covering the selected page range")
            add_button.clicked.connect(self._add_chapter)
            controls.addWidget(add_button)
            remove_button = QtWidgets.QPushButton("Remove")
            remove_button.setObjectName("secondaryButton")
            remove_button.setToolTip("Remove the selected chapter")
            remove_button.clicked.connect(self._remove_chapter)
            controls.addWidget(remove_button)
            controls.addStretch(1)
            up_button = QtWidgets.QPushButton("Move up")
            up_button.setObjectName("secondaryButton")
            up_button.setToolTip("Move the selected chapter earlier in the table of contents")
            up_button.clicked.connect(lambda: self._move_selected(-1))
            controls.addWidget(up_button)
            down_button = QtWidgets.QPushButton("Move down")
            down_button.setObjectName("secondaryButton")
            down_button.setToolTip("Move the selected chapter later in the table of contents")
            down_button.clicked.connect(lambda: self._move_selected(1))
            controls.addWidget(down_button)
            layout.addLayout(controls)

        def refresh(self, state: UiState) -> None:
            page_count = len(state.pages)
            if (
                self._page_count == page_count
                and (
                    self._chapters is state.chapters
                    or self._chapters == state.chapters
                )
            ):
                return

            selected_row = self._selected_row()
            selected_chapter_id = self._chapter_id_at(selected_row)
            self._page_count = page_count
            self._chapters = state.chapters
            self._updating_table = True
            self.table.setUpdatesEnabled(False)
            signals_blocked = self.table.blockSignals(True)
            try:
                self.table.setRowCount(0)
                for row_index, chapter in enumerate(state.chapters):
                    self.table.insertRow(row_index)
                    title_item = QtWidgets.QTableWidgetItem(chapter.title)
                    title_item.setData(QtCore.Qt.ItemDataRole.UserRole, chapter.chapter_id)
                    self.table.setItem(row_index, 0, title_item)

                    start_item = QtWidgets.QTableWidgetItem(str(chapter.start_page_index + 1))
                    start_item.setData(QtCore.Qt.ItemDataRole.UserRole, chapter.chapter_id)
                    self.table.setItem(row_index, 1, start_item)

                    end_item = QtWidgets.QTableWidgetItem(str(chapter.end_page_index + 1))
                    end_item.setData(QtCore.Qt.ItemDataRole.UserRole, chapter.chapter_id)
                    self.table.setItem(row_index, 2, end_item)

                    level_item = QtWidgets.QTableWidgetItem(str(chapter.level))
                    level_item.setData(QtCore.Qt.ItemDataRole.UserRole, chapter.chapter_id)
                    self.table.setItem(row_index, 3, level_item)
            finally:
                self._updating_table = False
                self.table.blockSignals(signals_blocked)
                self.table.setUpdatesEnabled(True)

            if selected_chapter_id is not None:
                for row_index, chapter in enumerate(state.chapters):
                    if chapter.chapter_id == selected_chapter_id:
                        self.table.selectRow(row_index)
                        break
            elif 0 <= selected_row < self.table.rowCount():
                self.table.selectRow(selected_row)

        def _selected_row(self) -> int:
            rows = self.table.selectionModel().selectedRows()
            return rows[0].row() if rows else -1

        def _chapter_id_at(self, row: int) -> str | None:
            if row < 0 or row >= self.table.rowCount():
                return None
            item = self.table.item(row, 0)
            value = item.data(QtCore.Qt.ItemDataRole.UserRole) if item else None
            return value if isinstance(value, str) else None

        def _add_chapter(self) -> None:
            start_page = self._next_available_page()
            if start_page is None:
                QtWidgets.QMessageBox.information(
                    self,
                    "No unassigned pages",
                    "Every analyzed page is already covered by a chapter.",
                )
                return
            title, accepted = QtWidgets.QInputDialog.getText(
                self,
                "Add chapter",
                "Chapter title:",
                text=f"Chapter {self.table.rowCount() + 1}",
            )
            if not accepted or not title.strip():
                return
            self.chapter_add_requested.emit((title.strip(), start_page, start_page, 1))

        def _next_available_page(self) -> int | None:
            if self._page_count <= 0:
                return None
            occupied = {
                page_index
                for chapter in self._chapters
                for page_index in range(chapter.start_page_index, chapter.end_page_index + 1)
            }
            selected_row = self._selected_row()
            preferred_start = 0
            if 0 <= selected_row < len(self._chapters):
                preferred_start = self._chapters[selected_row].end_page_index + 1
            candidates = tuple(range(preferred_start, self._page_count)) + tuple(
                range(min(preferred_start, self._page_count))
            )
            return next((page for page in candidates if page not in occupied), None)

        def _remove_chapter(self) -> None:
            row = self._selected_row()
            chapter_id = self._chapter_id_at(row)
            if chapter_id is None:
                return
            answer = QtWidgets.QMessageBox.question(
                self,
                "Remove chapter",
                "Remove the selected chapter from the table of contents?",
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                QtWidgets.QMessageBox.StandardButton.No,
            )
            if answer == QtWidgets.QMessageBox.StandardButton.Yes:
                self.chapter_remove_requested.emit(chapter_id)

        def _move_selected(self, delta: int) -> None:
            row = self._selected_row()
            chapter_id = self._chapter_id_at(row)
            if chapter_id is None:
                return
            new_index = max(0, min(self.table.rowCount() - 1, row + delta))
            if new_index != row:
                self.chapter_reorder_requested.emit((chapter_id, new_index))

        def _item_changed(self, item: Any) -> None:
            if self._updating_table:
                return
            row = item.row()
            chapter_id = self._chapter_id_at(row)
            if chapter_id is None:
                return
            title_item = self.table.item(row, 0)
            start_item = self.table.item(row, 1)
            end_item = self.table.item(row, 2)
            level_item = self.table.item(row, 3)
            if None in (title_item, start_item, end_item, level_item):
                return
            title = title_item.text().strip()
            try:
                start_page = int(start_item.text()) - 1
                end_page = int(end_item.text()) - 1
                level = int(level_item.text())
            except ValueError:
                item.setToolTip("Page and level values must be whole numbers.")
                return
            if (
                not title
                or start_page < 0
                or end_page < start_page
                or end_page >= self._page_count
                or level <= 0
            ):
                item.setToolTip(
                    "Enter a title, a valid inclusive page range, and a positive level."
                )
                return
            item.setToolTip("")
            self.chapter_update_requested.emit((chapter_id, title, start_page, end_page, level))

    class PreviewPage(QtWidgets.QWidget):  # type: ignore[misc]
        """EPUB structure, destination, validation, and completion actions."""

        output_path_changed = QtCore.Signal(str)
        export_requested = QtCore.Signal(str)
        open_file_requested = QtCore.Signal()
        open_folder_requested = QtCore.Signal()

        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self._rendered_structure: tuple[Any, ...] | None = None
            self._rendered_validation_issues: tuple[Any, ...] | None = None
            self._rendered_warnings: tuple[Any, ...] | None = None
            self._rendered_output_path: str | None = None
            self._rendered_controls: tuple[bool, bool, bool, bool] | None = None
            layout = QtWidgets.QVBoxLayout(self)
            layout.setContentsMargins(26, 24, 26, 24)
            layout.setSpacing(10)
            layout.addWidget(_make_label("STEP 04  /  EXPORT", object_name="sectionEyebrow"))
            layout.addWidget(_make_label("Preview and export", object_name="pageHeading"))
            layout.addWidget(
                _make_label(
                    "Review the package members and validation findings before saving the EPUB.",
                    object_name="pageIntro",
                )
            )

            content_splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
            structure_group = QtWidgets.QGroupBox("EPUB structure")
            structure_group.setObjectName("paperCard")
            structure_layout = QtWidgets.QVBoxLayout(structure_group)
            structure_layout.setContentsMargins(14, 25, 14, 14)
            self.structure_list = QtWidgets.QTreeWidget()
            self.structure_list.setObjectName("structureList")
            self.structure_list.setHeaderLabels(["Member", "Type"])
            self.structure_list.setAlternatingRowColors(True)
            self.structure_list.setUniformRowHeights(True)
            self.structure_list.setAccessibleName("EPUB structure preview")
            structure_layout.addWidget(self.structure_list)
            content_splitter.addWidget(structure_group)

            findings_panel = QtWidgets.QWidget()
            findings_layout = QtWidgets.QVBoxLayout(findings_panel)
            findings_layout.setContentsMargins(0, 0, 0, 0)
            validation_group = QtWidgets.QGroupBox("Validation results")
            validation_group.setObjectName("paperCard")
            validation_layout = QtWidgets.QVBoxLayout(validation_group)
            validation_layout.setContentsMargins(14, 25, 14, 14)
            self.validation_list = QtWidgets.QListWidget()
            self.validation_list.setObjectName("validationList")
            self.validation_list.setAlternatingRowColors(True)
            self.validation_list.setAccessibleName("EPUB validation results")
            validation_layout.addWidget(self.validation_list)
            findings_layout.addWidget(validation_group)
            warning_group = QtWidgets.QGroupBox("Conversion warnings")
            warning_group.setObjectName("warningCard")
            warning_layout = QtWidgets.QVBoxLayout(warning_group)
            warning_layout.setContentsMargins(14, 25, 14, 14)
            self.warning_list = QtWidgets.QListWidget()
            self.warning_list.setObjectName("previewWarnings")
            self.warning_list.setAlternatingRowColors(True)
            self.warning_list.setAccessibleName("Export preview warnings")
            warning_layout.addWidget(self.warning_list)
            findings_layout.addWidget(warning_group)
            content_splitter.addWidget(findings_panel)
            content_splitter.setStretchFactor(0, 3)
            content_splitter.setStretchFactor(1, 2)
            layout.addWidget(content_splitter, stretch=1)

            destination_group = QtWidgets.QGroupBox("Output location")
            destination_group.setObjectName("paperCard")
            destination_layout = QtWidgets.QHBoxLayout(destination_group)
            destination_layout.setContentsMargins(14, 25, 14, 14)
            self.output_edit = QtWidgets.QLineEdit()
            self.output_edit.setPlaceholderText("Choose an .epub destination")
            self.output_edit.setAccessibleName("EPUB output location")
            self.output_edit.setToolTip("The existing file is never replaced without confirmation")
            self.output_edit.editingFinished.connect(self._typed_output_finished)
            destination_layout.addWidget(self.output_edit, stretch=1)
            browse_button = QtWidgets.QPushButton("Browse…")
            browse_button.setObjectName("secondaryButton")
            browse_button.setToolTip("Choose where to save the EPUB")
            browse_button.clicked.connect(self._browse_output)
            destination_layout.addWidget(browse_button)
            layout.addWidget(destination_group)

            actions = QtWidgets.QHBoxLayout()
            actions.addStretch(1)
            self.export_button = QtWidgets.QPushButton("Export EPUB")
            self.export_button.setObjectName("primaryButton")
            self.export_button.setToolTip("Generate, validate, and save the EPUB")
            self.export_button.clicked.connect(
                lambda: self.export_requested.emit(self.output_edit.text())
            )
            actions.addWidget(self.export_button)
            self.open_file_button = QtWidgets.QPushButton("Open EPUB")
            self.open_file_button.setObjectName("secondaryButton")
            self.open_file_button.setToolTip("Open the completed EPUB")
            self.open_file_button.clicked.connect(self.open_file_requested.emit)
            actions.addWidget(self.open_file_button)
            self.open_folder_button = QtWidgets.QPushButton("Open folder")
            self.open_folder_button.setObjectName("secondaryButton")
            self.open_folder_button.setToolTip("Open the folder containing the completed EPUB")
            self.open_folder_button.clicked.connect(self.open_folder_requested.emit)
            actions.addWidget(self.open_folder_button)
            layout.addLayout(actions)

        def refresh(self, state: UiState) -> None:
            if self._rendered_output_path != state.output_path:
                signals_blocked = self.output_edit.blockSignals(True)
                try:
                    self.output_edit.setText(state.output_path)
                finally:
                    self.output_edit.blockSignals(signals_blocked)
                self._rendered_output_path = state.output_path

            if (
                self._rendered_structure is not state.structure
                and self._rendered_structure != state.structure
            ):
                expanded_paths, selected_path = self._tree_state()
                self.structure_list.setUpdatesEnabled(False)
                signals_blocked = self.structure_list.blockSignals(True)
                try:
                    self.structure_list.clear()
                    if not state.structure:
                        item = QtWidgets.QTreeWidgetItem(
                            ["Structure will appear after analysis", ""]
                        )
                        item.setData(
                            0,
                            QtCore.Qt.ItemDataRole.UserRole,
                            "__empty_structure__",
                        )
                        self.structure_list.addTopLevelItem(item)
                    else:
                        parents: dict[int, Any] = {}
                        for entry in state.structure:
                            parent = parents.get(entry.depth - 1)
                            item = QtWidgets.QTreeWidgetItem([entry.path, entry.kind])
                            item.setData(0, QtCore.Qt.ItemDataRole.UserRole, entry.path)
                            if parent is None:
                                self.structure_list.addTopLevelItem(item)
                            else:
                                parent.addChild(item)
                            parents[entry.depth] = item
                    self._restore_tree_state(expanded_paths, selected_path)
                finally:
                    self.structure_list.blockSignals(signals_blocked)
                    self.structure_list.setUpdatesEnabled(True)
                self._rendered_structure = state.structure

            if (
                self._rendered_validation_issues is not state.validation_issues
                and self._rendered_validation_issues != state.validation_issues
            ):
                self._refresh_list(
                    self.validation_list,
                    (
                        [issue.formatted for issue in state.validation_issues]
                        if state.validation_issues
                        else ["No validation findings."]
                    ),
                )
                self._rendered_validation_issues = state.validation_issues

            if (
                self._rendered_warnings is not state.warnings
                and self._rendered_warnings != state.warnings
            ):
                self._refresh_list(
                    self.warning_list,
                    (
                        [
                            (
                                f"Page {warning.page_index + 1}: "
                                if warning.page_index is not None
                                else ""
                            )
                            + warning.message
                            for warning in state.warnings
                        ]
                        if state.warnings
                        else ["No conversion warnings."]
                    ),
                )
                self._rendered_warnings = state.warnings

            completed = (
                state.screen is UiScreen.COMPLETED and state.completed_output_path is not None
            )
            controls = (completed, not state.busy and state.project is not None, state.busy, completed)
            if self._rendered_controls != controls:
                self.open_file_button.setEnabled(completed)
                self.open_folder_button.setEnabled(completed)
                self.export_button.setEnabled(controls[1])
                self._rendered_controls = controls

        @staticmethod
        def _list_selection(list_widget: Any) -> tuple[str | None, int]:
            item = list_widget.currentItem()
            return (item.text() if item is not None else None, list_widget.currentRow())

        @classmethod
        def _refresh_list(cls, list_widget: Any, values: list[str]) -> None:
            selected_text, selected_row = cls._list_selection(list_widget)
            list_widget.setUpdatesEnabled(False)
            signals_blocked = list_widget.blockSignals(True)
            try:
                list_widget.clear()
                list_widget.addItems(values)
                if selected_text is not None:
                    matches = list_widget.findItems(
                        selected_text,
                        QtCore.Qt.MatchFlag.MatchExactly,
                    )
                    if matches:
                        list_widget.setCurrentItem(matches[0])
                    elif 0 <= selected_row < list_widget.count():
                        list_widget.setCurrentRow(selected_row)
            finally:
                list_widget.blockSignals(signals_blocked)
                list_widget.setUpdatesEnabled(True)

        def _tree_state(self) -> tuple[set[str], str | None]:
            expanded: set[str] = set()
            selected: str | None = None

            def visit(item: Any) -> None:
                nonlocal selected
                key = item.data(0, QtCore.Qt.ItemDataRole.UserRole)
                if not isinstance(key, str):
                    key = item.text(0)
                if item.isExpanded():
                    expanded.add(key)
                if item.isSelected():
                    selected = key
                for child_index in range(item.childCount()):
                    visit(item.child(child_index))

            for top_index in range(self.structure_list.topLevelItemCount()):
                visit(self.structure_list.topLevelItem(top_index))
            return expanded, selected

        def _restore_tree_state(self, expanded_paths: set[str], selected_path: str | None) -> None:
            def visit(item: Any) -> None:
                key = item.data(0, QtCore.Qt.ItemDataRole.UserRole)
                if not isinstance(key, str):
                    key = item.text(0)
                item.setExpanded(key in expanded_paths)
                if key == selected_path:
                    self.structure_list.setCurrentItem(item)
                for child_index in range(item.childCount()):
                    visit(item.child(child_index))

            for top_index in range(self.structure_list.topLevelItemCount()):
                visit(self.structure_list.topLevelItem(top_index))

        def _browse_output(self) -> None:
            path, _filter = QtWidgets.QFileDialog.getSaveFileName(
                self,
                "Save EPUB",
                self.output_edit.text(),
                "EPUB files (*.epub);;All files (*.*)",
            )
            if path:
                if not path.casefold().endswith(".epub"):
                    path += ".epub"
                self.output_edit.setText(path)
                self.output_path_changed.emit(path)

        def _typed_output_finished(self) -> None:
            path = self.output_edit.text().strip()
            is_valid = not path or path.casefold().endswith(".epub")
            self.output_edit.setProperty("pathValid", is_valid)
            self.output_edit.setToolTip(
                "The existing file is never replaced without confirmation"
                if is_valid
                else "The output filename must use the .epub extension"
            )
            style = self.output_edit.style()
            style.unpolish(self.output_edit)
            style.polish(self.output_edit)
            self.output_path_changed.emit(path)

    class ProgressPage(QtWidgets.QWidget):  # type: ignore[misc]
        """Non-blocking analysis/export progress view with cancellation."""

        cancel_requested = QtCore.Signal()

        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            layout = QtWidgets.QVBoxLayout(self)
            layout.setContentsMargins(26, 24, 26, 24)
            layout.setSpacing(10)
            layout.addWidget(_make_label("WORKING OFFLINE", object_name="sectionEyebrow"))
            layout.addWidget(_make_label("Preparing your EPUB", object_name="pageHeading"))
            layout.addWidget(
                _make_label(
                    "PDF work runs away from the interface. You can cancel between safe steps.",
                    object_name="pageIntro",
                )
            )
            self.status_label = _make_label("Preparing…")
            self.status_label.setObjectName("operationStatus")
            layout.addWidget(self.status_label)
            self.progress_bar = QtWidgets.QProgressBar()
            self.progress_bar.setObjectName("operationProgress")
            self.progress_bar.setAccessibleName("Operation progress")
            self.progress_bar.setTextVisible(True)
            layout.addWidget(self.progress_bar)
            self.page_label = _make_label("", object_name="secondaryText")
            layout.addWidget(self.page_label)
            layout.addStretch(1)
            self.cancel_button = QtWidgets.QPushButton("Cancel")
            self.cancel_button.setObjectName("secondaryButton")
            self.cancel_button.setToolTip("Request cooperative cancellation")
            self.cancel_button.clicked.connect(self.cancel_requested.emit)
            layout.addWidget(self.cancel_button, alignment=QtCore.Qt.AlignmentFlag.AlignRight)

        def refresh(self, progress: ProgressView | None, busy: bool) -> None:
            if progress is None:
                self.status_label.setText("Waiting for an operation.")
                self.progress_bar.setRange(0, 1)
                self.progress_bar.setValue(0)
                self.page_label.clear()
                self.cancel_button.setEnabled(False)
                return
            self.status_label.setText(
                progress.message or f"{progress.kind.value.title()} in progress…"
            )
            if progress.fraction is None:
                self.progress_bar.setRange(0, 0)
            else:
                self.progress_bar.setRange(0, 100)
                self.progress_bar.setValue(round(progress.fraction * 100))
            if progress.current_page_index is None:
                self.page_label.clear()
            else:
                self.page_label.setText(f"Current page: {progress.current_page_index + 1}")
            self.cancel_button.setEnabled(busy)

    class MainWindow(QtWidgets.QMainWindow):  # type: ignore[misc]
        """Application shell for the injected controller boundary."""

        def __init__(self, controller: MainWindowController, parent: Any = None) -> None:
            require_qt()
            super().__init__(parent)
            self.controller = controller
            self._waiting_for_close = False
            self._has_rendered_error = False
            self._rendered_error: Any = None
            self._unsubscribe = controller.subscribe(self._render)
            self.setWindowTitle("BookIT · PDF to EPUB Converter")
            self.setMinimumSize(980, 680)
            self.resize(1280, 820)
            self._build_ui()
            self._install_shortcuts()
            self._apply_styles()
            self._render(controller.state)

        def _build_ui(self) -> None:
            central = QtWidgets.QWidget(self)
            root_layout = QtWidgets.QVBoxLayout(central)
            root_layout.setContentsMargins(0, 0, 0, 0)
            root_layout.setSpacing(0)

            self.error_banner = QtWidgets.QFrame()
            self.error_banner.setObjectName("errorBanner")
            self.error_layout = QtWidgets.QHBoxLayout(self.error_banner)
            self.error_layout.setContentsMargins(10, 8, 10, 8)
            self.error_banner.hide()
            root_layout.addWidget(self.error_banner)

            body = QtWidgets.QHBoxLayout()
            body.setContentsMargins(20, 18, 20, 18)
            body.setSpacing(18)
            navigation_panel = QtWidgets.QFrame()
            navigation_panel.setObjectName("navigationPanel")
            navigation_layout = QtWidgets.QVBoxLayout(navigation_panel)
            navigation_layout.setContentsMargins(12, 16, 12, 12)
            navigation_layout.setSpacing(8)
            navigation_layout.addWidget(_make_label("WORKFLOW", object_name="navKicker"))
            self.navigation = QtWidgets.QListWidget()
            self.navigation.setObjectName("navigation")
            self.navigation.setFixedWidth(190)
            self.navigation.setSpacing(3)
            self.navigation.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
            self.navigation.setHorizontalScrollBarPolicy(
                QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            )
            self.navigation.setAccessibleName("Workspace navigation")
            for label, screen in (
                ("01  Import PDF", UiScreen.IMPORT),
                ("02  Review & refine", UiScreen.REVIEW),
                ("03  Build chapters", UiScreen.CHAPTERS),
                ("04  Preview & export", UiScreen.PREVIEW),
                ("··  Working", UiScreen.PROGRESS),
            ):
                item = QtWidgets.QListWidgetItem(label)
                item.setData(QtCore.Qt.ItemDataRole.UserRole, screen.value)
                self.navigation.addItem(item)
            self.navigation.currentRowChanged.connect(self._navigation_changed)
            navigation_layout.addWidget(self.navigation)
            navigation_layout.addStretch(1)
            body.addWidget(navigation_panel)

            self.stack = QtWidgets.QStackedWidget()
            self.import_page = ImportPage()
            self.review_page = ReviewPage()
            self.chapter_page = ChapterPage()
            self.preview_page = PreviewPage()
            self.progress_page = ProgressPage()
            self.stack.addWidget(self.import_page)
            self.stack.addWidget(self.review_page)
            self.stack.addWidget(self.chapter_page)
            self.stack.addWidget(self.preview_page)
            self.stack.addWidget(self.progress_page)
            body.addWidget(self.stack, stretch=1)
            root_layout.addLayout(body, stretch=1)

            self.autosave_timer = QtCore.QTimer(self)
            self.autosave_timer.setSingleShot(True)
            self.autosave_timer.setInterval(700)
            self.autosave_timer.timeout.connect(self.controller.flush_autosave)

            footer = QtWidgets.QFrame()
            footer.setObjectName("footer")
            footer_layout = QtWidgets.QHBoxLayout(footer)
            footer_layout.setContentsMargins(28, 9, 28, 9)
            self.footer_status = _make_label(
                "Offline mode · no account or network required",
                object_name="footerStatus",
            )
            footer_layout.addWidget(self.footer_status)
            footer_layout.addStretch(1)
            footer_layout.addWidget(
                _make_label("Ctrl+O  Import  ·  Esc  Cancel", object_name="footerHint")
            )
            root_layout.addWidget(footer)
            self.setCentralWidget(central)

            self.import_page.import_requested.connect(self.controller.import_pdf)
            self.import_page.drop_requested.connect(self.controller.handle_drop)
            self.review_page.metadata_changed.connect(self.controller.edit_metadata)
            self.review_page.classification_changed.connect(self._classification_changed)
            self.review_page.chapters_requested.connect(self._show_chapters)
            self.review_page.preview_requested.connect(self._show_preview)
            self.chapter_page.chapter_add_requested.connect(self._chapter_add_requested)
            self.chapter_page.chapter_remove_requested.connect(self.controller.remove_chapter)
            self.chapter_page.chapter_rename_requested.connect(self._chapter_rename_requested)
            self.chapter_page.chapter_reorder_requested.connect(self._chapter_reorder_requested)
            self.chapter_page.chapter_start_requested.connect(self._chapter_start_requested)
            self.chapter_page.chapter_update_requested.connect(self._chapter_update_requested)
            self.preview_page.output_path_changed.connect(self.controller.set_output_path)
            self.preview_page.export_requested.connect(self._export_requested)
            self.preview_page.open_file_requested.connect(self.controller.open_completed_file)
            self.preview_page.open_folder_requested.connect(self.controller.open_completed_folder)
            self.progress_page.cancel_requested.connect(self.controller.cancel_operation)

        def _install_shortcuts(self) -> None:
            import_shortcut = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+O"), self)
            import_shortcut.activated.connect(self._choose_pdf)
            cancel_shortcut = QtGui.QShortcut(QtGui.QKeySequence("Esc"), self)
            cancel_shortcut.activated.connect(self.controller.cancel_operation)

        def _apply_styles(self) -> None:
            colors = _theme_colors()
            self.setStyleSheet(
                f"""
                QMainWindow, QWidget {{
                    background: {colors["window"]};
                    color: {colors["foreground"]};
                    font-family: "Segoe UI", "Arial", "Tahoma", sans-serif;
                    font-size: 13px;
                }}
                #footer {{
                    background: {colors["surface"]};
                    border-top: 1px solid {colors["border"]};
                }}
                #sectionEyebrow, #navKicker, #dropKicker, #fieldCaption {{
                    color: {colors["accent"]};
                    font-size: 10px;
                    font-weight: 700;
                }}
                #pageHeading {{
                    background: transparent;
                    color: {colors["foreground"]};
                    font-family: "Georgia", "Times New Roman", serif;
                    font-size: 27px;
                    font-weight: 600;
                }}
                #pageIntro, #secondaryText, #footerStatus, #footerHint, #dropDetail {{
                    color: {colors["secondary"]};
                }}
                #summaryText {{ color: {colors["sage"]}; font-weight: 600; }}
                #nextStepCard {{
                    background: {colors["surface"]};
                    border: 1px solid {colors["border"]};
                    border-radius: 10px;
                }}
                #nextStepTitle {{
                    color: {colors["foreground"]};
                    font-family: "Georgia", "Times New Roman", serif;
                    font-size: 20px;
                    font-weight: 600;
                }}
                #nextStepSummary {{
                    color: {colors["secondary"]};
                    line-height: 1.35;
                }}
                #navigationPanel {{
                    background: {colors["surface"]};
                    border: 1px solid {colors["border"]};
                    border-radius: 12px;
                }}
                #navKicker {{ color: {colors["secondary"]}; padding: 0 4px; }}
                #navigation {{ background: transparent; border: 0; padding: 0; }}
                #navigation::item {{
                    background: transparent;
                    border-left: 3px solid transparent;
                    border-radius: 7px;
                    color: {colors["secondary"]};
                    margin: 1px 0;
                    padding: 11px 9px;
                }}
                #navigation::item:hover:!selected {{
                    background: {colors["alternate"]};
                    color: {colors["foreground"]};
                }}
                #navigation::item:selected {{
                    background: {colors["selection"]};
                    border-left: 3px solid {colors["accent"]};
                    color: {colors["selection_foreground"]};
                    font-weight: 700;
                }}
                #navigation::item:disabled {{
                    background: transparent;
                    color: {colors["disabled_foreground"]};
                }}
                #dropZone {{
                    background: {colors["surface"]};
                    border: 1px dashed {colors["border"]};
                    border-radius: 14px;
                    margin-top: 8px;
                }}
                #dropZone:hover {{ background: {colors["alternate"]}; }}
                #dropZone[dragActive="true"] {{
                    background: {colors["selection"]};
                    border: 2px solid {colors["accent"]};
                }}
                #dropIcon {{
                    background: {colors["accent"]};
                    border-radius: 22px;
                    color: #fffdf9;
                    font-size: 14px;
                    font-weight: 700;
                    min-width: 58px;
                    padding: 12px 0;
                }}
                #dropTitle {{
                    color: {colors["foreground"]};
                    font-family: "Georgia", "Times New Roman";
                    font-size: 20px;
                    font-weight: 600;
                }}
                #dropDetail {{ font-size: 13px; }}
                #pageReviewRow {{
                    background: {colors["surface"]};
                    border: 1px solid {colors["border"]};
                    border-radius: 9px;
                }}
                #thumbnail {{
                    background: {colors["alternate"]};
                    border: 1px solid {colors["border"]};
                    border-radius: 5px;
                    color: {colors["secondary"]};
                }}
                #rowTitle {{ color: {colors["foreground"]}; font-weight: 700; }}
                #warningText {{ color: {colors["warning_foreground"]}; }}
                #operationStatus {{
                    color: {colors["foreground"]};
                    font-size: 17px;
                    font-weight: 600;
                    padding-top: 14px;
                }}
                #errorBanner {{
                    background: {colors["error_surface"]};
                    border: 1px solid {colors["error_border"]};
                    border-radius: 8px;
                }}
                #errorBanner QLabel {{ color: {colors["error_foreground"]}; }}
                QPushButton {{
                    background: {colors["alternate"]};
                    border: 1px solid {colors["border"]};
                    border-radius: 7px;
                    color: {colors["foreground"]};
                    min-height: 30px;
                    padding: 7px 13px;
                }}
                QPushButton:hover {{
                    background: {colors["header_surface"]};
                    border-color: {colors["sage"]};
                }}
                QPushButton:pressed {{
                    background: {colors["selection"]};
                    border-color: {colors["accent"]};
                }}
                QPushButton:focus, QLineEdit:focus, QComboBox:focus {{
                    border: 2px solid {colors["accent"]};
                }}
                QPushButton:disabled {{
                    background: {colors["disabled_surface"]};
                    border-color: {colors["border"]};
                    color: {colors["disabled_foreground"]};
                }}
                #primaryButton {{
                    background: {colors["accent"]};
                    border: 1px solid {colors["accent"]};
                    color: #fffdf9;
                    font-weight: 700;
                }}
                #primaryButton:hover {{
                    background: {colors["accent_hover"]};
                    border-color: {colors["accent_hover"]};
                }}
                #primaryButton:pressed {{ background: {colors["accent_hover"]}; }}
                #primaryButton:disabled {{
                    background: {colors["disabled_surface"]};
                    border-color: {colors["border"]};
                    color: {colors["disabled_foreground"]};
                }}
                #secondaryButton {{ background: {colors["surface"]}; }}
                QLineEdit, QComboBox {{
                    background: {colors["surface"]};
                    border: 1px solid {colors["border"]};
                    border-radius: 7px;
                    color: {colors["foreground"]};
                    min-height: 18px;
                    padding: 7px 9px;
                    selection-background-color: {colors["selection"]};
                    selection-color: {colors["selection_foreground"]};
                }}
                QComboBox::drop-down {{
                    border: 0;
                    width: 26px;
                }}
                QGroupBox {{
                    background: {colors["surface"]};
                    border: 1px solid {colors["border"]};
                    border-radius: 10px;
                    color: {colors["foreground"]};
                    font-weight: 700;
                    margin-top: 9px;
                    padding-top: 12px;
                }}
                QGroupBox::title {{
                    background: {colors["surface"]};
                    left: 12px;
                    padding: 0 7px;
                    subcontrol-origin: margin;
                    subcontrol-position: top left;
                }}
                #paperCard, #metadataCard {{ background: {colors["surface"]}; }}
                #warningCard {{
                    background: {colors["warning_surface"]};
                    border-color: {colors["border"]};
                }}
                #warningCard::title {{ background: {colors["warning_surface"]}; }}
                QTableWidget, QListWidget, QTreeWidget {{
                    background-color: {colors["surface"]};
                    border: 1px solid {colors["border"]};
                    border-radius: 8px;
                    color: {colors["foreground"]};
                    outline: 0;
                    padding: 4px;
                    selection-background-color: {colors["selection"]};
                    selection-color: {colors["selection_foreground"]};
                    alternate-background-color: {colors["alternate"]};
                }}
                #pageList {{ background: transparent; border: 0; padding: 0; }}
                QTableWidget::item, QListWidget::item, QTreeWidget::item {{
                    color: {colors["foreground"]};
                    padding: 5px 7px;
                }}
                QTableWidget::item:selected, QListWidget::item:selected, QTreeWidget::item:selected {{
                    background-color: {colors["selection"]};
                    color: {colors["selection_foreground"]};
                }}
                QTableWidget::item:disabled, QListWidget::item:disabled, QTreeWidget::item:disabled {{
                    background-color: {colors["disabled_surface"]};
                    color: {colors["disabled_foreground"]};
                }}
                QTableWidget:disabled, QListWidget:disabled, QTreeWidget:disabled {{
                    background-color: {colors["disabled_surface"]};
                    color: {colors["disabled_foreground"]};
                }}
                QHeaderView::section {{
                    background-color: {colors["header_surface"]};
                    border: 0;
                    border-bottom: 1px solid {colors["border"]};
                    color: {colors["foreground"]};
                    font-weight: 700;
                    padding: 8px;
                }}
                QHeaderView::section:disabled {{
                    background-color: {colors["disabled_surface"]};
                    color: {colors["disabled_foreground"]};
                }}
                #previewWarnings {{
                    background-color: {colors["warning_surface"]};
                    color: {colors["warning_foreground"]};
                }}
                #previewWarnings::item {{ color: {colors["warning_foreground"]}; }}
                #previewWarnings::item:selected {{
                    background-color: {colors["selection"]};
                    color: {colors["selection_foreground"]};
                }}
                #validationList, #validationList::item {{ color: {colors["foreground"]}; }}
                QSplitter::handle {{ background: {colors["border"]}; width: 1px; }}
                QProgressBar {{
                    background: {colors["alternate"]};
                    border: 1px solid {colors["border"]};
                    border-radius: 6px;
                    color: {colors["foreground"]};
                    min-height: 12px;
                    text-align: center;
                }}
                QProgressBar::chunk {{ background: {colors["accent"]}; border-radius: 5px; }}
                QToolTip {{
                    background: {colors["foreground"]};
                    border: 1px solid {colors["foreground"]};
                    color: {colors["surface"]};
                    padding: 5px 7px;
                }}
                QScrollBar:vertical {{
                    background: transparent;
                    margin: 3px;
                    width: 10px;
                }}
                QScrollBar::handle:vertical {{
                    background: {colors["border"]};
                    border-radius: 5px;
                    min-height: 26px;
                }}
                QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
                """
            )
            item_widgets = (
                self.navigation,
                self.review_page.page_list,
                self.chapter_page.table,
                self.preview_page.structure_list,
                self.preview_page.validation_list,
                self.preview_page.warning_list,
            )
            for widget in item_widgets:
                _set_item_palette(widget, colors)
            _set_header_palette(self.chapter_page.table.horizontalHeader(), colors)
            _set_header_palette(self.preview_page.structure_list.header(), colors)

        def _choose_pdf(self) -> None:
            self.import_page.choose_file()

        def _classification_changed(self, payload: object) -> None:
            if isinstance(payload, (tuple, list)) and len(payload) == 2:
                page_index, classification = payload
                if isinstance(page_index, int) and isinstance(classification, str):
                    self.controller.edit_classification(page_index, classification)

        def _chapter_add_requested(self, payload: object) -> None:
            if isinstance(payload, (tuple, list)) and len(payload) == 4:
                title, start, end, level = payload
                if all(isinstance(value, int) for value in (start, end, level)) and isinstance(
                    title, str
                ):
                    self.controller.add_chapter(title, start, end, level)

        def _chapter_rename_requested(self, payload: object) -> None:
            if isinstance(payload, (tuple, list)) and len(payload) == 2:
                chapter_id, title = payload
                if isinstance(chapter_id, str) and isinstance(title, str):
                    self.controller.rename_chapter(chapter_id, title)

        def _chapter_reorder_requested(self, payload: object) -> None:
            if isinstance(payload, (tuple, list)) and len(payload) == 2:
                chapter_id, new_index = payload
                if isinstance(chapter_id, str) and isinstance(new_index, int):
                    self.controller.reorder_chapter(chapter_id, new_index)

        def _chapter_start_requested(self, payload: object) -> None:
            if isinstance(payload, (tuple, list)) and len(payload) == 2:
                chapter_id, start_page = payload
                if isinstance(chapter_id, str) and isinstance(start_page, int):
                    self.controller.assign_chapter_start(chapter_id, start_page)

        def _chapter_update_requested(self, payload: object) -> None:
            if isinstance(payload, (tuple, list)) and len(payload) == 5:
                chapter_id, title, start_page, end_page, level = payload
                if (
                    isinstance(chapter_id, str)
                    and isinstance(title, str)
                    and all(isinstance(value, int) for value in (start_page, end_page, level))
                ):
                    self.controller.update_chapter(
                        chapter_id,
                        title=title,
                        start_page_index=start_page,
                        end_page_index=end_page,
                        level=level,
                    )

        def _show_chapters(self) -> None:
            self.controller.show_screen(UiScreen.CHAPTERS)

        def _show_preview(self) -> None:
            self.controller.show_preview()

        def _export_requested(self, output_path: object) -> None:
            if isinstance(output_path, str):
                self.controller.export(output_path)

        def _navigation_changed(self, row: int) -> None:
            if row < 0:
                return
            item = self.navigation.item(row)
            if item is None:
                return
            value = item.data(QtCore.Qt.ItemDataRole.UserRole)
            if not isinstance(value, str):
                return
            try:
                screen = UiScreen(value)
            except ValueError:
                return
            if (
                screen is UiScreen.IMPORT
                or screen is UiScreen.REVIEW
                and self.controller.state.project is not None
                or screen is UiScreen.CHAPTERS
                and self.controller.state.project is not None
            ):
                self.controller.show_screen(screen)
            elif screen is UiScreen.PREVIEW and self.controller.state.project is not None:
                self.controller.show_preview()
            elif screen is UiScreen.PROGRESS and self.controller.state.busy:
                self.controller.show_screen(screen)

        def _render(self, state: UiState) -> None:
            screen = UiScreen.PROGRESS if state.busy else state.screen
            if screen is UiScreen.IMPORT:
                self.import_page.refresh(state)
            elif screen is UiScreen.REVIEW:
                self.review_page.refresh(state)
            elif screen is UiScreen.CHAPTERS:
                self.chapter_page.refresh(state)
            elif screen in (UiScreen.PREVIEW, UiScreen.COMPLETED):
                self.preview_page.refresh(state)
            elif screen is UiScreen.PROGRESS:
                self.progress_page.refresh(state.progress, state.busy)

            if (
                state.autosave is AutosaveState.SCHEDULED
                and not state.busy
                and not self.autosave_timer.isActive()
            ):
                self.autosave_timer.start()

            stack_indexes = {
                UiScreen.IMPORT: 0,
                UiScreen.REVIEW: 1,
                UiScreen.CHAPTERS: 2,
                UiScreen.PREVIEW: 3,
                UiScreen.COMPLETED: 3,
                UiScreen.PROGRESS: 4,
            }
            self.stack.setCurrentIndex(stack_indexes[screen])
            navigation_index = {
                UiScreen.IMPORT: 0,
                UiScreen.REVIEW: 1,
                UiScreen.CHAPTERS: 2,
                UiScreen.PREVIEW: 3,
                UiScreen.COMPLETED: 3,
                UiScreen.PROGRESS: 4,
            }[screen]
            self.navigation.blockSignals(True)
            self.navigation.setCurrentRow(navigation_index)
            self.navigation.blockSignals(False)
            self._refresh_navigation_labels(state, screen)
            for row in (1, 2, 3):
                item = self.navigation.item(row)
                if item is not None:
                    enabled = state.project is not None and not state.busy
                    item.setFlags(
                        item.flags() | QtCore.Qt.ItemFlag.ItemIsEnabled
                        if enabled
                        else item.flags() & ~QtCore.Qt.ItemFlag.ItemIsEnabled
                    )

            if not self._has_rendered_error or self._rendered_error != state.error:
                self._render_error_banner(state)
                self._rendered_error = state.error
                self._has_rendered_error = True
            if self._waiting_for_close and state.close_ready:
                self._waiting_for_close = False
                QtCore.QTimer.singleShot(0, self.close)

        def _render_error_banner(self, state: UiState) -> None:
            _clear_layout(self.error_layout)
            if state.error is None:
                self.error_banner.hide()
                return
            message = _make_label(state.error.message)
            self.error_layout.addWidget(message, stretch=1)
            for action in state.error.actions:
                button = QtWidgets.QPushButton(action.display_name)
                button.setAccessibleName(action.display_name)
                button.setToolTip(f"{action.display_name}: {state.error.message}")
                button.clicked.connect(
                    lambda _checked=False, value=action: self._error_action(value)
                )
                self.error_layout.addWidget(button)
            self.error_banner.show()

        def _error_action(self, action: ErrorAction) -> None:
            if action is ErrorAction.RETRY:
                self.controller.retry_last_operation()
            elif action is ErrorAction.CONFIRM_REPLACE:
                self.controller.confirm_replace()
            elif action is ErrorAction.REANALYZE:
                self.controller.reanalyze()
            elif action is ErrorAction.RELINK:
                self._choose_relink_source()
            elif action is ErrorAction.OPEN_OUTPUT:
                self.controller.open_completed_file()
            elif action is ErrorAction.OPEN_FOLDER:
                self.controller.open_completed_folder()

        def _choose_relink_source(self) -> None:
            path, _filter = QtWidgets.QFileDialog.getOpenFileName(
                self,
                "Relink source PDF",
                "",
                "PDF files (*.pdf);;All files (*.*)",
            )
            if path:
                self.controller.relink_source(path)

        def closeEvent(self, event: Any) -> None:
            result = self.controller.request_close()
            if result.value == "ready":
                event.accept()
                return
            event.ignore()
            self._waiting_for_close = True
            if result.value == "blocked":
                QtWidgets.QMessageBox.warning(
                    self,
                    "Draft save failed",
                    "The current draft could not be saved. Retry autosave before closing.",
                )

        def _refresh_navigation_labels(self, state: UiState, screen: UiScreen) -> None:
            """Show a compact active/completed state in the workflow rail."""

            labels = (
                "Import PDF",
                "Review & refine",
                "Build chapters",
                "Preview & export",
                "Working",
            )
            step_by_screen = {
                UiScreen.IMPORT: 0,
                UiScreen.REVIEW: 1,
                UiScreen.CHAPTERS: 2,
                UiScreen.PREVIEW: 3,
                UiScreen.COMPLETED: 3,
                UiScreen.PROGRESS: 4,
            }
            active_step = step_by_screen[screen]
            for row, label in enumerate(labels):
                item = self.navigation.item(row)
                if item is None:
                    continue
                if state.project is not None and row < active_step:
                    prefix = "✓"
                elif row == 4 and not state.busy:
                    prefix = "··"
                else:
                    prefix = f"{row + 1:02d}"
                item.setText(f"{prefix}  {label}")


else:

    class DropZone:  # type: ignore[no-redef]
        """Import guard placeholder used when PySide6 is unavailable."""

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            require_qt()

    class ImportPage:  # type: ignore[no-redef]
        """Import guard placeholder used when PySide6 is unavailable."""

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            require_qt()

    class MetadataEditor:  # type: ignore[no-redef]
        """Import guard placeholder used when PySide6 is unavailable."""

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            require_qt()

    class PageReviewRow:  # type: ignore[no-redef]
        """Import guard placeholder used when PySide6 is unavailable."""

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            require_qt()

    class ReviewPage:  # type: ignore[no-redef]
        """Import guard placeholder used when PySide6 is unavailable."""

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            require_qt()

    class ChapterPage:  # type: ignore[no-redef]
        """Import guard placeholder used when PySide6 is unavailable."""

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            require_qt()

    class PreviewPage:  # type: ignore[no-redef]
        """Import guard placeholder used when PySide6 is unavailable."""

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            require_qt()

    class ProgressPage:  # type: ignore[no-redef]
        """Import guard placeholder used when PySide6 is unavailable."""

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            require_qt()

    class MainWindow:  # type: ignore[no-redef]
        """Import guard placeholder used when PySide6 is unavailable."""

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            require_qt()


def create_main_window(controller: MainWindowController, parent: Any = None) -> Any:
    """Create the Qt main window after dependencies have been composed."""

    require_qt()
    return MainWindow(controller, parent)


__all__ = [
    "ChapterPage",
    "DropZone",
    "ImportPage",
    "MainWindow",
    "MetadataEditor",
    "PageReviewRow",
    "PreviewPage",
    "ProgressPage",
    "ReviewPage",
    "create_main_window",
]
