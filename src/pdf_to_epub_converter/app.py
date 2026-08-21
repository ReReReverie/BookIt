"""Composition root for the offline PDF-to-EPUB desktop application."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .infrastructure.external_open import open_file, open_folder
from .infrastructure.paths import ApplicationPathError, ApplicationPaths
from .persistence.filesystem import LocalProjectRepository
from .ui.controller import MainWindowController
from .ui.qt_compat import QtUnavailableError, require_qt


class ApplicationStartupError(RuntimeError):
    """Raised when the desktop application cannot be composed safely."""


class ApplicationNotReadyError(ApplicationStartupError):
    """Compatibility name for the former non-runnable composition root."""


@dataclass(slots=True)
class ApplicationRuntime:
    """Composed objects whose lifetime is owned by the Qt application."""

    qt_application: Any
    window: Any
    controller: MainWindowController
    facade: Any
    scheduler: Any
    repository: Any
    paths: ApplicationPaths
    _closed: bool = False

    @property
    def application(self) -> Any:
        """Compatibility alias for callers that use ``runtime.application``."""

        return self.qt_application

    def close(self) -> None:
        """Stop accepting work and wait for worker cleanup after Qt exits."""

        if self._closed:
            return
        self._closed = True
        close = getattr(self.scheduler, "close", None)
        if callable(close):
            close(wait=True)


class _ExternalOpener:
    """Inject the platform shell helpers without coupling the UI to Win32."""

    def open_file(self, path: str) -> None:
        open_file(path)

    def open_folder(self, path: str) -> None:
        open_folder(path)


def _application_icon_path() -> Path:
    """Return the icon shipped beside the application package."""

    return Path(__file__).resolve().parent / "assets" / "app_icon.png"


def build_application(
    arguments: Sequence[str] | None = None,
    *,
    paths: ApplicationPaths | None = None,
    repository: Any | None = None,
    analyzer: Any | None = None,
    exporter: Any | None = None,
    validator: Any | None = None,
    scheduler: Any | None = None,
    opener: Any | None = None,
) -> ApplicationRuntime:
    """Compose QApplication, adapters, facade, controller, and main window.

    Dependencies are injectable for headless composition tests.  The normal
    executable path supplies the concrete local filesystem, PDF, EPUB, and Qt
    adapters without creating any network or account integrations.
    """

    try:
        require_qt()
    except QtUnavailableError as error:
        raise ApplicationNotReadyError(str(error)) from error

    try:
        from PySide6 import QtGui, QtWidgets
    except ImportError as error:  # pragma: no cover - covered by startup guard
        raise ApplicationNotReadyError(
            "PySide6 could not be imported; install the desktop dependencies "
            'with `python -m pip install -e ".[dev]"`.'
        ) from error

    resolved_paths = paths
    if resolved_paths is None:
        try:
            resolved_paths = ApplicationPaths.from_environment()
        except ApplicationPathError as error:
            raise ApplicationStartupError(
                f"Could not initialize local application storage: {error}"
            ) from error
    try:
        resolved_paths.ensure_directories()
    except ApplicationPathError as error:
        raise ApplicationStartupError(
            f"Could not initialize local project directories under "
            f"{resolved_paths.application_root}: {error}"
        ) from error

    qt_application: Any = QtWidgets.QApplication.instance()
    if qt_application is None:
        qt_arguments = [sys.argv[0], *(list(arguments) if arguments is not None else sys.argv[1:])]
        qt_application = QtWidgets.QApplication(qt_arguments)

    icon_path = _application_icon_path()
    if icon_path.is_file():
        application_icon = QtGui.QIcon(str(icon_path))
        if not application_icon.isNull():
            qt_application.setWindowIcon(application_icon)

    created_scheduler: Any | None = None
    try:
        if repository is None:
            repository = LocalProjectRepository(projects_root=resolved_paths.projects_dir)

        if analyzer is None or exporter is None or validator is None:
            try:
                from .analysis.pdf_analyzer import PdfProjectAnalyzer
                from .epub.exporter import EpubExporter
                from .epub.validator import EpubStructuralValidator
            except ImportError as error:
                raise ApplicationStartupError(
                    "A PDF/EPUB runtime dependency is unavailable. Install the "
                    'project dependencies with `python -m pip install -e ".[dev]"`.'
                ) from error
            analyzer = analyzer if analyzer is not None else PdfProjectAnalyzer()
            exporter = exporter if exporter is not None else EpubExporter()
            validator = validator if validator is not None else EpubStructuralValidator()

        if scheduler is None:
            from .application.scheduler import QtOperationScheduler

            scheduler = QtOperationScheduler()
            created_scheduler = scheduler

        if opener is None:
            opener = _ExternalOpener()

        from .application.facade import ApplicationFacade
        from .ui.widgets import create_main_window

        facade = ApplicationFacade(repository, analyzer, exporter, validator)
        controller = MainWindowController(facade, scheduler, opener=opener)
        resumed = facade.resume_project()
        if resumed is not None:
            controller.restore_project(resumed)
        window = create_main_window(controller)
        window.show()
        return ApplicationRuntime(
            qt_application=qt_application,
            window=window,
            controller=controller,
            facade=facade,
            scheduler=scheduler,
            repository=repository,
            paths=resolved_paths,
        )
    except ApplicationStartupError:
        if created_scheduler is not None:
            created_scheduler.close(wait=True)
        raise
    except Exception as error:
        if created_scheduler is not None:
            created_scheduler.close(wait=True)
        raise ApplicationStartupError(
            f"Could not start the PDF-to-EPUB application: {error}"
        ) from error


def main(arguments: Sequence[str] | None = None) -> int:
    """Run the Qt event loop and return a process exit code."""

    runtime: ApplicationRuntime | None = None
    try:
        runtime = build_application(sys.argv[1:] if arguments is None else arguments)
        return int(runtime.qt_application.exec())
    except ApplicationStartupError as error:
        print(f"PDF-to-EPUB Converter could not start: {error}", file=sys.stderr)
        return 2
    finally:
        if runtime is not None:
            runtime.close()


if __name__ == "__main__":
    raise SystemExit(main())
