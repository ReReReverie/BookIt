"""Immutable values and dependency-injection protocols for the desktop UI.

The UI deliberately treats a project as an opaque value owned by the
composition root.  The widgets receive a :class:`ProjectView` from the
facade and send edits back as small commands; they never import or mutate a
PDF, EPUB, or persistence adapter.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol, TypeVar


class UiScreen(StrEnum):
    """Top-level workspace shown by the main window."""

    IMPORT = "import"
    REVIEW = "review"
    CHAPTERS = "chapters"
    PREVIEW = "preview"
    PROGRESS = "progress"
    COMPLETED = "completed"


class Classification(StrEnum):
    """User-visible page classifications."""

    TEXT = "text"
    IMAGE = "image"
    MIXED = "mixed"

    @property
    def display_name(self) -> str:
        """Return the title-cased label used in controls."""

        return self.value.title()


class OperationStatus(StrEnum):
    """Terminal status returned by an injected long-running operation."""

    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class OperationKind(StrEnum):
    """Operation currently owned by the controller."""

    ANALYSIS = "analysis"
    EXPORT = "export"
    RELINK = "relink"
    AUTOSAVE = "autosave"


class ErrorAction(StrEnum):
    """Actions that the error panel can offer for a failed operation."""

    RETRY = "retry"
    RELINK = "relink"
    REANALYZE = "reanalyze"
    CONFIRM_REPLACE = "confirm_replace"
    OPEN_OUTPUT = "open_output"
    OPEN_FOLDER = "open_folder"

    @property
    def display_name(self) -> str:
        """Return a concise button label."""

        return {
            ErrorAction.RETRY: "Retry",
            ErrorAction.RELINK: "Relink PDF",
            ErrorAction.REANALYZE: "Re-analyze",
            ErrorAction.CONFIRM_REPLACE: "Replace existing file",
            ErrorAction.OPEN_OUTPUT: "Open EPUB",
            ErrorAction.OPEN_FOLDER: "Open folder",
        }[self]


class AutosaveState(StrEnum):
    """User-visible draft persistence state."""

    NOT_APPLICABLE = "not_applicable"
    CLEAN = "clean"
    SCHEDULED = "scheduled"
    SAVING = "saving"
    SAVED = "saved"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class MetadataForm:
    """Editable metadata fields shown by the review workspace.

    The form intentionally allows transient blank values while a user edits a
    field.  The facade remains responsible for validating values at export.
    """

    title: str = ""
    author: str = ""
    language: str = "en"
    cover_page_index: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.title, str):
            raise TypeError("title must be a string")
        if not isinstance(self.author, str):
            raise TypeError("author must be a string")
        if not isinstance(self.language, str):
            raise TypeError("language must be a string")
        if self.cover_page_index is not None and (
            type(self.cover_page_index) is not int or self.cover_page_index < 0
        ):
            raise ValueError("cover_page_index must be a non-negative integer or None")


@dataclass(frozen=True, slots=True)
class ThumbnailView:
    """Bounded image bytes used for a page thumbnail.

    Keeping bytes rather than a ``QPixmap`` makes the view model independent
    of Qt and keeps it safe to pass between a worker and the GUI thread.
    """

    data: bytes
    mime_type: str = "image/jpeg"

    def __post_init__(self) -> None:
        if type(self.data) is not bytes:
            raise TypeError("thumbnail data must be bytes")
        if not self.mime_type.strip():
            raise ValueError("thumbnail mime_type must not be empty")


@dataclass(frozen=True, slots=True)
class WarningView:
    """Flattened warning information suitable for a label or list row."""

    code: str
    message: str
    page_index: int | None = None
    severity: str = "warning"
    block_id: str | None = None

    def __post_init__(self) -> None:
        if not self.code.strip():
            raise ValueError("warning code must not be empty")
        if not self.message.strip():
            raise ValueError("warning message must not be empty")
        if self.page_index is not None and (
            type(self.page_index) is not int or self.page_index < 0
        ):
            raise ValueError("warning page_index must be a non-negative integer or None")


@dataclass(frozen=True, slots=True)
class PageReviewItem:
    """One page row in the review workspace."""

    page_index: int
    detected_classification: Classification
    selected_classification: Classification
    thumbnail: ThumbnailView | None = None
    warnings: tuple[WarningView, ...] = field(default_factory=tuple)
    has_text_layer: bool = True
    text_character_count: int = 0
    text_preview: str = ""

    def __post_init__(self) -> None:
        if type(self.page_index) is not int or self.page_index < 0:
            raise ValueError("page_index must be a non-negative integer")
        if not isinstance(self.detected_classification, Classification):
            raise TypeError("detected_classification must be a Classification")
        if not isinstance(self.selected_classification, Classification):
            raise TypeError("selected_classification must be a Classification")
        if type(self.has_text_layer) is not bool:
            raise TypeError("has_text_layer must be a boolean")
        if type(self.text_character_count) is not int or self.text_character_count < 0:
            raise ValueError("text_character_count must be a non-negative integer")
        if not isinstance(self.text_preview, str):
            raise TypeError("text_preview must be a string")
        warnings = tuple(self.warnings)
        if not all(isinstance(warning, WarningView) for warning in warnings):
            raise TypeError("warnings must contain only WarningView values")
        object.__setattr__(self, "warnings", warnings)


@dataclass(frozen=True, slots=True)
class ChapterView:
    """One editable chapter row with inclusive page bounds."""

    chapter_id: str
    title: str
    start_page_index: int
    end_page_index: int
    level: int = 1

    def __post_init__(self) -> None:
        if not self.chapter_id.strip():
            raise ValueError("chapter_id must not be empty")
        if not self.title.strip():
            raise ValueError("chapter title must not be empty")
        if type(self.start_page_index) is not int or self.start_page_index < 0:
            raise ValueError("start_page_index must be a non-negative integer")
        if type(self.end_page_index) is not int or self.end_page_index < self.start_page_index:
            raise ValueError("end_page_index must not precede start_page_index")
        if type(self.level) is not int or self.level <= 0:
            raise ValueError("level must be a positive integer")


@dataclass(frozen=True, slots=True)
class StructureItem:
    """One visible member of the EPUB package preview."""

    path: str
    label: str
    kind: str = "document"
    depth: int = 0

    def __post_init__(self) -> None:
        if not self.path.strip():
            raise ValueError("structure path must not be empty")
        if not self.label.strip():
            raise ValueError("structure label must not be empty")
        if type(self.depth) is not int or self.depth < 0:
            raise ValueError("structure depth must be a non-negative integer")


@dataclass(frozen=True, slots=True)
class ValidationView:
    """One EPUB validation result displayed after export."""

    code: str
    message: str
    path: str | None = None

    def __post_init__(self) -> None:
        if not self.code.strip():
            raise ValueError("validation code must not be empty")
        if not self.message.strip():
            raise ValueError("validation message must not be empty")

    @property
    def formatted(self) -> str:
        """Return the compact display form used in the validation list."""

        if self.path:
            return f"{self.code} ({self.path}): {self.message}"
        return f"{self.code}: {self.message}"


@dataclass(frozen=True, slots=True)
class ProgressView:
    """Monotonic progress state for analysis, export, or validation."""

    kind: OperationKind
    stage: str
    completed: int = 0
    total: int = 0
    message: str = ""
    current_page_index: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, OperationKind):
            raise TypeError("progress kind must be an OperationKind")
        if type(self.completed) is not int or self.completed < 0:
            raise ValueError("progress completed must be a non-negative integer")
        if type(self.total) is not int or self.total < 0:
            raise ValueError("progress total must be a non-negative integer")
        if self.completed > self.total and self.total != 0:
            raise ValueError("progress completed must not exceed total")
        if self.current_page_index is not None and (
            type(self.current_page_index) is not int or self.current_page_index < 0
        ):
            raise ValueError("current_page_index must be a non-negative integer or None")

    @property
    def fraction(self) -> float | None:
        """Return a progress fraction, or ``None`` for an indeterminate task."""

        if self.total == 0:
            return None
        return min(1.0, self.completed / self.total)


@dataclass(frozen=True, slots=True)
class ErrorView:
    """Actionable failure information shown without exposing adapter errors."""

    code: str
    message: str
    actions: tuple[ErrorAction, ...] = field(default_factory=tuple)
    detail: str | None = None

    def __post_init__(self) -> None:
        if not self.code.strip():
            raise ValueError("error code must not be empty")
        if not self.message.strip():
            raise ValueError("error message must not be empty")
        actions = tuple(self.actions)
        if not all(isinstance(action, ErrorAction) for action in actions):
            raise TypeError("actions must contain only ErrorAction values")
        object.__setattr__(self, "actions", actions)


@dataclass(frozen=True, slots=True)
class ProjectView:
    """Facade-owned immutable presentation of the active project.

    ``project_token`` is intentionally opaque.  It can be a domain project,
    a service handle, or another immutable composition-root value without
    making the UI import that implementation.
    """

    project_token: object
    project_id: str
    source_path: str
    metadata: MetadataForm = field(default_factory=MetadataForm)
    pages: tuple[PageReviewItem, ...] = field(default_factory=tuple)
    chapters: tuple[ChapterView, ...] = field(default_factory=tuple)
    warnings: tuple[WarningView, ...] = field(default_factory=tuple)
    can_export: bool = False
    source_status: str = "matched"

    def __post_init__(self) -> None:
        if not self.project_id.strip():
            raise ValueError("project_id must not be empty")
        if not self.source_path.strip():
            raise ValueError("source_path must not be empty")
        if type(self.can_export) is not bool:
            raise TypeError("can_export must be a boolean")
        pages = tuple(self.pages)
        if [page.page_index for page in pages] != list(range(len(pages))):
            raise ValueError("pages must have zero-based contiguous page indexes")
        chapters = tuple(self.chapters)
        warnings = tuple(self.warnings)
        if not all(isinstance(page, PageReviewItem) for page in pages):
            raise TypeError("pages must contain only PageReviewItem values")
        if not all(isinstance(chapter, ChapterView) for chapter in chapters):
            raise TypeError("chapters must contain only ChapterView values")
        if not all(isinstance(warning, WarningView) for warning in warnings):
            raise TypeError("warnings must contain only WarningView values")
        object.__setattr__(self, "pages", pages)
        object.__setattr__(self, "chapters", chapters)
        object.__setattr__(self, "warnings", warnings)


@dataclass(frozen=True, slots=True)
class AnalysisOutput:
    """Result returned by the facade's analysis operation."""

    status: OperationStatus
    project: ProjectView | None = None
    warnings: tuple[WarningView, ...] = field(default_factory=tuple)
    error_code: str | None = None
    error_message: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, OperationStatus):
            raise TypeError("status must be an OperationStatus")
        warnings = tuple(self.warnings)
        if not all(isinstance(warning, WarningView) for warning in warnings):
            raise TypeError("warnings must contain only WarningView values")
        object.__setattr__(self, "warnings", warnings)
        if self.status is OperationStatus.COMPLETED and self.project is None:
            raise ValueError("completed analysis must include a project")
        if self.status is OperationStatus.FAILED and not self.error_message:
            raise ValueError("failed analysis must include an error_message")


