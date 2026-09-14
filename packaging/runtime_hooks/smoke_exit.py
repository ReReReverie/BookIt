"""Opt-in startup and Qt capability checks for the packaged smoke test."""

from __future__ import annotations

import base64
import builtins
import os
import sys
from typing import Any

_SMOKE_ENV = "PDF_TO_EPUB_CONVERTER_SMOKE_TEST"
_TIMEOUT_ENV = "PDF_TO_EPUB_CONVERTER_SMOKE_TIMEOUT_MS"
_WRAPPED_MARKER = "_pdf_to_epub_smoke_wrapped"

# One-pixel fixtures keep this hook self-contained; no source/workspace file
# is consulted by the packaged process.
_PNG_FIXTURE = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c63f8cfc0f01f00050001ff89993d1d0000000049454e44ae426082"
)
_JPEG_BASE64 = (
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAMCAgMCAgMDAwMEAwMEBQgFBQQEBQoHBwYIDAoMDAsKCwsNDhIQDQ4RDgsLEBYQ"
    "ERMUFRUVDA8XGBYUGBIUFRT/2wBDAQMEBAUEBQkFBQkUDQsNFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQU"
    "FBQUFBQUFBQUFBQUFBT/wAARCAABAAEDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAA"
    "AgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6"
    "Q0RFRkdISUpTVFVWV1hZWmNkZWZnaG1qc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXG"
    "x8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD50ooor8MP9Uz/2Q=="
)
_JPEG_FIXTURE = base64.b64decode(_JPEG_BASE64)


def _timeout_ms() -> int:
    try:
        return max(250, int(os.environ.get(_TIMEOUT_ENV, "1800")))
    except (TypeError, ValueError) as error:
        raise RuntimeError(f"{_TIMEOUT_ENV} must be an integer number of milliseconds") from error


def _verify_capabilities(application: Any, qt_gui: Any, qt_widgets: Any) -> None:
    platform_name = str(qt_gui.QGuiApplication.platformName()).casefold()
    if platform_name != "offscreen":
        raise RuntimeError(f"Smoke test requires the offscreen Qt platform, got {platform_name!r}")

    for label, fixture in (("PNG", _PNG_FIXTURE), ("JPEG", _JPEG_FIXTURE)):
        image = qt_gui.QImage.fromData(fixture)
        if image.isNull():
            raise RuntimeError(f"Smoke test could not decode the embedded {label} fixture")

    style_names = {str(name).casefold() for name in qt_widgets.QStyleFactory.keys()}  # noqa: SIM118
    if "windowsvista" not in style_names:
        raise RuntimeError("Smoke test requires the WindowsVista Qt style")


def _wrap_qapplication_exec() -> bool:
    """Wrap QApplication.exec once the application has imported all Qt modules."""

    qt_core = sys.modules.get("PySide6.QtCore")
    qt_gui = sys.modules.get("PySide6.QtGui")
    qt_widgets = sys.modules.get("PySide6.QtWidgets")
    if qt_core is None or qt_gui is None or qt_widgets is None:
        return False

    application_class = getattr(qt_widgets, "QApplication", None)
    original_exec = getattr(application_class, "exec", None)
    if application_class is None or original_exec is None:  # pragma: no cover - packaging guard
        raise RuntimeError("Smoke test could not find QApplication.exec in packaged PySide6")
    if getattr(original_exec, _WRAPPED_MARKER, False):
        return True
    timeout_ms = _timeout_ms()

    def exec_with_smoke_checks(*args: Any, **kwargs: Any) -> int:
        del args, kwargs
        application = application_class.instance()
        if application is None:
            raise RuntimeError("Smoke test requires an active QApplication instance")
        _verify_capabilities(application, qt_gui, qt_widgets)
        qt_core.QTimer.singleShot(timeout_ms, application.quit)
        return int(original_exec())

    setattr(exec_with_smoke_checks, _WRAPPED_MARKER, True)
    application_class.exec = exec_with_smoke_checks  # type: ignore[method-assign]
    return True


def _install_smoke_exit() -> None:
    if os.environ.get(_SMOKE_ENV) != "1":
        return

    # This runtime hook is ordered before PyInstaller's pyi_rth_pyside6.py.
    # Do not import PySide6 here: wait until the application's normal imports
    # run after all PySide6 runtime hooks have configured DLL search paths.
    original_import = builtins.__import__

    def import_with_smoke(*args: Any, **kwargs: Any) -> Any:
        result = original_import(*args, **kwargs)
        if _wrap_qapplication_exec():
            builtins.__import__ = original_import
        return result

    builtins.__import__ = import_with_smoke
    if _wrap_qapplication_exec():
        builtins.__import__ = original_import


_install_smoke_exit()
