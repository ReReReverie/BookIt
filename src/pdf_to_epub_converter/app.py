"""Composition root for the offline multi-book PDF-to-EPUB desktop app."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .application.queue import QueueApplicationFacade, QueueDependencies
from .domain.contracts import ProjectRepository
from .infrastructure.paths import ApplicationPathError, ApplicationPaths
from .persistence.filesystem import LocalProjectRepository
from .ui.controller import MainWindowController
from .ui.qt_compat import QtUnavailableError, require_qt


class ApplicationStartupError(RuntimeError):
    """Raised when the desktop application cannot be composed safely."""


class ApplicationNotReadyError(ApplicationStartupError):
    """Compatibility name for the former non-runnable composition root."""


def clear_persisted_projects(repository: ProjectRepository) -> tuple[str, ...]:
    """Clear interrupted conversion-session state owned by ``repository``.

    Startup cleanup intentionally happens before the first window is shown.
    Repository deletion is scoped to BookIt's own project tree, so source PDFs
    and user-selected EPUB destinations remain untouched.
    """

    project_ids = tuple(repository.list_project_ids())
    for project_id in project_ids:
        repository.delete(project_id)
    return project_ids


@dataclass(slots=True)
class ApplicationRuntime:
    """Composed objects whose lifetime is owned by the Qt application."""

    qt_application: Any
    window: Any
    controller: MainWindowController
    facade: QueueApplicationFacade
    scheduler: Any
    repository: Any
    paths: ApplicationPaths
    _closed: bool = False

    @property
    def application(self) -> Any:
        """Compatibility alias for callers that use ``runtime.application``."""

        return self.qt_application

    @property
    def queue(self) -> QueueApplicationFacade:
        """Readable alias for the user-facing queue facade."""

        return self.facade

    def close(self) -> None:
        """Cooperatively close the queue, then stop scheduler resources."""

        if self._closed:
            return
        self._closed = True
        try:
            try:
                self.controller.close(wait=True)
            finally:
                close_scheduler = getattr(self.scheduler, "close", None)
                if callable(close_scheduler):
                    close_scheduler(wait=True)
        finally:
            try:
                clear_persisted_projects(self.repository)
            except Exception as error:  # noqa: BLE001 - report without masking shutdown
                print(
                    "PDF-to-EPUB Converter could not clear the transient session "
                    f"cache on close: {error}",
                    file=sys.stderr,
                )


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
    queue_facade: QueueApplicationFacade | None = None,
) -> ApplicationRuntime:
    """Compose QApplication, queue dependencies, controller, and main window.

    Concrete adapters are imported lazily so headless callers can still import
    the package and inject fakes. ``queue_facade`` is an optional injection
    point for composition tests; normal launches create it from explicit
    ``QueueDependencies``.
    """

    owned_facade: QueueApplicationFacade | None = None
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
            "Could not initialize local project directories under "
            f"{resolved_paths.application_root}: {error}"
        ) from error

    qt_application: Any = QtWidgets.QApplication.instance()
    if qt_application is None:
        qt_arguments = [
            sys.argv[0],
            *(list(arguments) if arguments is not None else sys.argv[1:]),
        ]
        qt_application = QtWidgets.QApplication(qt_arguments)

    icon_path = _application_icon_path()
    if icon_path.is_file():
        application_icon = QtGui.QIcon(str(icon_path))
        if not application_icon.isNull():
            qt_application.setWindowIcon(application_icon)

    try:
        if repository is None:
            repository = LocalProjectRepository(projects_root=resolved_paths.projects_dir)
        try:
            clear_persisted_projects(repository)
        except Exception as error:
            raise ApplicationStartupError(
                "Could not clear the previous conversion session under "
                f"{resolved_paths.projects_dir}: {error}"
            ) from error

        if queue_facade is None:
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

            dependencies = QueueDependencies(
                analyzer=analyzer,
                exporter=exporter,
                validator=validator,
                repository=repository,
            )
            queue_facade = QueueApplicationFacade(dependencies)
            owned_facade = queue_facade

        if scheduler is None:
            # A facade injected by a test may not expose a scheduler. Runtime
            # cleanup still has a stable no-op resource to close.
            scheduler = _NoopScheduler()

        del opener  # the queue workspace has no shell-opening actions

        from .ui.widgets import create_main_window

        controller = MainWindowController(queue_facade)
        window = create_main_window(controller)
        window.show()
        return ApplicationRuntime(
            qt_application=qt_application,
            window=window,
            controller=controller,
            facade=queue_facade,
            scheduler=scheduler,
            repository=repository,
            paths=resolved_paths,
        )
    except ApplicationStartupError:
        _close_startup_facade(owned_facade)
        raise
    except Exception as error:
        _close_startup_facade(owned_facade)
        raise ApplicationStartupError(
            f"Could not start the PDF-to-EPUB application: {error}"
        ) from error


def _close_startup_facade(facade: QueueApplicationFacade | None) -> None:
    """Drain a queue created during startup when window composition fails."""

    if facade is None:
        return
    try:
        facade.close(wait=True)
    except Exception as error:  # noqa: BLE001 - preserve the startup failure
        print(
            f"PDF-to-EPUB Converter could not close its startup queue: {error}",
            file=sys.stderr,
        )


class _NoopScheduler:
    """Fallback resource for an injected facade that owns its own executor."""

    def close(self, *, wait: bool = True) -> None:
        del wait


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
