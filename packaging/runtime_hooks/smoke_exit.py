"""Opt-in startup and Qt capability checks for the packaged smoke test."""

from __future__ import annotations

import base64
import os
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


def _install_smoke_exit() -> None:
    if os.environ.get(_SMOKE_ENV) != "1":
        return

    try:
        from PySide6 import QtCore, QtGui, QtWidgets
    except ImportError as error:  # pragma: no cover - exercised by packaging
        raise RuntimeError("Smoke test could not import the packaged PySide6 Qt modules") from error

    original_exec = QtWidgets.QApplication.exec
    if getattr(original_exec, _WRAPPED_MARKER, False):
        return
    timeout_ms = _timeout_ms()

    def exec_with_smoke_checks(*args: Any, **kwargs: Any) -> int:
        del args, kwargs
        application = QtWidgets.QApplication.instance()
        if application is None:
            raise RuntimeError("Smoke test requires an active QApplication instance")
        _verify_capabilities(application, QtGui, QtWidgets)
        QtCore.QTimer.singleShot(timeout_ms, application.quit)
        return int(original_exec())

    setattr(exec_with_smoke_checks, _WRAPPED_MARKER, True)
    QtWidgets.QApplication.exec = exec_with_smoke_checks  # type: ignore[method-assign]


_install_smoke_exit()
