"""Install an opt-in, packaging-only clean exit for the smoke test.

The application intentionally owns its normal Qt event-loop lifetime. The
hook is active only when the smoke-test environment variable is set, so a
normal portable launch is unaffected. Patching the Qt wrapper here keeps the
source composition root unchanged while allowing an automated launch to exit
through QApplication.quit rather than being force-killed.
"""

from __future__ import annotations

import os
from typing import Any


_SMOKE_TEST_ENVIRONMENT_VARIABLE = "PDF_TO_EPUB_CONVERTER_SMOKE_TEST"
_SMOKE_TEST_TIMEOUT_ENVIRONMENT_VARIABLE = "PDF_TO_EPUB_CONVERTER_SMOKE_TIMEOUT_MS"


def _install_smoke_exit() -> None:
    if os.environ.get(_SMOKE_TEST_ENVIRONMENT_VARIABLE) != "1":
        return

    try:
        from PySide6 import QtCore, QtWidgets
    except ImportError as error:  # pragma: no cover - exercised by the bundle
        raise RuntimeError("The packaged Qt runtime could not be imported") from error

    original_exec = QtWidgets.QApplication.exec
    if getattr(original_exec, "_pdf_to_epub_smoke_wrapped", False):
        return

    try:
        timeout_ms = max(
            250,
            int(os.environ.get(_SMOKE_TEST_TIMEOUT_ENVIRONMENT_VARIABLE, "1800")),
        )
    except ValueError as error:
        raise RuntimeError(
            f"{_SMOKE_TEST_TIMEOUT_ENVIRONMENT_VARIABLE} must be an integer"
        ) from error

    def exec_with_clean_smoke_exit(*args: Any, **kwargs: Any) -> int:
        del args, kwargs
        application = QtWidgets.QApplication.instance()
        if application is None:
            raise RuntimeError("The smoke-test QApplication instance is unavailable")
        QtCore.QTimer.singleShot(timeout_ms, application.quit)
        # QApplication.exec is exposed as a static Qt method in PySide6; the
        # source calls it through an instance, but it still accepts no self.
        return int(original_exec())

    exec_with_clean_smoke_exit._pdf_to_epub_smoke_wrapped = True  # type: ignore[attr-defined]
    QtWidgets.QApplication.exec = exec_with_clean_smoke_exit  # type: ignore[method-assign]


_install_smoke_exit()
