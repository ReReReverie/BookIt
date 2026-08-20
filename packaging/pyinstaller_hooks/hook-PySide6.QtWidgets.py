"""Selective PySide6.QtWidgets hook for the Windows one-folder bundle.

The shared helper calls ``add_qt6_dependencies`` before applying the audited
plugin and translation filters.
"""

from pathlib import Path
from runpy import run_path

from PyInstaller.utils.hooks.qt import add_qt6_dependencies

_helper = run_path(str(Path(__file__).with_name("_selective_qt_hook.py")))
hiddenimports, binaries, datas = _helper["filter_results"](*add_qt6_dependencies(__file__))
