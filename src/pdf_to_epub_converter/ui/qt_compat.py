"""Optional PySide6 import boundary used by the UI widgets."""

from __future__ import annotations

from typing import Any

QT_AVAILABLE = False
QT_IMPORT_ERROR: ImportError | None = None
QtCore: Any = None
QtGui: Any = None
QtWidgets: Any = None

try:  # PySide6 is optional for importing the controller and view models.
    from PySide6 import QtCore as _QtCore
    from PySide6 import QtGui as _QtGui
    from PySide6 import QtWidgets as _QtWidgets
except ImportError as error:  # pragma: no cover - depends on the host environment
    QT_IMPORT_ERROR = error
else:
    QtCore = _QtCore
    QtGui = _QtGui
    QtWidgets = _QtWidgets
    QT_AVAILABLE = True


class QtUnavailableError(RuntimeError):
    """Raised when a Qt widget is requested without the desktop dependency."""

    def __init__(self) -> None:
        detail = f" ({QT_IMPORT_ERROR})" if QT_IMPORT_ERROR is not None else ""
        super().__init__(
            "PySide6 is required to create the PDF-to-EPUB desktop UI; "
            "install the desktop dependencies before creating a main window"
            f"{detail}"
        )


def require_qt() -> None:
    """Raise an actionable error when a Qt-backed object cannot be created."""

    if not QT_AVAILABLE:
        raise QtUnavailableError()


__all__ = [
    "QT_AVAILABLE",
    "QT_IMPORT_ERROR",
    "QtCore",
    "QtGui",
    "QtUnavailableError",
    "QtWidgets",
    "require_qt",
]