@dataclass(frozen=True, slots=True)
class ExportOutput:
    """Result returned by the facade's export operation."""

    status: OperationStatus
    output_path: str | None = None
    warnings: tuple[WarningView, ...] = field(default_factory=tuple)
    validation_issues: tuple[ValidationView, ...] = field(default_factory=tuple)
    error_code: str | None = None
    error_message: str | None = None
    output_committed: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.status, OperationStatus):
            raise TypeError("status must be an OperationStatus")
        warnings = tuple(self.warnings)
        validation_issues = tuple(self.validation_issues)
        if not all(isinstance(warning, WarningView) for warning in warnings):
            raise TypeError("warnings must contain only WarningView values")
        if not all(isinstance(issue, ValidationView) for issue in validation_issues):
            raise TypeError("validation_issues must contain only ValidationView values")
        object.__setattr__(self, "warnings", warnings)
        object.__setattr__(self, "validation_issues", validation_issues)
        if self.status is OperationStatus.COMPLETED and (
            not self.output_path or not self.output_committed
        ):
            raise ValueError("completed export must include a committed output_path")
        if self.status is OperationStatus.FAILED and not self.error_message:
            raise ValueError("failed export must include an error_message")


@dataclass(frozen=True, slots=True)
class ProgressEvent:
    """UI-neutral progress event delivered by the injected scheduler."""

    stage: str
    completed: int
    total: int
    message: str = ""
    current_page_index: int | None = None

    def __post_init__(self) -> None:
        if not self.stage.strip():
            raise ValueError("progress stage must not be empty")
        if type(self.completed) is not int or self.completed < 0:
            raise ValueError("progress completed must be a non-negative integer")
        if type(self.total) is not int or self.total < 0:
            raise ValueError("progress total must be a non-negative integer")
        if self.total and self.completed > self.total:
            raise ValueError("progress completed must not exceed total")


