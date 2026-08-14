"""Safe Windows ShellExecute helpers for opening files and folders."""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from pathlib import Path


class ExternalOpenError(RuntimeError):
    """Base error for a failed request to open a local path."""


class PlatformNotSupportedError(ExternalOpenError):
    """Raised when a Windows-only open operation is requested elsewhere."""


class PathNotFoundError(ExternalOpenError):
    """Raised when the requested file or folder does not exist."""


class PathTypeError(ExternalOpenError):
    """Raised when a file helper receives a folder or vice versa."""


class ShellExecuteError(ExternalOpenError):
    """Raised when Windows rejects a ShellExecute request."""

    def __init__(self, path: Path, return_code: int) -> None:
        self.path = path
        self.return_code = return_code
        description = _SHELL_EXECUTE_ERRORS.get(
            return_code,
            f"Windows ShellExecuteW returned code {return_code}",
        )
        super().__init__(f"could not open {path}: {description}")


_SHELL_EXECUTE_ERRORS = {
    2: "the file was not found",
    3: "the path was not found",
    5: "access was denied",
    8: "there was not enough memory",
    11: "the executable file was invalid",
    26: "a sharing violation occurred",
    27: "the file association was incomplete",
    28: "the DDE request timed out",
    29: "the DDE request failed",
    30: "the DDE request was busy",
    31: "there was no file association",
    32: "the DLL required by the executable could not be loaded",
}
_SW_SHOWNORMAL = 1


def open_file(path: str | os.PathLike[str]) -> None:
    """Open one existing file with its registered Windows application."""

    file_path = _require_existing_path(path, expected="file")
    if not file_path.is_file():
        raise PathTypeError(f"expected a file, received: {file_path}")
    _shell_execute(file_path)


def open_folder(path: str | os.PathLike[str]) -> None:
    """Open one existing directory in Windows Explorer."""

    folder_path = _require_existing_path(path, expected="folder")
    if not folder_path.is_dir():
        raise PathTypeError(f"expected a folder, received: {folder_path}")
    _shell_execute(folder_path)


def _require_existing_path(path: str | os.PathLike[str], *, expected: str) -> Path:
    try:
        candidate = Path(path).expanduser()
    except (TypeError, ValueError) as error:
        raise ExternalOpenError(f"invalid {expected} path") from error
    if not str(candidate):
        raise ExternalOpenError(f"{expected} path must not be empty")
    if not candidate.exists():
        raise PathNotFoundError(f"{expected} does not exist: {candidate}")
    return candidate


def _shell_execute(path: Path) -> None:
    if sys.platform != "win32":
        raise PlatformNotSupportedError(
            "opening local paths through Windows ShellExecuteW is only supported on Windows"
        )

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell_execute = shell32.ShellExecuteW
    shell_execute.argtypes = [
        wintypes.HWND,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.c_int,
    ]
    shell_execute.restype = wintypes.HINSTANCE
    return_code = int(
        shell_execute(
            None,
            "open",
            str(path),
            None,
            str(path.parent),
            _SW_SHOWNORMAL,
        )
    )
    if return_code <= 32:
        raise ShellExecuteError(path, return_code)


open_file_with_default_application = open_file
open_folder_in_explorer = open_folder
