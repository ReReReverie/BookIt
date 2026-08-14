"""Offline PySide6 desktop user interface.

The controller and immutable view models are importable without PySide6 so
composition code and headless tests can run on machines that do not have a
desktop environment.  Constructing a widget raises ``QtUnavailableError``
with an actionable installation message when the optional dependency is
missing.
"""

from . import models as _models
from .controller import MainWindowController
from .models import *
from .qt_compat import QT_AVAILABLE, QtUnavailableError, require_qt
from .widgets import MainWindow, create_main_window

__all__ = [
    "MainWindow",
    "MainWindowController",
    "QT_AVAILABLE",
    "QtUnavailableError",
    "create_main_window",
    "require_qt",
] + _models.__all__