@dataclass(frozen=True, slots=True)
class TaskFailure:
    """Scheduler failure value that can cross the background/UI boundary."""

    message: str
    code: str = "operation_failed"
    detail: str | None = None

    def __post_init__(self) -> None:
        if not self.message.strip():
            raise ValueError("failure message must not be empty")
        if not self.code.strip():
            raise ValueError("failure code must not be empty")


@dataclass(frozen=True, slots=True)
class DropValidation:
    """Validation result for a drag-and-drop or file-picker selection."""

    accepted: bool
    message: str
    source_path: str | None = None


@dataclass(frozen=True, slots=True)
class UiState:
    """Complete immutable state rendered by :class:`MainWindow`."""

    screen: UiScreen = UiScreen.IMPORT
    project: ProjectView | None = None
    metadata: MetadataForm = field(default_factory=MetadataForm)
    pages: tuple[PageReviewItem, ...] = field(default_factory=tuple)
    chapters: tuple[ChapterView, ...] = field(default_factory=tuple)
    structure: tuple[StructureItem, ...] = field(default_factory=tuple)
    warnings: tuple[WarningView, ...] = field(default_factory=tuple)
    validation_issues: tuple[ValidationView, ...] = field(default_factory=tuple)
    output_path: str = ""
    completed_output_path: str | None = None
    progress: ProgressView | None = None
    error: ErrorView | None = None
    autosave: AutosaveState = AutosaveState.NOT_APPLICABLE
    busy: bool = False
    close_ready: bool = False
    replace_required_path: str | None = None
    operation: OperationKind | None = None

    def __post_init__(self) -> None:
        pages = tuple(self.pages)
        chapters = tuple(self.chapters)
        structure = tuple(self.structure)
        warnings = tuple(self.warnings)
        validation_issues = tuple(self.validation_issues)
        if not all(isinstance(page, PageReviewItem) for page in pages):
            raise TypeError("pages must contain only PageReviewItem values")
        if not all(isinstance(chapter, ChapterView) for chapter in chapters):
            raise TypeError("chapters must contain only ChapterView values")
        if not all(isinstance(item, StructureItem) for item in structure):
            raise TypeError("structure must contain only StructureItem values")
        if not all(isinstance(warning, WarningView) for warning in warnings):
            raise TypeError("warnings must contain only WarningView values")
        if not all(isinstance(issue, ValidationView) for issue in validation_issues):
            raise TypeError("validation_issues must contain only ValidationView values")
        if not isinstance(self.autosave, AutosaveState):
            raise TypeError("autosave must be an AutosaveState")
        if type(self.busy) is not bool or type(self.close_ready) is not bool:
            raise TypeError("busy and close_ready must be booleans")
        object.__setattr__(self, "pages", pages)
        object.__setattr__(self, "chapters", chapters)
        object.__setattr__(self, "structure", structure)
        object.__setattr__(self, "warnings", warnings)
        object.__setattr__(self, "validation_issues", validation_issues)


