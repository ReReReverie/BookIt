"""Application-owned paths below the Windows local application-data root."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from .secure_directories import (
    DirectoryCreationHook,
    SecureDirectoryError,
    TrustedDirectory,
    ensure_descendant_directories,
    ensure_descendant_directory,
)

DEFAULT_APPLICATION_NAME: Final[str] = "PDFToEPUBConverter"
PROJECTS_DIRECTORY_NAME: Final[str] = "projects"
CACHE_DIRECTORY_NAME: Final[str] = "cache"
TEMP_DIRECTORY_NAME: Final[str] = "temp"


class ApplicationPathError(RuntimeError):
    """Raised when an application path cannot be resolved safely."""


@dataclass(frozen=True, slots=True)
class ApplicationPaths:
    """Resolve project, cache, and temporary directories for the application.

    ``local_app_data`` is injectable so tests and portable deployments do not
    need to modify the process environment.  When omitted, the value is read
    from ``LOCALAPPDATA`` exactly once during construction.
    """

    local_app_data: Path
    application_name: str = DEFAULT_APPLICATION_NAME
    directory_creation_hook: DirectoryCreationHook | None = None
    _trusted_root: TrustedDirectory = field(init=False, repr=False, compare=False)

    def __init__(
        self,
        local_app_data: str | os.PathLike[str] | None = None,
        application_name: str = DEFAULT_APPLICATION_NAME,
        *,
        directory_creation_hook: DirectoryCreationHook | None = None,
    ) -> None:
        if local_app_data is None:
            configured_root = os.environ.get("LOCALAPPDATA")
            if not configured_root:
                raise ApplicationPathError(
                    "LOCALAPPDATA is not set; provide local_app_data explicitly"
                )
            local_app_data = configured_root

        root = Path(local_app_data).expanduser()
        if not root.is_absolute():
            raise ApplicationPathError("local_app_data must be an absolute path")
        _validate_directory_name(application_name, "application_name")
        try:
            trusted_root = TrustedDirectory.capture(root)
        except (OSError, SecureDirectoryError) as error:
            raise ApplicationPathError(str(error)) from error
        object.__setattr__(self, "local_app_data", trusted_root.path)
        object.__setattr__(self, "application_name", application_name)
        object.__setattr__(self, "directory_creation_hook", directory_creation_hook)
        object.__setattr__(self, "_trusted_root", trusted_root)

    @property
    def application_root(self) -> Path:
        """Return the application root below ``LOCALAPPDATA``."""

        return self.local_app_data / self.application_name

    @property
    def root(self) -> Path:
        """Short alias for :attr:`application_root`."""

        return self.application_root

    @property
    def base_dir(self) -> Path:
        """Compatibility alias for the application root."""

        return self.application_root

    @property
    def projects_dir(self) -> Path:
        """Return the committed-projects parent directory."""

        return self.application_root / PROJECTS_DIRECTORY_NAME

    @property
    def cache_dir(self) -> Path:
        """Return the application cache directory."""

        return self.application_root / CACHE_DIRECTORY_NAME

    @property
    def temp_dir(self) -> Path:
        """Return the application temporary-workspace parent directory."""

        return self.application_root / TEMP_DIRECTORY_NAME

    @property
    def projects(self) -> Path:
        """Alias for :attr:`projects_dir`."""

        return self.projects_dir

    @property
    def cache(self) -> Path:
        """Alias for :attr:`cache_dir`."""

        return self.cache_dir

    @property
    def temp(self) -> Path:
        """Alias for :attr:`temp_dir`."""

        return self.temp_dir

    def project_dir(self, project_id: str) -> Path:
        """Return one project directory after rejecting traversal components."""

        _validate_directory_name(project_id, "project_id")
        return self.projects_dir / project_id

    def ensure_directories(self) -> None:
        """Create application directories below an existing LOCALAPPDATA root.

        The root itself must already exist so it can be pinned before any
        filesystem mutation occurs.
        """

        relative_paths = (
            (self.application_name, PROJECTS_DIRECTORY_NAME),
            (self.application_name, CACHE_DIRECTORY_NAME),
            (self.application_name, TEMP_DIRECTORY_NAME),
        )
        try:
            ensure_descendant_directories(
                self._trusted_root,
                relative_paths,
                before_create=self.directory_creation_hook,
            )
        except (OSError, SecureDirectoryError) as error:
            raise ApplicationPathError(str(error)) from error

    def ensure_project_dir(self, project_id: str) -> Path:
        """Create and return one project directory."""

        directory = self.project_dir(project_id)
        self._ensure_directory(directory)
        return directory

    def _ensure_directory(self, directory: Path) -> None:
        try:
            relative_parts = directory.relative_to(self.local_app_data).parts
            ensure_descendant_directory(
                self._trusted_root,
                relative_parts,
                before_create=self.directory_creation_hook,
            )
        except (OSError, SecureDirectoryError, ValueError) as error:
            raise ApplicationPathError(str(error)) from error

    @classmethod
    def from_environment(
        cls,
        *,
        application_name: str = DEFAULT_APPLICATION_NAME,
    ) -> ApplicationPaths:
        """Build paths from ``LOCALAPPDATA`` with an explicit error if absent."""

        return cls(application_name=application_name)


AppPaths = ApplicationPaths


def _validate_directory_name(value: str, field_name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ApplicationPathError(f"{field_name} must be a non-empty string")
    if value in {".", ".."} or "\x00" in value:
        raise ApplicationPathError(f"{field_name} is not a safe directory name")
    if Path(value).name != value:
        raise ApplicationPathError(f"{field_name} must not contain path separators")
    if any(character in value for character in '<>:"/\\|?*'):
        raise ApplicationPathError(f"{field_name} contains invalid Windows path characters")
    if value.endswith((" ", ".")):
        raise ApplicationPathError(f"{field_name} must not end with a space or period")


def get_application_paths(
    local_app_data: str | os.PathLike[str] | None = None,
    *,
    application_name: str = DEFAULT_APPLICATION_NAME,
) -> ApplicationPaths:
    """Return injectable application paths for composition roots and tests."""

    return ApplicationPaths(local_app_data, application_name)


application_paths = get_application_paths
