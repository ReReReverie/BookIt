"""Secure temporary workspaces with deterministic cleanup."""

from __future__ import annotations

import os
import shutil
import stat
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal, Self

from .secure_directories import (
    DirectoryCleanupHook,
    DirectoryCreationHook,
    SecureDirectoryError,
    TrustedDirectory,
    create_unique_directory,
    quarantine_directory,
    write_file_bytes,
)


class TemporaryWorkspaceError(RuntimeError):
    """Raised when a temporary workspace cannot be created or used safely."""


class WorkspaceCleanupError(TemporaryWorkspaceError):
    """Raised when a workspace cannot be removed after an operation."""


class TemporaryWorkspace:
    """Own one unique directory and remove it when its context exits.

    The parent directory is application-owned and can be injected through
    :class:`ApplicationPaths.temp_dir`.  The generated child directory is
    never reused. The parent identity is captured during construction and must
    still match for creation, writes, and cleanup. Lexical path helpers are for
    display and non-mutating interoperability only.
    """

    def __init__(
        self,
        parent_dir: str | os.PathLike[str],
        *,
        prefix: str = "pdf-to-epub-",
        directory_creation_hook: DirectoryCreationHook | None = None,
        directory_cleanup_hook: DirectoryCleanupHook | None = None,
    ) -> None:
        parent = Path(parent_dir).expanduser()
        if not parent.is_absolute():
            raise TemporaryWorkspaceError("workspace parent must be an absolute path")
        _validate_workspace_prefix(prefix)
        try:
            trusted_parent = TrustedDirectory.capture(parent)
        except (OSError, SecureDirectoryError) as error:
            raise TemporaryWorkspaceError(str(error)) from error
        self._parent_dir = trusted_parent.path
        self._trusted_parent = trusted_parent
        self._prefix = prefix
        self._directory_creation_hook = directory_creation_hook
        self._directory_cleanup_hook = directory_cleanup_hook
        self._path: Path | None = None
        self._trusted_workspace: TrustedDirectory | None = None
        self._cleaned = False

    @property
    def path(self) -> Path:
        """Return the workspace location for display and external APIs.

        This naked path is not a safe write capability under same-user path
        replacement. Use :meth:`write_bytes` or :meth:`write_text` for writes.
        """

        if self._path is None:
            raise TemporaryWorkspaceError("workspace has not been entered")
        return self._path

    @property
    def directory(self) -> Path:
        """Location alias with the same limitations as :attr:`path`."""

        return self.path

    def __enter__(self) -> Self:
        if self._path is not None:
            raise TemporaryWorkspaceError("a temporary workspace cannot be entered twice")
        try:
            created_workspace = create_unique_directory(
                self._trusted_parent,
                self._prefix,
                before_create=self._directory_creation_hook,
            )
        except (OSError, SecureDirectoryError) as error:
            raise TemporaryWorkspaceError(
                f"could not create temporary workspace below {self._parent_dir}"
            ) from error
        self._trusted_workspace = created_workspace
        self._path = created_workspace.path
        self._cleaned = False
        return self

    def __exit__(
        self,
        exc_type: object,
        exc_value: object,
        traceback_info: object,
    ) -> Literal[False]:
        try:
            self.cleanup()
        except WorkspaceCleanupError as cleanup_error:
            if exc_value is not None and isinstance(exc_value, BaseException):
                exc_value.add_note(str(cleanup_error))
            else:
                raise
        return False

    def cleanup(self) -> None:
        """Remove the workspace once; repeated cleanup calls are harmless."""

        if self._path is None or self._cleaned:
            return

        workspace = self._path
        trusted_workspace = self._trusted_workspace
        if trusted_workspace is None:
            raise WorkspaceCleanupError("workspace identity is unavailable")
        if not os.path.lexists(workspace):
            self._cleaned = True
            return
        try:
            quarantine_path = quarantine_directory(
                self._trusted_parent,
                trusted_workspace,
                before_quarantine=self._directory_cleanup_hook,
            )
            shutil.rmtree(quarantine_path, onerror=_remove_read_only)
        except (OSError, SecureDirectoryError) as error:
            raise WorkspaceCleanupError(
                f"could not clean temporary workspace {workspace}"
            ) from error
        self._cleaned = True

    def write_bytes(
        self,
        relative_name: str | os.PathLike[str],
        data: bytes,
    ) -> None:
        """Write bytes through the workspace's pinned directory identity."""

        if not isinstance(data, bytes):
            raise TypeError("workspace data must be bytes")
        trusted_workspace = self._require_trusted_workspace()
        relative = _validate_relative_workspace_path(relative_name)
        try:
            write_file_bytes(trusted_workspace, relative.parts, data)
        except (OSError, SecureDirectoryError) as error:
            raise TemporaryWorkspaceError(
                f"could not safely write workspace file {relative}"
            ) from error

    def write_text(
        self,
        relative_name: str | os.PathLike[str],
        text: str,
        *,
        encoding: str = "utf-8",
    ) -> None:
        """Encode and write text through the pinned workspace capability."""

        if not isinstance(text, str):
            raise TypeError("workspace text must be a string")
        self.write_bytes(relative_name, text.encode(encoding))

    def lexical_path_for(self, relative_name: str | os.PathLike[str]) -> Path:
        """Return a lexically contained path for display or non-mutating use.

        The result is deliberately not described as safe for later filesystem
        mutation because a same-user attacker can replace parent paths after
        this method returns.
        """

        relative = _validate_relative_workspace_path(relative_name)
        return self.path / relative

    def path_for(self, relative_name: str | os.PathLike[str]) -> Path:
        """Deprecated lexical-only alias for :meth:`lexical_path_for`."""

        warnings.warn(
            "path_for() is lexical only; use write_bytes() or write_text() for writes",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.lexical_path_for(relative_name)

    def _require_trusted_workspace(self) -> TrustedDirectory:
        if self._trusted_workspace is None:
            raise TemporaryWorkspaceError("workspace has not been entered")
        return self._trusted_workspace

    def __fspath__(self) -> str:
        return os.fspath(self.path)

    def __str__(self) -> str:
        return str(self.path)

    def __truediv__(self, child: str | os.PathLike[str]) -> Path:
        """Return a lexical path only; do not use this result for writes."""

        return self.lexical_path_for(child)


@contextmanager
def temporary_workspace(
    parent_dir: str | os.PathLike[str],
    *,
    prefix: str = "pdf-to-epub-",
) -> Iterator[TemporaryWorkspace]:
    """Yield a :class:`TemporaryWorkspace` and always clean it up."""

    workspace = TemporaryWorkspace(parent_dir, prefix=prefix)
    with workspace:
        yield workspace


def _remove_read_only(
    function: object,
    path: str,
    error_info: tuple[type[BaseException], BaseException, object],
) -> None:
    """Make read-only temporary files removable on Windows, then retry."""

    error = error_info[1]
    if not isinstance(error, PermissionError):
        raise error
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    callable_function = function
    if not callable(callable_function):
        raise error
    callable_function(path)


def _validate_workspace_prefix(prefix: str) -> None:
    """Require a single path component under both POSIX and Windows rules."""

    if not isinstance(prefix, str) or not prefix:
        raise TemporaryWorkspaceError("workspace prefix must be a non-empty string")
    if any(ord(character) < 32 for character in prefix):
        raise TemporaryWorkspaceError("workspace prefix contains a control character")
    if "/" in prefix or "\\" in prefix or prefix in {".", ".."}:
        raise TemporaryWorkspaceError("workspace prefix must be a single filename component")
    windows_prefix = PureWindowsPath(prefix)
    if windows_prefix.drive or windows_prefix.root:
        raise TemporaryWorkspaceError("workspace prefix must not contain a drive or path root")


def _validate_relative_workspace_path(
    relative_name: str | os.PathLike[str],
) -> Path:
    """Validate a child path using native, POSIX, and Windows path semantics."""

    raw_name = os.fspath(relative_name)
    if not isinstance(raw_name, str) or not raw_name:
        raise TemporaryWorkspaceError("workspace path must be a non-empty string")
    if "\x00" in raw_name:
        raise TemporaryWorkspaceError("workspace path contains a null character")

    windows_path = PureWindowsPath(raw_name)
    posix_path = PurePosixPath(raw_name.replace("\\", "/"))
    if windows_path.drive or windows_path.root or posix_path.is_absolute():
        raise TemporaryWorkspaceError("workspace paths must be relative")
    if any(":" in component for component in posix_path.parts):
        raise TemporaryWorkspaceError("workspace path components must not contain a colon")
    if ".." in posix_path.parts:
        raise TemporaryWorkspaceError("workspace path escapes its temporary directory")
    return Path(*posix_path.parts)


SecureTemporaryWorkspace = TemporaryWorkspace