# ---------------------------------------------------------------------------
# Events


@dataclass(frozen=True, slots=True)
class ImportRequested:
    """Request analysis of one PDF path."""

    source_path: str


@dataclass(frozen=True, slots=True)
class MetadataEdited:
    """Submit a complete metadata form snapshot."""

    metadata: MetadataForm


@dataclass(frozen=True, slots=True)
class ClassificationEdited:
    """Assign a user classification to one page."""

    page_index: int
    classification: Classification


@dataclass(frozen=True, slots=True)
class ChapterAddRequested:
    """Request a new chapter definition."""

    title: str
    start_page_index: int
    end_page_index: int
    level: int = 1


@dataclass(frozen=True, slots=True)
class ChapterRemoveRequested:
    """Request removal of a chapter by its stable ID."""

    chapter_id: str


@dataclass(frozen=True, slots=True)
class ChapterRenameRequested:
    """Request a chapter title change."""

    chapter_id: str
    title: str


@dataclass(frozen=True, slots=True)
class ChapterReorderRequested:
    """Move a chapter row to a new zero-based position."""

    chapter_id: str
    new_index: int


@dataclass(frozen=True, slots=True)
class ChapterStartRequested:
    """Assign a chapter's starting page."""

    chapter_id: str
    start_page_index: int


