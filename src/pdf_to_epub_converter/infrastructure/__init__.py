"""Shared infrastructure for the PySide6 application boundary.

All exports except the task runner are standard-library based.  Importing this
package therefore remains safe in test environments where PySide6 is absent;
the Qt adapter exposes :func:`qt_available` and raises a focused
``QtUnavailableError`` when used without the optional runtime.
"""

from .cancellation import (
    CancellationSource,
    CancellationToken,
    CancellationTokenSource,
    CancellationTokenView,
    ThreadSafeCancellationToken,
    is_cancellation_token,
)
from .external_open import (
    ExternalOpenError,
    PathNotFoundError,
    PathTypeError,
    PlatformNotSupportedError,
    ShellExecuteError,
    open_file,
    open_file_with_default_application,
    open_folder,
    open_folder_in_explorer,
)
from .filenames import (
    FilenameError,
    is_windows_reserved_name,
    sanitize_filename,
    sanitize_filename_for_windows,
    suggest_epub_filename,
    suggested_epub_filename,
    suggested_epub_path,
)
from .paths import (
    ApplicationPathError,
    ApplicationPaths,
    AppPaths,
    application_paths,
    get_application_paths,
)
from .progress import (
    AggregatedProgress,
    AnalysisProgressAggregator,
    ExportProgressAggregator,
    MonotonicProgressAggregator,
    ProgressAggregator,
    monotonic_update,
)
from .task_runner import (
    BackgroundTaskRunner,
    QtUnavailableError,
    TaskCancelled,
    TaskError,
    TaskExecutionError,
    TaskHandle,
    TaskOperation,
    TaskRunner,
    TaskSignals,
    TaskState,
    WorkerSignals,
    qt_available,
)
from .temp_workspace import (
    SecureTemporaryWorkspace,
    TemporaryWorkspace,
    TemporaryWorkspaceError,
    WorkspaceCleanupError,
    temporary_workspace,
)

__all__ = [
    "AggregatedProgress",
    "AnalysisProgressAggregator",
    "AppPaths",
    "ApplicationPathError",
    "ApplicationPaths",
    "BackgroundTaskRunner",
    "CancellationSource",
    "CancellationToken",
    "CancellationTokenSource",
    "CancellationTokenView",
    "ExportProgressAggregator",
    "ExternalOpenError",
    "FilenameError",
    "MonotonicProgressAggregator",
    "PathNotFoundError",
    "PathTypeError",
    "PlatformNotSupportedError",
    "ProgressAggregator",
    "QtUnavailableError",
    "SecureTemporaryWorkspace",
    "ShellExecuteError",
    "TaskCancelled",
    "TaskError",
    "TaskExecutionError",
    "TaskHandle",
    "TaskOperation",
    "TaskRunner",
    "TaskSignals",
    "TaskState",
    "TemporaryWorkspace",
    "TemporaryWorkspaceError",
    "ThreadSafeCancellationToken",
    "WorkerSignals",
    "WorkspaceCleanupError",
    "application_paths",
    "get_application_paths",
    "is_cancellation_token",
    "is_windows_reserved_name",
    "monotonic_update",
    "open_file",
    "open_file_with_default_application",
    "open_folder",
    "open_folder_in_explorer",
    "qt_available",
    "sanitize_filename",
    "sanitize_filename_for_windows",
    "suggest_epub_filename",
    "suggested_epub_filename",
    "suggested_epub_path",
    "temporary_workspace",
]