@dataclass(frozen=True, slots=True)
class ChapterUpdateRequested:
    """Replace all editable values for one chapter atomically."""

    chapter_id: str
    title: str
    start_page_index: int
    end_page_index: int
    level: int


@dataclass(frozen=True, slots=True)
class OutputPathEdited:
    """Change the requested EPUB destination."""

    output_path: str


@dataclass(frozen=True, slots=True)
class ExportRequested:
    """Start an export, optionally after an explicit replacement confirmation."""

    output_path: str
    replace_existing: bool = False


@dataclass(frozen=True, slots=True)
class CancelRequested:
    """Request cancellation of the active operation."""


@dataclass(frozen=True, slots=True)
class RetryRequested:
    """Retry the last failed operation."""


@dataclass(frozen=True, slots=True)
class RelinkRequested:
    """Select a replacement PDF for a missing or moved source."""

    source_path: str


@dataclass(frozen=True, slots=True)
class ReanalyzeRequested:
    """Start analysis again for the active source."""


@dataclass(frozen=True, slots=True)
class OpenCompletedFileRequested:
    """Open the completed EPUB with the platform shell."""


@dataclass(frozen=True, slots=True)
class OpenCompletedFolderRequested:
    """Open the folder containing the completed EPUB."""


@dataclass(frozen=True, slots=True)
class CloseRequested:
    """Request a close after pending draft state is handled."""


type UiEvent = (
    ImportRequested
    | MetadataEdited
    | ClassificationEdited
    | ChapterAddRequested
    | ChapterRemoveRequested
    | ChapterRenameRequested
    | ChapterReorderRequested
    | ChapterStartRequested
    | ChapterUpdateRequested
    | OutputPathEdited
    | ExportRequested
    | CancelRequested
    | RetryRequested
    | RelinkRequested
    | ReanalyzeRequested
    | OpenCompletedFileRequested
    | OpenCompletedFolderRequested
    | CloseRequested
)


# ---------------------------------------------------------------------------
# Dependency-injection protocols


class CancellationToken(Protocol):
    """Read-only cancellation contract passed to facade operations."""

    @property
    def is_cancelled(self) -> bool:
        """Return whether cancellation has been requested."""

    def raise_if_cancelled(self) -> None:
        """Raise an operation-specific cancellation exception if needed."""


class ProgressReporter(Protocol):
    """Sink for progress values produced off the GUI thread."""

    def report(self, update: ProgressEvent) -> None:
        """Publish one immutable progress event."""


class OperationHandle(Protocol):
    """Cancellation handle returned by the injected scheduler."""

    @property
    def done(self) -> bool:
        """Return whether the operation reached a terminal callback."""

    def cancel(self) -> bool:
        """Request cooperative cancellation."""


ResultType = TypeVar("ResultType")
type OperationCallable[ResultT] = Callable[[CancellationToken, ProgressReporter], ResultT]
type StateListener = Callable[[UiState], None]


class OperationScheduler(Protocol):
    """Schedule synchronous facade work away from the GUI thread.

    Implementations must deliver callbacks on the GUI thread.  A composition
    root may adapt the repository's Qt task runner or another worker system to
    this intentionally small UI contract.
    """

    def submit(
        self,
        operation: OperationCallable[ResultType],
        *,
        on_progress: Callable[[ProgressEvent], None],
        on_result: Callable[[ResultType], None],
        on_error: Callable[[TaskFailure], None],
        on_cancelled: Callable[[], None],
    ) -> OperationHandle:
        """Start one operation and return a handle that supports cancellation."""


class ConversionFacade(Protocol):
    """Application-facing facade injected into the desktop UI."""

    def analyze(
        self,
        source_path: str,
        *,
        progress: ProgressReporter,
        cancellation: CancellationToken,
    ) -> AnalysisOutput:
        """Analyze one PDF and return its presentation snapshot."""

    def update_metadata(self, project: object, metadata: MetadataForm) -> ProjectView:
        """Return a project snapshot with edited metadata."""

    def update_page_classification(
        self,
        project: object,
        page_index: int,
        classification: Classification,
    ) -> ProjectView:
        """Return a project snapshot with one classification override."""

    def add_chapter(
        self,
        project: object,
        title: str,
        start_page_index: int,
        end_page_index: int,
        level: int,
    ) -> ProjectView:
        """Return a project snapshot with one added chapter."""

    def remove_chapter(self, project: object, chapter_id: str) -> ProjectView:
        """Return a project snapshot without one chapter."""

    def rename_chapter(self, project: object, chapter_id: str, title: str) -> ProjectView:
        """Return a project snapshot with one chapter renamed."""

    def reorder_chapter(self, project: object, chapter_id: str, new_index: int) -> ProjectView:
        """Return a project snapshot with chapters reordered."""

    def assign_chapter_start(
        self,
        project: object,
        chapter_id: str,
        start_page_index: int,
    ) -> ProjectView:
        """Return a project snapshot with one chapter start reassigned."""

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
        """Return a snapshot with one complete chapter definition replaced."""

    def preview_structure(self, project: object) -> Sequence[StructureItem]:
        """Return the deterministic EPUB member structure for preview."""

    def output_exists(self, output_path: str) -> bool:
        """Return whether an output destination already exists."""

    def export(
        self,
        project: object,
        output_path: str,
        *,
        replace_existing: bool,
        progress: ProgressReporter,
        cancellation: CancellationToken,
    ) -> ExportOutput:
        """Export one project to a destination using the injected adapters."""

    def save_draft(self, project: object) -> None:
        """Persist the current project as recoverable draft state."""

    def relink_source(
        self,
        project: object,
        source_path: str,
        *,
        progress: ProgressReporter,
        cancellation: CancellationToken,
    ) -> ProjectView:
        """Relink a project to a selected source without performing analysis."""


class ExternalOpener(Protocol):
    """Platform shell boundary for completed-file actions."""

    def open_file(self, path: str) -> None:
        """Open a file with the platform's default application."""

    def open_folder(self, path: str) -> None:
        """Open a directory in the platform file manager."""


class CloseResult(StrEnum):
    """Result of a close request made while autosave may be pending."""

    READY = "ready"
    WAITING = "waiting"
    BLOCKED = "blocked"


__all__ = [
    "AnalysisOutput",
    "AutosaveState",
    "CancelRequested",
    "CancellationToken",
    "ChapterAddRequested",
    "ChapterRemoveRequested",
    "ChapterRenameRequested",
    "ChapterReorderRequested",
    "ChapterStartRequested",
    "ChapterUpdateRequested",
    "ChapterView",
    "Classification",
    "CloseRequested",
    "CloseResult",
    "ConversionFacade",
    "DropValidation",
    "ErrorAction",
    "ErrorView",
    "ExportOutput",
    "ExportRequested",
    "ExternalOpener",
    "ImportRequested",
    "MetadataEdited",
    "MetadataForm",
    "OpenCompletedFileRequested",
    "OpenCompletedFolderRequested",
    "OperationCallable",
    "OperationHandle",
    "OperationKind",
    "OperationScheduler",
    "OperationStatus",
    "OutputPathEdited",
    "PageReviewItem",
    "ProgressEvent",
    "ProgressReporter",
    "ProgressView",
    "ProjectView",
    "ReanalyzeRequested",
    "RelinkRequested",
    "RetryRequested",
    "StateListener",
    "StructureItem",
    "TaskFailure",
    "ThumbnailView",
    "UiEvent",
    "UiScreen",
    "UiState",
    "ValidationView",
    "WarningView",
]
