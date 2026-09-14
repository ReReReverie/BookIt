"""Durable, project-scoped filesystem persistence.

The repository stores one committed snapshot per project.  A snapshot JSON
manifest contains the domain serialization, its revision, and the metadata for
every referenced binary asset.  Asset bytes are immutable files addressed by
``asset_id`` and SHA-256 digest, so a reader for an older snapshot cannot see a
later revision's bytes by accident.

The on-disk layout is intentionally small and private to this adapter::

    <projects-root>/
        .cleanup-orphan-<id>/  # quarantined directory; never traversed in-place
        <project-id>/
            project.json       # committed complete snapshot manifest
            draft.json         # optional incomplete recovery snapshot
            assets/
                <asset-id>/<sha256>.bin
            .staging/<transaction-id>/assets/<asset-id>.bin

``project.json`` and ``draft.json`` are replaced through a same-directory
temporary file, flushed, and then atomically renamed. On Windows,
transaction-critical files and directories are created or renamed relative
to retained native handles; portable platforms use ``os.replace``. Assets are
made durable before the committed manifest is published. Failed transactions
remove their staging directory and any new asset files they promoted when
that can be done without following a replaced directory. Unsafe cleanup is
refused, retained as an orphan, and exposed through repository cleanup
diagnostics; the previous manifest is never edited in place.

On Windows, recursive cleanup never descends through lexical paths.  A
verified directory is moved by its pinned handle to a unique quarantine name
under the verified repository root.  Quarantine removal is intentionally an
out-of-band maintenance concern because safe orphaning is preferable to
following a directory that an untrusted process replaced.

Drafts are deliberately separate from committed snapshots.  They may be
overwritten frequently by an autosave caller and can be discarded with
``clear_draft``.  ``load_snapshot`` never reads a draft.  A draft-only project
directory remains visible to ``list_project_ids`` so a UI can offer recovery.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
from pathlib import Path
from types import TracebackType
from typing import Any, BinaryIO, ClassVar, Self, cast

from ..domain.contracts import (
    AssetIntegrityError,
    AssetNotFoundError,
    CancellationRequested,
    IncompleteProjectError,
    InvalidAssetMetadataError,
    ProjectAssetClosureError,
    ProjectIdentityError,
    ProjectNotFoundError,
    ProjectSnapshot,
    RepositoryError,
    RevisionConflictError,
    SnapshotStateError,
    compute_asset_metadata,
    ensure_project_complete,
    validate_project_asset_closure,
    validate_transaction_commit,
)
from ..domain.models import (
    AssetMetadata,
    ConversionProject,
    OperationErrorCode,
)
from ..domain.serialization import (
    ProjectSerializationError,
    project_from_dict,
    project_to_dict,
)

PROJECT_MANIFEST_VERSION = 1
PROJECT_FILE_NAME = "project.json"
DRAFT_FILE_NAME = "draft.json"
ASSETS_DIRECTORY_NAME = "assets"
STAGING_DIRECTORY_NAME = ".staging"
QUARANTINE_PREFIX = ".cleanup-orphan-"

type PathInput = str | os.PathLike[str]

_IDENTIFIER_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_WINDOWS_RESERVED_NAMES = {
    "aux",
    "con",
    "prn",
    "nul",
    *(f"com{number}" for number in range(1, 10)),
    *(f"lpt{number}" for number in range(1, 10)),
}
_UNSET = object()


class _CommitPublicationState(Enum):
    PREPARING = "preparing"
    PUBLISHED = "published"


def _windows_namespace_key(value: str) -> str:
    """Return the Win32-equivalent key used for project path components."""

    return value.rstrip(" .").casefold()


def default_projects_root() -> Path:
    """Return the Windows application-data location used by default.

    Tests and portable callers should pass ``root=`` to
    :class:`LocalProjectRepository`.  The non-Windows fallback keeps the
    adapter importable in CI while retaining the documented Windows default.
    """

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        base = Path(local_app_data)
    elif os.name == "nt":
        base = Path.home() / "AppData" / "Local"
    else:
        base = Path.home() / ".local" / "share"
    return base / "PDFToEPUBConverter" / "projects"


def _validate_path_component(value: object, field_name: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER_PATTERN.fullmatch(value) is None:
        raise ValueError(
            f"{field_name} must contain only letters, digits, dots, underscores, or hyphens"
        )
    if value != value.rstrip(" ."):
        raise ValueError(f"{field_name} must not end with a dot or space")
    reserved_name_candidate = value.split(".", maxsplit=1)[0].casefold()
    if reserved_name_candidate in _WINDOWS_RESERVED_NAMES:
        raise ValueError(f"{field_name} uses a reserved Windows name")
    return value


def _ensure_non_negative_integer(value: object, field_name: str) -> int:
    if type(value) is not int or value < 0:
        raise RepositoryError(
            f"{field_name} must be a non-negative integer",
            OperationErrorCode.INVALID_METADATA,
        )
    return value


def _ensure_revision_token(value: int | None, field_name: str) -> None:
    if value is not None and (type(value) is not int or value < 0):
        raise RepositoryError(
            f"{field_name} must be None or a non-negative integer",
            OperationErrorCode.INVALID_METADATA,
        )


def _ensure_within(root: Path, candidate: Path) -> None:
    """Reject a path that would escape the repository root."""

    try:
        candidate.resolve(strict=False).relative_to(root.resolve(strict=False))
    except ValueError as error:
        raise RepositoryError(
            f"repository path escapes the configured root: {candidate}",
            OperationErrorCode.INVALID_METADATA,
        ) from error


def _is_link_or_reparse_point(path: Path) -> bool:
    """Return whether a path is a link-like filesystem redirection.

    Windows directory junctions are reparse points but are not consistently
    reported as symbolic links by every supported Python/filesystem pairing.
    Inspecting the file attributes from ``lstat`` covers both forms without
    following the path.
    """

    try:
        path_status = path.lstat()
    except FileNotFoundError:
        return False
    except OSError as error:
        raise RepositoryError(
            f"could not inspect repository path {path}: {error}",
            OperationErrorCode.IO_ERROR,
        ) from error

    if stat.S_ISLNK(path_status.st_mode):
        return True
    file_attributes = getattr(path_status, "st_file_attributes", 0)
    reparse_attribute = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(file_attributes & reparse_attribute)


def _reject_link_or_reparse_point(path: Path, description: str) -> None:
    if _is_link_or_reparse_point(path):
        raise RepositoryError(
            f"refusing to follow link or reparse point for {description}: {path}",
            OperationErrorCode.INVALID_METADATA,
        )


def _reject_link_or_reparse_components(
    root: Path,
    candidate: Path,
    description: str,
) -> None:
    """Reject link-like components from ``root`` through ``candidate``."""

    try:
        relative_path = candidate.relative_to(root)
    except ValueError as error:
        raise RepositoryError(
            f"repository path escapes the configured root: {candidate}",
            OperationErrorCode.INVALID_METADATA,
        ) from error

    current = root
    _reject_link_or_reparse_point(current, description)
    for component in relative_path.parts:
        current = current / component
        _reject_link_or_reparse_point(current, description)


@dataclass(frozen=True, slots=True)
class _WindowsFileIdentity:
    volume_serial_number: int
    file_index: int


@dataclass(frozen=True, slots=True)
class _WindowsPathHandle:
    value: int
    final_path: str
    attributes: int
    identity: _WindowsFileIdentity
    size_bytes: int


class _WindowsFileSystemApi:
    """Small typed boundary around the Win32 handle operations used here."""

    _DELETE = 0x00010000
    _GENERIC_READ = 0x80000000
    _GENERIC_WRITE = 0x40000000
    _SYNCHRONIZE = 0x00100000
    _FILE_READ_ATTRIBUTES = 0x00000080
    _FILE_LIST_DIRECTORY = 0x00000001
    _FILE_ADD_FILE = 0x00000002
    _FILE_ADD_SUBDIRECTORY = 0x00000004
    _FILE_SHARE_READ = 0x00000001
    _FILE_SHARE_WRITE = 0x00000002
    _FILE_SHARE_DELETE = 0x00000004
    _OPEN_EXISTING = 3
    _FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    _FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    _FILE_ATTRIBUTE_DIRECTORY = 0x00000010
    _FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
    _FILE_DISPOSITION_INFO_CLASS = 4
    _FILE_RENAME_INFO_CLASS = 3
    _FILE_ATTRIBUTE_NORMAL = 0x00000080
    _FILE_OPEN = 1
    _FILE_CREATE = 2
    _FILE_OPEN_IF = 3
    _FILE_DIRECTORY_FILE = 0x00000001
    _FILE_NON_DIRECTORY_FILE = 0x00000040
    _FILE_SYNCHRONOUS_IO_NONALERT = 0x00000020
    _FILE_OPEN_REPARSE_POINT = 0x00200000
    _OBJ_CASE_INSENSITIVE = 0x00000040
    _STATUS_OBJECT_NAME_COLLISION = 0xC0000035
    _NT_FILE_RENAME_INFORMATION_CLASS = 10
    _LOCKFILE_EXCLUSIVE_LOCK = 0x00000002
    _FILE_BEGIN = 0

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self._wintypes = wintypes
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class ByHandleFileInformation(ctypes.Structure):
            _fields_ = [
                ("dwFileAttributes", wintypes.DWORD),
                ("ftCreationTime", wintypes.FILETIME),
                ("ftLastAccessTime", wintypes.FILETIME),
                ("ftLastWriteTime", wintypes.FILETIME),
                ("dwVolumeSerialNumber", wintypes.DWORD),
                ("nFileSizeHigh", wintypes.DWORD),
                ("nFileSizeLow", wintypes.DWORD),
                ("nNumberOfLinks", wintypes.DWORD),
                ("nFileIndexHigh", wintypes.DWORD),
                ("nFileIndexLow", wintypes.DWORD),
            ]

        class FileDispositionInformation(ctypes.Structure):
            _fields_ = [("delete_file", wintypes.BOOLEAN)]

        class Overlapped(ctypes.Structure):
            _fields_ = [
                ("internal", ctypes.c_size_t),
                ("internal_high", ctypes.c_size_t),
                ("offset", wintypes.DWORD),
                ("offset_high", wintypes.DWORD),
                ("event", wintypes.HANDLE),
            ]

        class UnicodeString(ctypes.Structure):
            _fields_ = [
                ("length", wintypes.USHORT),
                ("maximum_length", wintypes.USHORT),
                ("buffer", wintypes.LPWSTR),
            ]

        class ObjectAttributes(ctypes.Structure):
            _fields_ = [
                ("length", wintypes.ULONG),
                ("root_directory", wintypes.HANDLE),
                ("object_name", ctypes.POINTER(UnicodeString)),
                ("attributes", wintypes.ULONG),
                ("security_descriptor", wintypes.LPVOID),
                ("security_quality_of_service", wintypes.LPVOID),
            ]

        class IoStatusUnion(ctypes.Union):
            _fields_: ClassVar[Any] = [
                ("status", ctypes.c_long),
                ("pointer", wintypes.LPVOID),
            ]

        class IoStatusBlock(ctypes.Structure):
            _anonymous_ = ("result",)
            _fields_ = [
                ("result", IoStatusUnion),
                ("information", ctypes.c_size_t),
            ]

        class NtFileRenameInformation(ctypes.Structure):
            _fields_ = [
                ("replace_if_exists", wintypes.BOOLEAN),
                ("root_directory", wintypes.HANDLE),
                ("file_name_length", wintypes.ULONG),
                ("file_name", wintypes.WCHAR * 1),
            ]

        self._by_handle_file_information = ByHandleFileInformation
        self._file_disposition_information = FileDispositionInformation
        self._overlapped = Overlapped
        self._unicode_string = UnicodeString
        self._object_attributes = ObjectAttributes
        self._io_status_block = IoStatusBlock
        self._nt_file_rename_information = NtFileRenameInformation

        self._kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        self._kernel32.CreateFileW.restype = wintypes.HANDLE
        self._kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel32.CloseHandle.restype = wintypes.BOOL
        self._kernel32.GetFinalPathNameByHandleW.argtypes = [
            wintypes.HANDLE,
            wintypes.LPWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
        ]
        self._kernel32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
        self._kernel32.GetFileInformationByHandle.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(ByHandleFileInformation),
        ]
        self._kernel32.GetFileInformationByHandle.restype = wintypes.BOOL
        self._kernel32.SetFileInformationByHandle.argtypes = [
            wintypes.HANDLE,
            wintypes.INT,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        self._kernel32.SetFileInformationByHandle.restype = wintypes.BOOL
        self._kernel32.LockFileEx.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(Overlapped),
        ]
        self._kernel32.LockFileEx.restype = wintypes.BOOL
        self._kernel32.UnlockFileEx.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(Overlapped),
        ]
        self._kernel32.UnlockFileEx.restype = wintypes.BOOL
        self._kernel32.ReadFile.argtypes = [
            wintypes.HANDLE,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPVOID,
        ]
        self._kernel32.ReadFile.restype = wintypes.BOOL
        self._kernel32.WriteFile.argtypes = [
            wintypes.HANDLE,
            wintypes.LPCVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPVOID,
        ]
        self._kernel32.WriteFile.restype = wintypes.BOOL
        self._kernel32.FlushFileBuffers.argtypes = [wintypes.HANDLE]
        self._kernel32.FlushFileBuffers.restype = wintypes.BOOL
        self._kernel32.SetFilePointerEx.argtypes = [
            wintypes.HANDLE,
            ctypes.c_longlong,
            ctypes.POINTER(ctypes.c_longlong),
            wintypes.DWORD,
        ]
        self._kernel32.SetFilePointerEx.restype = wintypes.BOOL

        ntdll = ctypes.WinDLL("ntdll")
        self._rtl_nt_status_to_dos_error = ntdll.RtlNtStatusToDosError
        self._rtl_nt_status_to_dos_error.argtypes = [ctypes.c_long]
        self._rtl_nt_status_to_dos_error.restype = wintypes.ULONG
        self._nt_create_file = ntdll.NtCreateFile
        self._nt_create_file.argtypes = [
            ctypes.POINTER(wintypes.HANDLE),
            wintypes.ULONG,
            ctypes.POINTER(ObjectAttributes),
            ctypes.POINTER(IoStatusBlock),
            ctypes.POINTER(ctypes.c_longlong),
            wintypes.ULONG,
            wintypes.ULONG,
            wintypes.ULONG,
            wintypes.ULONG,
            wintypes.LPVOID,
            wintypes.ULONG,
        ]
        self._nt_create_file.restype = ctypes.c_long
        self._nt_set_information_file = ntdll.NtSetInformationFile
        self._nt_set_information_file.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(IoStatusBlock),
            wintypes.LPVOID,
            wintypes.ULONG,
            wintypes.ULONG,
        ]
        self._nt_set_information_file.restype = ctypes.c_long

    def _raise_last_error(self, operation: str) -> None:
        error_code = self._ctypes.get_last_error()
        raise OSError(error_code, f"{operation}: {self._ctypes.FormatError(error_code)}")

    def open_path(
        self,
        path: Path,
        *,
        share_delete: bool = True,
        require_delete: bool = True,
    ) -> _WindowsPathHandle:
        desired_access = self._FILE_READ_ATTRIBUTES
        if require_delete:
            desired_access |= self._DELETE
        share_mode = self._FILE_SHARE_READ | self._FILE_SHARE_WRITE
        if share_delete:
            share_mode |= self._FILE_SHARE_DELETE
        flags = self._FILE_FLAG_BACKUP_SEMANTICS | self._FILE_FLAG_OPEN_REPARSE_POINT
        handle = self._kernel32.CreateFileW(
            str(path),
            desired_access,
            share_mode,
            None,
            self._OPEN_EXISTING,
            flags,
            None,
        )
        invalid_handle = self._ctypes.c_void_p(-1).value
        if handle == invalid_handle:
            self._raise_last_error(f"could not open {path}")

        handle_value = int(handle)
        try:
            final_path = self._get_final_path(handle_value)
            attributes, identity, size_bytes = self._get_file_information(handle_value)
            return _WindowsPathHandle(
                handle_value,
                final_path,
                attributes,
                identity,
                size_bytes,
            )
        except BaseException:
            self.close(handle_value)
            raise

    def open_directory(
        self,
        path: Path,
        *,
        expected_identity: _WindowsFileIdentity | None = None,
    ) -> _WindowsPathHandle:
        """Open and pin a writable directory without permitting replacement."""

        desired_access = (
            self._FILE_READ_ATTRIBUTES
            | self._FILE_LIST_DIRECTORY
            | self._FILE_ADD_FILE
            | self._FILE_ADD_SUBDIRECTORY
            | self._SYNCHRONIZE
        )
        share_mode = self._FILE_SHARE_READ | self._FILE_SHARE_WRITE
        flags = self._FILE_FLAG_BACKUP_SEMANTICS | self._FILE_FLAG_OPEN_REPARSE_POINT
        handle = self._kernel32.CreateFileW(
            str(path),
            desired_access,
            share_mode,
            None,
            self._OPEN_EXISTING,
            flags,
            None,
        )
        invalid_handle = self._ctypes.c_void_p(-1).value
        if handle == invalid_handle:
            self._raise_last_error(f"could not pin directory {path}")

        handle_value = int(handle)
        try:
            opened = self._path_handle_from_value(handle_value)
            if not self.is_directory(opened) or self.is_reparse_point(opened):
                raise OSError(f"path is not a real directory: {path}")
            if expected_identity is not None and opened.identity != expected_identity:
                raise OSError(f"directory identity changed: {path}")
            return opened
        except BaseException:
            self.close(handle_value)
            raise

    def open_relative_directory(
        self,
        parent: _WindowsPathHandle,
        child_name: str,
        *,
        create_if_missing: bool,
        writable: bool,
    ) -> tuple[_WindowsPathHandle, bool]:
        """Open or create a direct child through the pinned parent handle."""

        disposition = self._FILE_OPEN_IF if create_if_missing else self._FILE_OPEN
        desired_access = self._FILE_READ_ATTRIBUTES | self._FILE_LIST_DIRECTORY | self._SYNCHRONIZE
        if writable:
            desired_access |= self._FILE_ADD_FILE | self._FILE_ADD_SUBDIRECTORY
        share_mode = self._FILE_SHARE_READ | self._FILE_SHARE_WRITE
        handle, information = self._nt_open_relative(
            parent,
            child_name,
            desired_access=desired_access,
            share_mode=share_mode,
            disposition=disposition,
            create_options=(
                self._FILE_DIRECTORY_FILE
                | self._FILE_SYNCHRONOUS_IO_NONALERT
                | self._FILE_OPEN_REPARSE_POINT
            ),
            file_attributes=self._FILE_ATTRIBUTE_DIRECTORY,
        )
        try:
            opened = self._path_handle_from_value(handle)
            if not self.is_directory(opened) or self.is_reparse_point(opened):
                raise OSError(f"child is not a real directory: {child_name}")
            return opened, information == 2
        except BaseException:
            self.close(handle)
            raise

    def create_relative_file(
        self,
        parent: _WindowsPathHandle,
        filename: str,
    ) -> _WindowsPathHandle:
        """Create a new regular file relative to a pinned directory."""

        handle, _information = self._nt_open_relative(
            parent,
            filename,
            desired_access=(
                self._GENERIC_READ
                | self._GENERIC_WRITE
                | self._DELETE
                | self._FILE_READ_ATTRIBUTES
                | self._SYNCHRONIZE
            ),
            share_mode=self._FILE_SHARE_READ,
            disposition=self._FILE_CREATE,
            create_options=(
                self._FILE_NON_DIRECTORY_FILE
                | self._FILE_SYNCHRONOUS_IO_NONALERT
                | self._FILE_OPEN_REPARSE_POINT
            ),
            file_attributes=self._FILE_ATTRIBUTE_NORMAL,
        )
        try:
            opened = self._path_handle_from_value(handle)
            if self.is_directory(opened) or self.is_reparse_point(opened):
                raise OSError(f"created path is not a regular file: {filename}")
            return opened
        except BaseException:
            self.close(handle)
            raise

    def open_relative_file(
        self,
        parent: _WindowsPathHandle,
        filename: str,
    ) -> _WindowsPathHandle:
        """Open an existing regular file relative to a pinned directory."""

        handle, _information = self._nt_open_relative(
            parent,
            filename,
            desired_access=self._GENERIC_READ | self._FILE_READ_ATTRIBUTES | self._SYNCHRONIZE,
            share_mode=self._FILE_SHARE_READ,
            disposition=self._FILE_OPEN,
            create_options=(
                self._FILE_NON_DIRECTORY_FILE
                | self._FILE_SYNCHRONOUS_IO_NONALERT
                | self._FILE_OPEN_REPARSE_POINT
            ),
            file_attributes=self._FILE_ATTRIBUTE_NORMAL,
        )
        try:
            opened = self._path_handle_from_value(handle)
            if self.is_directory(opened) or self.is_reparse_point(opened):
                raise OSError(f"opened path is not a regular file: {filename}")
            return opened
        except BaseException:
            self.close(handle)
            raise

    def _nt_open_relative(
        self,
        parent: _WindowsPathHandle,
        child_name: str,
        *,
        desired_access: int,
        share_mode: int,
        disposition: int,
        create_options: int,
        file_attributes: int,
    ) -> tuple[int, int]:
        """Call NtCreateFile with RootDirectory set to a pinned parent."""

        name_buffer = self._ctypes.create_unicode_buffer(child_name)
        object_name = self._unicode_string(
            len(child_name) * self._ctypes.sizeof(self._ctypes.c_wchar),
            (len(child_name) + 1) * self._ctypes.sizeof(self._ctypes.c_wchar),
            self._ctypes.cast(name_buffer, self._wintypes.LPWSTR),
        )
        object_attributes = self._object_attributes(
            self._ctypes.sizeof(self._object_attributes),
            parent.value,
            self._ctypes.pointer(object_name),
            self._OBJ_CASE_INSENSITIVE,
            None,
            None,
        )
        io_status = self._io_status_block()
        output_handle = self._wintypes.HANDLE()
        status = self._nt_create_file(
            self._ctypes.byref(output_handle),
            desired_access,
            self._ctypes.byref(object_attributes),
            self._ctypes.byref(io_status),
            None,
            file_attributes,
            share_mode,
            disposition,
            create_options,
            None,
            0,
        )
        if status & 0xFFFFFFFF == self._STATUS_OBJECT_NAME_COLLISION:
            raise FileExistsError(child_name)
        if status < 0:
            error_code = int(self._rtl_nt_status_to_dos_error(status))
            raise OSError(
                error_code,
                f"could not open relative path {child_name!r}: "
                f"{self._ctypes.FormatError(error_code)}",
            )
        if output_handle.value is None:
            raise OSError(f"Windows returned no handle for relative path {child_name!r}")
        return int(output_handle.value), int(io_status.information)

    def _path_handle_from_value(self, handle: int) -> _WindowsPathHandle:
        final_path = self._get_final_path(handle)
        attributes, identity, size_bytes = self._get_file_information(handle)
        return _WindowsPathHandle(handle, final_path, attributes, identity, size_bytes)

    def refresh_opened_path(self, opened_path: _WindowsPathHandle) -> _WindowsPathHandle:
        """Refresh path and metadata for an already opened handle."""

        return self._path_handle_from_value(opened_path.value)

    def open_pinned_asset(self, path: Path) -> _WindowsPathHandle:
        desired_access = self._GENERIC_READ | self._FILE_READ_ATTRIBUTES
        share_mode = self._FILE_SHARE_READ
        handle = self._kernel32.CreateFileW(
            str(path),
            desired_access,
            share_mode,
            None,
            self._OPEN_EXISTING,
            self._FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
        invalid_handle = self._ctypes.c_void_p(-1).value
        if handle == invalid_handle:
            self._raise_last_error(f"could not pin asset {path}")

        handle_value = int(handle)
        try:
            final_path = self._get_final_path(handle_value)
            attributes, identity, size_bytes = self._get_file_information(handle_value)
            return _WindowsPathHandle(
                handle_value,
                final_path,
                attributes,
                identity,
                size_bytes,
            )
        except BaseException:
            self.close(handle_value)
            raise

    def read_pinned_asset(self, opened_path: _WindowsPathHandle) -> bytes:
        if not self._kernel32.SetFilePointerEx(
            opened_path.value,
            0,
            None,
            self._FILE_BEGIN,
        ):
            self._raise_last_error("could not seek pinned asset")

        remaining = opened_path.size_bytes
        chunks: list[bytes] = []
        while remaining > 0:
            requested = min(remaining, 1024 * 1024)
            buffer = self._ctypes.create_string_buffer(requested)
            bytes_read = self._wintypes.DWORD()
            if not self._kernel32.ReadFile(
                opened_path.value,
                buffer,
                requested,
                self._ctypes.byref(bytes_read),
                None,
            ):
                self._raise_last_error("could not read pinned asset")
            if bytes_read.value == 0:
                break
            chunks.append(buffer.raw[: bytes_read.value])
            remaining -= bytes_read.value
        return b"".join(chunks)

    def read_open_file(self, opened_path: _WindowsPathHandle) -> bytes:
        """Read current bytes from an opened file, refreshing its size first."""

        refreshed = self._path_handle_from_value(opened_path.value)
        return self.read_pinned_asset(refreshed)

    def write_open_file(self, opened_path: _WindowsPathHandle, data: bytes) -> None:
        """Write all bytes to a newly created synchronous file handle."""

        offset = 0
        while offset < len(data):
            chunk = data[offset : offset + 1024 * 1024]
            buffer = self._ctypes.create_string_buffer(chunk)
            bytes_written = self._wintypes.DWORD()
            if not self._kernel32.WriteFile(
                opened_path.value,
                buffer,
                len(chunk),
                self._ctypes.byref(bytes_written),
                None,
            ):
                self._raise_last_error("could not write handle-relative file")
            if bytes_written.value == 0:
                raise OSError("Windows wrote zero bytes to a handle-relative file")
            offset += int(bytes_written.value)

    def flush_open_file(self, opened_path: _WindowsPathHandle) -> None:
        if not self._kernel32.FlushFileBuffers(opened_path.value):
            self._raise_last_error("could not flush handle-relative file")

    def replace_open_file(
        self,
        opened_path: _WindowsPathHandle,
        destination_parent: _WindowsPathHandle,
        filename: str,
    ) -> None:
        """Atomically rename a file relative to a pinned destination handle."""

        filename_bytes = filename.encode("utf-16-le")
        filename_offset = self._nt_file_rename_information.file_name.offset
        buffer_size = filename_offset + len(filename_bytes)
        buffer = self._ctypes.create_string_buffer(buffer_size)
        rename_information = self._ctypes.cast(
            buffer,
            self._ctypes.POINTER(self._nt_file_rename_information),
        ).contents
        rename_information.replace_if_exists = True
        rename_information.root_directory = destination_parent.value
        rename_information.file_name_length = len(filename_bytes)
        self._ctypes.memmove(
            self._ctypes.addressof(buffer) + filename_offset,
            filename_bytes,
            len(filename_bytes),
        )
        io_status = self._io_status_block()
        status = self._nt_set_information_file(
            opened_path.value,
            self._ctypes.byref(io_status),
            buffer,
            buffer_size,
            self._NT_FILE_RENAME_INFORMATION_CLASS,
        )
        if status < 0:
            error_code = int(self._rtl_nt_status_to_dos_error(status))
            raise OSError(
                error_code,
                f"could not publish handle-relative file: {self._ctypes.FormatError(error_code)}",
            )

    def _get_final_path(self, handle: int) -> str:
        buffer_size = 32_768
        buffer = self._ctypes.create_unicode_buffer(buffer_size)
        length = self._kernel32.GetFinalPathNameByHandleW(handle, buffer, buffer_size, 0)
        if length == 0 or length >= buffer_size:
            self._raise_last_error("could not resolve opened path")
        return str(buffer.value)

    def _get_file_information(
        self,
        handle: int,
    ) -> tuple[int, _WindowsFileIdentity, int]:
        information = self._by_handle_file_information()
        if not self._kernel32.GetFileInformationByHandle(handle, self._ctypes.byref(information)):
            self._raise_last_error("could not inspect opened path")
        file_index = (int(information.nFileIndexHigh) << 32) | int(information.nFileIndexLow)
        size_bytes = (int(information.nFileSizeHigh) << 32) | int(information.nFileSizeLow)
        identity = _WindowsFileIdentity(
            volume_serial_number=int(information.dwVolumeSerialNumber),
            file_index=file_index,
        )
        return int(information.dwFileAttributes), identity, size_bytes

    def close(self, handle: int) -> None:
        self._kernel32.CloseHandle(handle)

    def mark_for_deletion(self, handle: int) -> None:
        disposition = self._file_disposition_information(True)
        if not self._kernel32.SetFileInformationByHandle(
            handle,
            self._FILE_DISPOSITION_INFO_CLASS,
            self._ctypes.byref(disposition),
            self._ctypes.sizeof(disposition),
        ):
            self._raise_last_error("could not mark opened path for deletion")

    def move_to_quarantine(
        self,
        handle: int,
        destination: Path,
    ) -> None:
        # FileRenameInformation receives a native absolute path.  The normal
        # Win32 spelling is rejected for some long pytest/application-data
        # paths, while the extended spelling is accepted consistently.
        destination_text = str(_windows_extended_path(destination))
        file_name_type = self._wintypes.WCHAR * len(destination_text)

        # The filename array length is part of the native structure type, so
        # this ctypes declaration must be created for each destination.
        class FileRenameInformation(
            self._ctypes.Structure  # type: ignore[name-defined,misc]
        ):
            _fields_ = [  # noqa: RUF012 - ctypes requires a mutable field declaration
                ("replace_if_exists", self._wintypes.BOOLEAN),
                ("root_directory", self._wintypes.HANDLE),
                ("file_name_length", self._wintypes.DWORD),
                ("file_name", file_name_type),
            ]

        rename_information = FileRenameInformation()
        rename_information.replace_if_exists = False
        # SetFileInformationByHandle requires RootDirectory to be null.  The
        # separately pinned repository-root handle protects the absolute
        # destination namespace while this rename is issued.
        rename_information.root_directory = None
        rename_information.file_name_length = len(destination_text.encode("utf-16-le"))
        rename_information.file_name = destination_text
        if not self._kernel32.SetFileInformationByHandle(
            handle,
            self._FILE_RENAME_INFO_CLASS,
            self._ctypes.byref(rename_information),
            self._ctypes.sizeof(rename_information),
        ):
            self._raise_last_error("could not move opened directory to quarantine")

    def is_directory(self, opened_path: _WindowsPathHandle) -> bool:
        return bool(opened_path.attributes & self._FILE_ATTRIBUTE_DIRECTORY)

    def is_reparse_point(self, opened_path: _WindowsPathHandle) -> bool:
        return bool(opened_path.attributes & self._FILE_ATTRIBUTE_REPARSE_POINT)

    @contextmanager
    def lock_file(self, descriptor: int) -> Iterator[None]:
        import msvcrt

        handle = msvcrt.get_osfhandle(descriptor)
        overlapped = self._overlapped()
        if not self._kernel32.LockFileEx(
            handle,
            self._LOCKFILE_EXCLUSIVE_LOCK,
            0,
            1,
            0,
            self._ctypes.byref(overlapped),
        ):
            self._raise_last_error("could not lock repository lock file")
        try:
            yield
        finally:
            self._kernel32.UnlockFileEx(
                handle,
                0,
                1,
                0,
                self._ctypes.byref(overlapped),
            )


_WINDOWS_FILE_SYSTEM_API: _WindowsFileSystemApi | None = None
_WINDOWS_FILE_SYSTEM_API_LOCK = threading.Lock()


def _windows_file_system_api() -> _WindowsFileSystemApi:
    global _WINDOWS_FILE_SYSTEM_API
    with _WINDOWS_FILE_SYSTEM_API_LOCK:
        if _WINDOWS_FILE_SYSTEM_API is None:
            _WINDOWS_FILE_SYSTEM_API = _WindowsFileSystemApi()
        return _WINDOWS_FILE_SYSTEM_API


SecurityRaceHook = Callable[[str, Path], None]
_SECURITY_RACE_HOOK: SecurityRaceHook | None = None


def _invoke_security_race_hook(point: str, path: Path) -> None:
    """Invoke a deterministic test hook at a security-sensitive race window."""

    if _SECURITY_RACE_HOOK is not None:
        _SECURITY_RACE_HOOK(point, path)


def _validate_native_child_name(name: str) -> None:
    if not name or name in {".", ".."} or Path(name).name != name:
        raise RepositoryError(
            f"unsafe handle-relative path component: {name!r}",
            OperationErrorCode.INVALID_METADATA,
        )


class _WindowsDirectoryCapability:
    """A writable directory identity retained as a non-replaceable handle."""

    def __init__(self, path: Path, opened_path: _WindowsPathHandle) -> None:
        self.path = path
        self._opened_path = opened_path
        self._closed = False

    @property
    def identity(self) -> _WindowsFileIdentity:
        return self._opened_path.identity

    @property
    def opened_path(self) -> _WindowsPathHandle:
        if self._closed:
            raise SnapshotStateError(f"directory capability is closed: {self.path}")
        return self._opened_path

    @classmethod
    def open_root(
        cls,
        path: Path,
        expected_identity: _WindowsFileIdentity,
    ) -> _WindowsDirectoryCapability:
        api = _windows_file_system_api()
        try:
            opened_path = api.open_directory(path, expected_identity=expected_identity)
        except OSError as error:
            raise RepositoryError(
                f"could not pin projects root {path}: {error}",
                OperationErrorCode.INVALID_METADATA,
            ) from error
        expected_path = _normalize_windows_handle_path(path)
        actual_path = _normalize_windows_handle_path(opened_path.final_path)
        if actual_path != expected_path:
            api.close(opened_path.value)
            raise RepositoryError(
                f"projects root resolved outside its configured location: {actual_path}",
                OperationErrorCode.INVALID_METADATA,
            )
        return cls(path, opened_path)

    def open_child(
        self,
        name: str,
        *,
        create_if_missing: bool,
        writable: bool = True,
    ) -> _WindowsDirectoryCapability:
        _validate_native_child_name(name)
        api = _windows_file_system_api()
        try:
            opened_path, _created = api.open_relative_directory(
                self.opened_path,
                name,
                create_if_missing=create_if_missing,
                writable=writable,
            )
        except OSError as error:
            action = "create or open" if create_if_missing else "open"
            raise RepositoryError(
                f"could not {action} directory {self.path / name}: {error}",
                OperationErrorCode.IO_ERROR,
            ) from error

        child_path = self.path / name
        expected_path = _normalize_windows_handle_path(child_path)
        actual_path = _normalize_windows_handle_path(opened_path.final_path)
        if actual_path != expected_path:
            api.close(opened_path.value)
            raise RepositoryError(
                f"directory component {child_path} resolved to {actual_path}",
                OperationErrorCode.INVALID_METADATA,
            )
        return _WindowsDirectoryCapability(child_path, opened_path)

    def open_existing_file(self, filename: str) -> _WindowsPathHandle:
        _validate_native_child_name(filename)
        try:
            return _windows_file_system_api().open_relative_file(
                self.opened_path,
                filename,
            )
        except OSError as error:
            raise RepositoryError(
                f"could not open handle-relative file {self.path / filename}: {error}",
                OperationErrorCode.IO_ERROR,
            ) from error

    def create_file(self, filename: str) -> _WindowsPathHandle:
        _validate_native_child_name(filename)
        try:
            return _windows_file_system_api().create_relative_file(
                self.opened_path,
                filename,
            )
        except FileExistsError:
            raise
        except OSError as error:
            raise RepositoryError(
                f"could not create handle-relative file {self.path / filename}: {error}",
                OperationErrorCode.IO_ERROR,
            ) from error

    def read_file(self, filename: str) -> bytes:
        api = _windows_file_system_api()
        opened_file = self.open_existing_file(filename)
        try:
            return api.read_open_file(opened_file)
        finally:
            api.close(opened_file.value)

    def replace_file_bytes(self, filename: str, data: bytes) -> Path:
        """Atomically replace one child using a temporary file opened by handle."""

        api = _windows_file_system_api()
        temporary_name = f".{filename}.{uuid.uuid4().hex}.tmp"
        opened_file = self.create_file(temporary_name)
        published = False
        try:
            api.write_open_file(opened_file, data)
            api.flush_open_file(opened_file)
            api.replace_open_file(opened_file, self.opened_path, filename)
            published = True
            return self.path / filename
        finally:
            if not published:
                try:
                    api.mark_for_deletion(opened_file.value)
                except OSError:
                    pass
            api.close(opened_file.value)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        _windows_file_system_api().close(self._opened_path.value)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


def _normalize_windows_handle_path(path: str | Path) -> str:
    normalized = str(path)
    if normalized.startswith("\\\\?\\UNC\\"):
        normalized = "\\\\" + normalized[8:]
    elif normalized.startswith("\\\\?\\"):
        normalized = normalized[4:]
    return os.path.normcase(os.path.abspath(normalized))


def _windows_extended_path(path: Path) -> Path:
    path_text = str(path.absolute())
    if path_text.startswith("\\\\?\\"):
        return path
    if path_text.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + path_text.removeprefix("\\\\"))
    return Path("\\\\?\\" + path_text)


def _stored_path_component_name(path: Path) -> str:
    """Return the filesystem's actual component name, including Win32 aliases."""

    if os.name != "nt":
        return path.name
    api = _windows_file_system_api()
    inspection_path = _windows_extended_path(path)
    try:
        opened_path = api.open_path(inspection_path, require_delete=False)
    except OSError as error:
        raise RepositoryError(
            f"could not inspect stored path component {path}: {error}",
            OperationErrorCode.IO_ERROR,
        ) from error
    try:
        final_path = opened_path.final_path.rstrip("\\/")
        return final_path.rsplit("\\", maxsplit=1)[-1]
    finally:
        api.close(opened_path.value)


@contextmanager
def _open_pinned_windows_asset(
    path: Path,
    project_id: str,
    metadata: AssetMetadata,
) -> Iterator[_WindowsPathHandle]:
    """Pin one asset against writes and replacement through publication."""

    api = _windows_file_system_api()
    try:
        opened_path = api.open_pinned_asset(path)
    except OSError as error:
        raise RepositoryError(
            f"could not pin asset {metadata.asset_id!r}: {error}",
            OperationErrorCode.IO_ERROR,
        ) from error
    try:
        expected_path = _normalize_windows_handle_path(path)
        actual_path = _normalize_windows_handle_path(opened_path.final_path)
        if actual_path != expected_path or api.is_reparse_point(opened_path):
            raise AssetIntegrityError(
                project_id,
                metadata.asset_id,
                "asset path changed or became a reparse point before publication",
            )
        yield opened_path
    finally:
        api.close(opened_path.value)


def _verify_pinned_windows_asset(
    project_id: str,
    metadata: AssetMetadata,
    opened_path: _WindowsPathHandle,
) -> None:
    api = _windows_file_system_api()
    try:
        data = api.read_pinned_asset(opened_path)
    except OSError as error:
        raise RepositoryError(
            f"could not verify pinned asset {metadata.asset_id!r}: {error}",
            OperationErrorCode.IO_ERROR,
        ) from error
    _verify_asset_bytes(project_id, metadata, data)


@contextmanager
def _open_verified_windows_path(
    path: Path,
    description: str,
    *,
    expected_identity: _WindowsFileIdentity | None = None,
) -> Iterator[_WindowsPathHandle]:
    api = _windows_file_system_api()
    try:
        # Omitting FILE_SHARE_DELETE pins this directory entry while lexical
        # child paths are inspected and opened.
        opened_path = api.open_path(path, share_delete=False)
    except OSError as error:
        raise RepositoryError(
            f"could not securely open {description}: {error}",
            OperationErrorCode.IO_ERROR,
        ) from error

    try:
        expected_path = _normalize_windows_handle_path(path)
        actual_path = _normalize_windows_handle_path(opened_path.final_path)
        if actual_path != expected_path:
            raise RepositoryError(
                f"refusing to remove {description}; opened path resolves outside its "
                f"expected location: {actual_path}",
                OperationErrorCode.INVALID_METADATA,
            )
        if expected_identity is not None and opened_path.identity != expected_identity:
            raise RepositoryError(
                f"refusing to remove {description}; filesystem identity changed",
                OperationErrorCode.INVALID_METADATA,
            )
        yield opened_path
    finally:
        api.close(opened_path.value)


def _capture_windows_cleanup_identity(
    path: Path,
    description: str,
) -> _WindowsFileIdentity:
    """Capture identity before the caller's final validation race window."""

    api = _windows_file_system_api()
    try:
        opened_path = api.open_path(path, share_delete=False)
    except OSError as error:
        raise RepositoryError(
            f"could not capture identity for {description}: {error}",
            OperationErrorCode.IO_ERROR,
        ) from error
    try:
        expected_path = _normalize_windows_handle_path(path)
        actual_path = _normalize_windows_handle_path(opened_path.final_path)
        if actual_path != expected_path:
            raise RepositoryError(
                f"refusing cleanup for {description}; initial path resolves to {actual_path}",
                OperationErrorCode.INVALID_METADATA,
            )
        return opened_path.identity
    finally:
        api.close(opened_path.value)


def _secure_remove_windows_path(
    path: Path,
    description: str,
    *,
    recursive: bool,
    require_directory: bool,
    reject_root_reparse: bool = True,
    expected_identity: _WindowsFileIdentity | None = None,
    quarantine_root: Path | None = None,
    quarantine_root_capability: _WindowsDirectoryCapability | None = None,
) -> bool:
    """Remove a Windows path only through its verified, non-following handle.

    Every mutation targets the opened handle.  If an intermediate directory
    is replaced before opening, its final handle path differs from the
    expected lexical path and cleanup fails closed.
    """

    api = _windows_file_system_api()
    with _open_verified_windows_path(
        path,
        description,
        expected_identity=expected_identity,
    ) as opened_path:
        is_directory = api.is_directory(opened_path)
        if reject_root_reparse and api.is_reparse_point(opened_path):
            raise RepositoryError(
                f"refusing to remove reparse point for {description}: {path}",
                OperationErrorCode.INVALID_METADATA,
            )
        if require_directory != is_directory:
            expected_kind = "directory" if require_directory else "file"
            raise RepositoryError(
                f"{description} is not a {expected_kind}: {path}",
                OperationErrorCode.IO_ERROR,
            )

        if is_directory:
            if recursive:
                if quarantine_root is None:
                    raise RepositoryError(
                        f"quarantine root is required to remove {description}",
                        OperationErrorCode.IO_ERROR,
                    )
                if quarantine_root_capability is not None:
                    quarantine_name = f"{QUARANTINE_PREFIX}{uuid.uuid4().hex}"
                    quarantine_path = quarantine_root_capability.path / quarantine_name
                    try:
                        api.move_to_quarantine(
                            opened_path.value,
                            quarantine_path,
                        )
                    except OSError as error:
                        raise RepositoryError(
                            f"could not quarantine {description}: {error}",
                            OperationErrorCode.IO_ERROR,
                        ) from error
                else:
                    with _open_verified_windows_path(
                        quarantine_root,
                        "projects root for cleanup quarantine",
                    ):
                        quarantine_name = f"{QUARANTINE_PREFIX}{uuid.uuid4().hex}"
                        quarantine_path = quarantine_root / quarantine_name
                        try:
                            api.move_to_quarantine(
                                opened_path.value,
                                quarantine_path,
                            )
                        except OSError as error:
                            raise RepositoryError(
                                f"could not quarantine {description}: {error}",
                                OperationErrorCode.IO_ERROR,
                            ) from error
                return True

            try:
                if next(os.scandir(path), None) is not None:
                    return False
            except OSError as error:
                raise RepositoryError(
                    f"could not inspect {description}: {error}",
                    OperationErrorCode.IO_ERROR,
                ) from error

        try:
            api.mark_for_deletion(opened_path.value)
        except OSError as error:
            raise RepositoryError(
                f"could not securely remove {description}: {error}",
                OperationErrorCode.IO_ERROR,
            ) from error
        return True


def _ensure_directory(path: Path, description: str) -> None:
    _reject_link_or_reparse_point(path, description)
    if path.exists() and not path.is_dir():
        raise RepositoryError(
            f"{description} is not a directory: {path}",
            OperationErrorCode.IO_ERROR,
        )
    path.mkdir(parents=True, exist_ok=True)


def _fsync_file(handle: Any) -> None:
    """Flush a file descriptor when the platform provides fsync."""

    try:
        os.fsync(handle.fileno())
    except (AttributeError, OSError):
        # Directory and filesystem fsync support varies on Windows.  The
        # write and replace are still atomic even when durability cannot be
        # strengthened by the host filesystem.
        return


def _fsync_directory(path: Path) -> None:
    """Best-effort directory fsync after a replace or unlink."""

    try:
        descriptor = os.open(str(path), os.O_RDONLY)
    except (AttributeError, OSError):
        return
    try:
        try:
            os.fsync(descriptor)
        except OSError:
            return
    finally:
        os.close(descriptor)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write bytes through a sibling temporary file and atomic replacement."""

    if type(data) is not bytes:
        raise TypeError("atomic writes require bytes")
    parent = path.parent
    _ensure_directory(parent, f"parent directory for {path.name}")
    _reject_link_or_reparse_point(path, f"target file {path.name}")
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            temporary.write(data)
            temporary.flush()
            _fsync_file(temporary)
        os.replace(temporary_path, path)
        temporary_path = None
        _fsync_directory(parent)
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass


def _json_bytes(payload: Mapping[str, Any]) -> bytes:
    try:
        text = json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
    except (TypeError, ValueError) as error:
        raise RepositoryError(
            f"could not serialize project persistence data: {error}",
            OperationErrorCode.SERIALIZATION_ERROR,
        ) from error
    return (text + "\n").encode("utf-8")


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    _atomic_write_bytes(path, _json_bytes(payload))


def _publish_project_manifest(
    path: Path,
    payload: Mapping[str, Any],
    mark_published: Callable[[], None],
    *,
    windows_project: _WindowsDirectoryCapability | None = None,
) -> None:
    """Publish a manifest and mark the irreversible boundary immediately."""

    data = _json_bytes(payload)
    if os.name == "nt":
        if windows_project is None:
            raise RepositoryError(
                "Windows manifest publication requires a pinned project directory",
                OperationErrorCode.IO_ERROR,
            )
        api = _windows_file_system_api()
        temporary_name = f".{path.name}.{uuid.uuid4().hex}.tmp"
        opened_file = windows_project.create_file(temporary_name)
        renamed = False
        try:
            api.write_open_file(opened_file, data)
            api.flush_open_file(opened_file)
            try:
                api.replace_open_file(
                    opened_file,
                    windows_project.opened_path,
                    path.name,
                )
                renamed = True
            except BaseException:
                current = api.refresh_opened_path(opened_file)
                renamed = _normalize_windows_handle_path(current.final_path) == (
                    _normalize_windows_handle_path(windows_project.path / path.name)
                )
                if renamed:
                    mark_published()
                raise
            mark_published()
            _invoke_security_race_hook(
                "manifest_after_publication",
                windows_project.path / path.name,
            )
            return
        finally:
            if not renamed:
                try:
                    api.mark_for_deletion(opened_file.value)
                except OSError:
                    pass
            api.close(opened_file.value)

    parent = path.parent
    _ensure_directory(parent, f"parent directory for {path.name}")
    _reject_link_or_reparse_point(path, f"target file {path.name}")
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            temporary.write(data)
            temporary.flush()
            _fsync_file(temporary)
        os.replace(temporary_path, path)
        temporary_path = None
        mark_published()
        _fsync_directory(parent)
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass


def _manifest_matches_payload(path: Path, payload: Mapping[str, Any]) -> bool:
    """Detect replace-then-raise behavior at the publication boundary."""

    try:
        return path.read_bytes() == _json_bytes(payload)
    except (OSError, RepositoryError):
        return False


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _reject_non_finite_constant(value: str) -> object:
    raise ValueError(f"non-finite JSON constant {value!r} is not permitted")


def _read_json(path: Path, description: str) -> object:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise ProjectNotFoundError(description) from error
    except OSError as error:
        raise RepositoryError(
            f"could not read {description}: {error}", OperationErrorCode.IO_ERROR
        ) from error
    try:
        return json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_finite_constant,
        )
    except (json.JSONDecodeError, TypeError, ValueError) as error:
        raise RepositoryError(
            f"invalid JSON in {description}: {error}",
            OperationErrorCode.SERIALIZATION_ERROR,
        ) from error


def _metadata_to_dict(metadata: AssetMetadata) -> dict[str, Any]:
    return {
        "asset_id": metadata.asset_id,
        "mime_type": metadata.mime_type,
        "sha256": metadata.sha256,
        "size_bytes": metadata.size_bytes,
    }


def _metadata_from_dict(value: object, project_id: str) -> AssetMetadata:
    if not isinstance(value, Mapping):
        raise InvalidAssetMetadataError(project_id, "<unknown>", "metadata must be an object")
    required = {"asset_id", "mime_type", "sha256", "size_bytes"}
    if set(value) != required:
        asset_id = value.get("asset_id", "<unknown>")
        if not isinstance(asset_id, str):
            asset_id = "<unknown>"
        raise InvalidAssetMetadataError(
            project_id,
            asset_id,
            "metadata must contain exactly asset_id, mime_type, sha256, and size_bytes",
        )
    asset_id = value["asset_id"]
    if not isinstance(asset_id, str):
        asset_id = "<unknown>"
    try:
        _validate_path_component(asset_id, "asset_id")
        return AssetMetadata(
            asset_id=asset_id,
            mime_type=value["mime_type"],
            sha256=value["sha256"],
            size_bytes=value["size_bytes"],
        )
    except (TypeError, ValueError, RepositoryError) as error:
        raise InvalidAssetMetadataError(project_id, asset_id, str(error)) from error


@dataclass(frozen=True, slots=True)
class DraftRecovery:
    """Metadata needed to present and recover one incomplete autosave."""

    project: ConversionProject
    base_revision: int | None
    draft_revision: int
    saved_at_ns: int

    def __post_init__(self) -> None:
        if not isinstance(self.project, ConversionProject):
            raise TypeError("project must be a ConversionProject")
        if self.project.analysis_complete:
            raise ValueError("draft recovery must contain an incomplete project")
        if self.base_revision is not None and (
            type(self.base_revision) is not int or self.base_revision < 0
        ):
            raise ValueError("base_revision must be None or a non-negative integer")
        if type(self.draft_revision) is not int or self.draft_revision < 0:
            raise ValueError("draft_revision must be a non-negative integer")
        if type(self.saved_at_ns) is not int or self.saved_at_ns < 0:
            raise ValueError("saved_at_ns must be a non-negative integer")


@dataclass(frozen=True, slots=True)
class CleanupDiagnostic:
    """Observable record of best-effort cleanup that could not be completed."""

    project_id: str
    operation: str
    error_type: str
    detail: str


@dataclass(frozen=True, slots=True)
class _CommittedState:
    project: ConversionProject
    revision: int
    assets: dict[str, AssetMetadata]


@dataclass(frozen=True, slots=True)
class _StagedAsset:
    metadata: AssetMetadata
    path: Path


@dataclass(frozen=True, slots=True)
class _WindowsCandidateAsset:
    metadata: AssetMetadata
    path: Path
    opened_file: _WindowsPathHandle
    newly_created: bool


class _TransactionWorkspace:
    """Project and staging capabilities retained for one transaction lifetime."""

    def __init__(
        self,
        project_directory: Path,
        transaction_directory: Path,
        windows_capabilities: tuple[_WindowsDirectoryCapability, ...] = (),
    ) -> None:
        self.project_directory = project_directory
        self.transaction_directory = transaction_directory
        self.staged_assets_directory = transaction_directory / ASSETS_DIRECTORY_NAME
        self._windows_capabilities = windows_capabilities
        self._closed = False

    @property
    def windows_project(self) -> _WindowsDirectoryCapability:
        if not self._windows_capabilities or self._closed:
            raise SnapshotStateError("Windows project capability is not available")
        return self._windows_capabilities[0]

    @property
    def windows_staged_assets(self) -> _WindowsDirectoryCapability:
        if not self._windows_capabilities or self._closed:
            raise SnapshotStateError("Windows staging capability is not available")
        return self._windows_capabilities[-1]

    def write_staged_asset(self, filename: str, data: bytes) -> Path:
        if os.name == "nt":
            return self.windows_staged_assets.replace_file_bytes(filename, data)
        destination = self.staged_assets_directory / filename
        _atomic_write_bytes(destination, data)
        return destination

    def read_staged_asset(self, filename: str) -> bytes:
        if os.name == "nt":
            return self.windows_staged_assets.read_file(filename)
        return (self.staged_assets_directory / filename).read_bytes()

    def verify_visible_project(
        self,
        repository_root: _WindowsDirectoryCapability,
        project_id: str,
    ) -> None:
        """Require the public project name to still identify the pinned directory."""

        visible_project = repository_root.open_child(
            project_id,
            create_if_missing=False,
            writable=False,
        )
        try:
            if visible_project.identity != self.windows_project.identity:
                raise RepositoryError(
                    f"project directory identity changed for {project_id!r}",
                    OperationErrorCode.INVALID_METADATA,
                )
        finally:
            visible_project.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for capability in reversed(self._windows_capabilities):
            capability.close()


class _FileAssetReader:
    """Read-only view over one committed manifest and its project directory."""

    def __init__(
        self,
        project_id: str,
        project_directory: Path,
        assets: Mapping[str, AssetMetadata],
    ) -> None:
        self._project_id = project_id
        self._project_directory = project_directory
        self._assets = dict(assets)

    @property
    def project_id(self) -> str:
        return self._project_id

    def exists(self, asset_id: str) -> bool:
        metadata = self._assets.get(asset_id)
        if metadata is None:
            return False
        path = _asset_blob_path(self._project_directory, metadata)
        return path.is_file() and not _is_link_or_reparse_point(path)

    def metadata(self, asset_id: str) -> AssetMetadata:
        metadata = self._assets.get(asset_id)
        if metadata is None:
            raise AssetNotFoundError(self._project_id, asset_id)
        path = _asset_blob_path(self._project_directory, metadata)
        if not path.is_file() or _is_link_or_reparse_point(path):
            raise AssetNotFoundError(self._project_id, asset_id)
        try:
            data = path.read_bytes()
        except FileNotFoundError as error:
            raise AssetNotFoundError(self._project_id, asset_id) from error
        except OSError as error:
            raise RepositoryError(
                f"could not read asset {asset_id!r} in project {self._project_id!r}: {error}",
                OperationErrorCode.IO_ERROR,
            ) from error
        _verify_asset_bytes(self._project_id, metadata, data)
        return metadata

    def read(self, asset_id: str) -> bytes:
        metadata = self._assets.get(asset_id)
        if metadata is None:
            raise AssetNotFoundError(self._project_id, asset_id)
        path = _asset_blob_path(self._project_directory, metadata)
        if not path.is_file() or _is_link_or_reparse_point(path):
            raise AssetNotFoundError(self._project_id, asset_id)
        try:
            data = path.read_bytes()
        except FileNotFoundError as error:
            raise AssetNotFoundError(self._project_id, asset_id) from error
        except OSError as error:
            raise RepositoryError(
                f"could not read asset {asset_id!r} in project {self._project_id!r}: {error}",
                OperationErrorCode.IO_ERROR,
            ) from error
        _verify_asset_bytes(self._project_id, metadata, data)
        return data


class _MemoryAssetReader:
    """Immutable verified bytes used for the snapshot returned by a commit."""

    def __init__(
        self,
        project_id: str,
        metadata: Mapping[str, AssetMetadata],
        data: Mapping[str, bytes],
    ) -> None:
        self._project_id = project_id
        self._metadata = dict(metadata)
        self._data = dict(data)

    @property
    def project_id(self) -> str:
        return self._project_id

    def exists(self, asset_id: str) -> bool:
        return asset_id in self._metadata and asset_id in self._data

    def metadata(self, asset_id: str) -> AssetMetadata:
        metadata = self._metadata.get(asset_id)
        if metadata is None or asset_id not in self._data:
            raise AssetNotFoundError(self._project_id, asset_id)
        return metadata

    def read(self, asset_id: str) -> bytes:
        data = self._data.get(asset_id)
        if data is None or asset_id not in self._metadata:
            raise AssetNotFoundError(self._project_id, asset_id)
        return data


def _asset_blob_path(project_directory: Path, metadata: AssetMetadata) -> Path:
    asset_id: str = metadata.asset_id
    digest: str = metadata.sha256
    _validate_path_component(asset_id, "asset_id")
    path = project_directory / ASSETS_DIRECTORY_NAME / asset_id / f"{digest}.bin"
    _ensure_within(project_directory, path)
    return path


def _verify_asset_bytes(project_id: str, metadata: AssetMetadata, data: bytes) -> None:
    digest = sha256(data).hexdigest()
    if len(data) != metadata.size_bytes or digest != metadata.sha256:
        raise AssetIntegrityError(
            project_id,
            metadata.asset_id,
            "stored bytes do not match declared size or SHA-256 digest",
        )


def _check_cancellation(cancellation: object | None) -> None:
    if cancellation is None:
        return
    if bool(getattr(cancellation, "is_cancelled", False)):
        raise CancellationRequested()
    raise_if_cancelled = getattr(cancellation, "raise_if_cancelled", None)
    if callable(raise_if_cancelled):
        raise_if_cancelled()


_LOCK_REGISTRY: dict[str, Any] = {}
_LOCK_REGISTRY_GUARD = threading.Lock()


def _lock_for(root: Path) -> Any:
    key = str(root.resolve(strict=False)).casefold()
    with _LOCK_REGISTRY_GUARD:
        lock = _LOCK_REGISTRY.get(key)
        if lock is None:
            lock = threading.RLock()
            _LOCK_REGISTRY[key] = lock
        return lock


def _validate_repository_lock_status(path: Path, path_status: os.stat_result) -> None:
    if not stat.S_ISREG(path_status.st_mode):
        raise RepositoryError(
            f"repository lock must be a regular file: {path}",
            OperationErrorCode.INVALID_METADATA,
        )
    if path_status.st_nlink != 1:
        raise RepositoryError(
            f"repository lock must not be hard-linked: {path}",
            OperationErrorCode.INVALID_METADATA,
        )
    file_attributes = getattr(path_status, "st_file_attributes", 0)
    reparse_attribute = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if file_attributes & reparse_attribute:
        raise RepositoryError(
            f"repository lock must not be a reparse point: {path}",
            OperationErrorCode.INVALID_METADATA,
        )


def _validate_open_repository_lock(path: Path, descriptor: int) -> None:
    """Ensure the opened lock is still the validated directory entry."""

    try:
        opened_status = os.fstat(descriptor)
        path_status = path.lstat()
    except OSError as error:
        raise RepositoryError(
            f"could not validate repository lock {path}: {error}",
            OperationErrorCode.IO_ERROR,
        ) from error

    _validate_repository_lock_status(path, opened_status)
    _validate_repository_lock_status(path, path_status)
    if not os.path.samestat(opened_status, path_status):
        raise RepositoryError(
            f"repository lock changed while it was being opened: {path}",
            OperationErrorCode.INVALID_METADATA,
        )


@contextmanager
def _open_repository_lock(path: Path) -> Iterator[BinaryIO]:
    """Open the lock without following links and validate its identity."""

    _reject_link_or_reparse_components(path.parent, path, "repository lock")
    try:
        existing_status = path.lstat()
    except FileNotFoundError:
        existing_status = None
    except OSError as error:
        raise RepositoryError(
            f"could not inspect repository lock {path}: {error}",
            OperationErrorCode.IO_ERROR,
        ) from error
    if existing_status is not None:
        _validate_repository_lock_status(path, existing_status)

    flags = os.O_RDWR | os.O_CREAT
    flags |= getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags, 0o600)
    except OSError as error:
        raise RepositoryError(
            f"could not securely open repository lock {path}: {error}",
            OperationErrorCode.IO_ERROR,
        ) from error

    try:
        _validate_open_repository_lock(path, descriptor)
        with os.fdopen(descriptor, "r+b") as handle:
            descriptor = -1
            yield handle
    finally:
        if descriptor >= 0:
            os.close(descriptor)


@contextmanager
def _platform_file_lock(path: Path) -> Iterator[None]:
    """Serialize repository instances without ever writing lock-file bytes."""

    with _open_repository_lock(path) as handle:
        if os.name == "nt":
            with _windows_file_system_api().lock_file(handle.fileno()):
                _validate_open_repository_lock(path, handle.fileno())
                yield
            return

        try:
            import fcntl
        except ImportError:
            _validate_open_repository_lock(path, handle.fileno())
            yield
            return

        fcntl_api: Any = fcntl
        fcntl_api.flock(handle.fileno(), fcntl_api.LOCK_EX)
        try:
            _validate_open_repository_lock(path, handle.fileno())
            yield
        finally:
            fcntl_api.flock(handle.fileno(), fcntl_api.LOCK_UN)


class LocalProjectSnapshotTransaction:
    """Project-scoped staged asset transaction backed by ``LocalProjectRepository``."""

    def __init__(
        self,
        repository: LocalProjectRepository,
        project_id: str,
        base_state: _CommittedState | None,
        workspace: _TransactionWorkspace,
    ) -> None:
        self._repository = repository
        self._project_id = project_id
        self._base_state = base_state
        self._base_reader = (
            _FileAssetReader(
                project_id, repository._project_directory(project_id), base_state.assets
            )
            if base_state is not None
            else None
        )
        self._workspace = workspace
        self._transaction_directory = workspace.transaction_directory
        self._staged: dict[str, _StagedAsset] = {}
        self._state = "open"
        self._post_commit_cleanup_error: BaseException | None = None

    @property
    def project_id(self) -> str:
        return self._project_id

    @property
    def base_revision(self) -> int | None:
        return None if self._base_state is None else self._base_state.revision

    @property
    def post_commit_cleanup_error(self) -> BaseException | None:
        """Return a staging cleanup warning from an otherwise successful commit."""

        return self._post_commit_cleanup_error

    def _ensure_open(self) -> None:
        if self._state != "open":
            raise SnapshotStateError(
                f"transaction for project {self._project_id!r} is already {self._state}"
            )

    def _staged_path(self, asset_id: str) -> Path:
        _validate_path_component(asset_id, "asset_id")
        path = self._transaction_directory / "assets" / f"{asset_id}.bin"
        _ensure_within(self._transaction_directory, path)
        return path

    def exists(self, asset_id: str) -> bool:
        self._ensure_open()
        staged = self._staged.get(asset_id)
        if staged is not None:
            return staged.path.is_file() and not _is_link_or_reparse_point(staged.path)
        return self._base_reader is not None and self._base_reader.exists(asset_id)

    def metadata(self, asset_id: str) -> AssetMetadata:
        self._ensure_open()
        staged = self._staged.get(asset_id)
        if staged is not None:
            self._read_staged_asset(staged)
            return staged.metadata
        if self._base_reader is None:
            raise AssetNotFoundError(self._project_id, asset_id)
        return self._base_reader.metadata(asset_id)

    def read(self, asset_id: str) -> bytes:
        self._ensure_open()
        staged = self._staged.get(asset_id)
        if staged is None:
            if self._base_reader is None:
                raise AssetNotFoundError(self._project_id, asset_id)
            return self._base_reader.read(asset_id)
        return self._read_staged_asset(staged)

    def _read_staged_asset(self, staged: _StagedAsset) -> bytes:
        if os.name == "nt":
            try:
                data = self._workspace.read_staged_asset(staged.path.name)
            except RepositoryError:
                raise
            except FileNotFoundError as error:
                raise AssetNotFoundError(
                    self._project_id,
                    staged.metadata.asset_id,
                ) from error
            except OSError as error:
                raise RepositoryError(
                    f"could not read staged asset {staged.metadata.asset_id!r}: {error}",
                    OperationErrorCode.IO_ERROR,
                ) from error
            _verify_asset_bytes(self._project_id, staged.metadata, data)
            return data

        _reject_link_or_reparse_components(
            self._transaction_directory,
            staged.path,
            f"staged asset {staged.metadata.asset_id!r}",
        )
        if not staged.path.is_file():
            raise AssetNotFoundError(self._project_id, staged.metadata.asset_id)
        try:
            data = staged.path.read_bytes()
        except FileNotFoundError as error:
            raise AssetNotFoundError(self._project_id, staged.metadata.asset_id) from error
        except OSError as error:
            raise RepositoryError(
                f"could not read staged asset {staged.metadata.asset_id!r}: {error}",
                OperationErrorCode.IO_ERROR,
            ) from error
        _verify_asset_bytes(self._project_id, staged.metadata, data)
        return data

    def stage_asset(
        self,
        asset_id: str,
        data: bytes,
        mime_type: str,
        *,
        cancellation: object | None = None,
    ) -> AssetMetadata:
        self._ensure_open()
        try:
            _check_cancellation(cancellation)
            _validate_path_component(asset_id, "asset_id")
            try:
                metadata = compute_asset_metadata(asset_id, data, mime_type)
            except InvalidAssetMetadataError as error:
                raise InvalidAssetMetadataError(
                    self._project_id,
                    asset_id,
                    str(error),
                ) from error
            filename = self._staged_path(asset_id).name
            _invoke_security_race_hook(
                "stage_asset_before_write",
                self._workspace.staged_assets_directory,
            )
            path = self._workspace.write_staged_asset(filename, data)
            self._staged[asset_id] = _StagedAsset(metadata, path)
            return metadata
        except BaseException as error:
            try:
                self.abort()
            except BaseException as cleanup_error:  # noqa: BLE001 - preserve primary error
                self._report_cleanup_failure(error, "stage rollback", cleanup_error)
            raise

    def commit(
        self,
        project: ConversionProject,
        *,
        cancellation: object | None = None,
    ) -> ProjectSnapshot:
        self._ensure_open()
        try:
            _check_cancellation(cancellation)
            validate_transaction_commit(self, project)
            snapshot = self._repository._commit_transaction(self, project, cancellation)
        except BaseException as error:
            try:
                self.abort()
            except BaseException as cleanup_error:  # noqa: BLE001 - preserve primary error
                self._report_cleanup_failure(error, "commit rollback", cleanup_error)
            raise

        # Returning from _commit_transaction means project.json has already
        # been atomically published.  Cleanup cannot roll that revision back,
        # so it is reported as a warning rather than as a failed commit.
        self._state = "committed"
        try:
            self._workspace.close()
            self._cleanup_staging()
        except BaseException as cleanup_error:  # noqa: BLE001 - commit is already published
            self._post_commit_cleanup_error = cleanup_error
            self._repository._record_cleanup_diagnostic_safely(
                self._project_id,
                "post-commit staging cleanup",
                cleanup_error,
            )
        return snapshot

    def _report_cleanup_failure(
        self,
        primary_error: BaseException,
        operation: str,
        cleanup_error: BaseException,
    ) -> None:
        primary_error.add_note(f"{operation} cleanup failed: {cleanup_error}")
        self._repository._record_cleanup_diagnostic_safely(
            self._project_id,
            operation,
            cleanup_error,
        )

    def abort(self) -> None:
        if self._state == "committed":
            raise SnapshotStateError(
                f"committed transaction for project {self._project_id!r} cannot be aborted"
            )
        if self._state == "aborted":
            # Abort is intentionally idempotent so domain precondition helpers
            # can safely clean up after an already-failed commit.
            self._cleanup_staging()
            return
        cleanup_error: BaseException | None = None
        try:
            try:
                self._workspace.close()
            except BaseException as error:  # noqa: BLE001 - cleanup must continue
                cleanup_error = error
            try:
                self._cleanup_staging()
            except BaseException as error:  # noqa: BLE001 - preserve close failure
                if cleanup_error is None:
                    cleanup_error = error
                else:
                    cleanup_error.add_note(f"additional abort cleanup failure: {error}")
        finally:
            self._state = "aborted"
        if cleanup_error is not None:
            raise cleanup_error

    def _cleanup_staging(self) -> None:
        path = self._transaction_directory
        project_directory = self._repository._project_directory(self._project_id)
        _ensure_within(project_directory, path)
        windows_identity = (
            _capture_windows_cleanup_identity(path, "transaction staging directory")
            if os.name == "nt" and path.exists()
            else None
        )
        _reject_link_or_reparse_components(
            self._repository.root,
            path,
            "transaction staging directory",
        )
        if windows_identity is None and os.name == "nt":
            return
        if os.name != "nt" and not path.exists():
            return
        if os.name == "nt":
            _secure_remove_windows_path(
                path,
                "transaction staging directory",
                recursive=True,
                require_directory=True,
                expected_identity=windows_identity,
                quarantine_root=self._repository.root,
            )
            staging_root = path.parent
            if staging_root.exists():
                staging_root_identity = _capture_windows_cleanup_identity(
                    staging_root,
                    "project staging directory",
                )
                _secure_remove_windows_path(
                    staging_root,
                    "project staging directory",
                    recursive=False,
                    require_directory=True,
                    expected_identity=staging_root_identity,
                )
            return
        try:
            shutil.rmtree(path)
        except FileNotFoundError:
            return
        try:
            path.parent.rmdir()
        except OSError:
            # Another transaction may still be using the shared staging root;
            # its presence is harmless and will disappear when that
            # transaction finishes.
            pass
        try:
            path.parent.parent.rmdir()
        except OSError:
            # A committed manifest, draft, or retained asset directory keeps
            # the project directory alive.  An empty directory from a failed
            # create transaction can be removed safely.
            pass


class LocalProjectRepository:
    """Filesystem implementation of the domain project repository.

    ``root`` is the existing trusted directory containing project directories.
    When omitted, Windows uses
    ``%LOCALAPPDATA%\\PDFToEPUBConverter\\projects``; application startup must
    provision that directory through its trusted application-data boundary
    before constructing this adapter. The repository does not store
    credentials, passwords, or source bytes; source files remain at their
    user-selected paths and are represented only by a content fingerprint in
    the project model.
    """

    def __init__(
        self,
        root: PathInput | None = None,
        *,
        projects_root: PathInput | None = None,
    ) -> None:
        if root is not None and projects_root is not None:
            raise TypeError("pass either root or projects_root, not both")
        selected_root = projects_root if projects_root is not None else root
        configured_root = (
            Path(selected_root).expanduser()
            if selected_root is not None
            else default_projects_root()
        )
        self.root = Path(os.path.abspath(configured_root))
        self._root_windows_identity: _WindowsFileIdentity | None = None
        _invoke_security_race_hook("repository_root_before_validation", self.root)
        if os.name == "nt":
            root_anchor = Path(self.root.anchor)
            _reject_link_or_reparse_components(
                root_anchor,
                self.root,
                "configured projects root",
            )
        if not self.root.exists() or not self.root.is_dir():
            raise RepositoryError(
                "configured projects root must already exist; create it through a trusted "
                f"application-data capability before opening the repository: {self.root}",
                OperationErrorCode.INVALID_METADATA,
            )
        _reject_link_or_reparse_point(self.root, "configured projects root")
        if os.name == "nt":
            self._root_windows_identity = _capture_windows_cleanup_identity(
                self.root,
                "configured projects root",
            )
        self._lock = _lock_for(self.root)
        self._diagnostic_lock = threading.Lock()
        self._cleanup_diagnostics: list[CleanupDiagnostic] = []

    @property
    def cleanup_diagnostics(self) -> tuple[CleanupDiagnostic, ...]:
        """Return cleanup warnings recorded by transactions created here."""

        with self._diagnostic_lock:
            return tuple(self._cleanup_diagnostics)

    def drain_cleanup_diagnostics(self) -> tuple[CleanupDiagnostic, ...]:
        """Return and clear accumulated cleanup warnings."""

        with self._diagnostic_lock:
            diagnostics = tuple(self._cleanup_diagnostics)
            self._cleanup_diagnostics.clear()
            return diagnostics

    def _record_cleanup_diagnostic(
        self,
        project_id: str,
        operation: str,
        error: BaseException,
    ) -> None:
        diagnostic = CleanupDiagnostic(
            project_id=project_id,
            operation=operation,
            error_type=type(error).__name__,
            detail=str(error),
        )
        with self._diagnostic_lock:
            self._cleanup_diagnostics.append(diagnostic)

    def _record_cleanup_diagnostic_safely(
        self,
        project_id: str,
        operation: str,
        error: BaseException,
    ) -> None:
        """Record cleanup trouble without replacing a commit's primary outcome."""

        try:
            self._record_cleanup_diagnostic(project_id, operation, error)
        except BaseException as reporting_error:  # noqa: BLE001 - preserve primary outcome
            try:
                error.add_note(f"cleanup diagnostic recording failed: {reporting_error}")
            except BaseException:  # noqa: BLE001 - reporting must never escape
                return

    def _ensure_root(self) -> None:
        if not self.root.exists() or not self.root.is_dir():
            raise RepositoryError(
                f"configured projects root no longer exists: {self.root}",
                OperationErrorCode.INVALID_METADATA,
            )
        _reject_link_or_reparse_point(self.root, "projects root")
        if os.name != "nt":
            return
        current_identity = _capture_windows_cleanup_identity(self.root, "projects root")
        if self._root_windows_identity is None or current_identity != self._root_windows_identity:
            raise RepositoryError(
                "projects root filesystem identity changed",
                OperationErrorCode.INVALID_METADATA,
            )

    def _reject_project_id_namespace_collision(self, project_id: str) -> None:
        """Reject aliases that Win32 resolves to the same path component."""

        if not self.root.exists() or not self.root.is_dir():
            return
        requested_key = _windows_namespace_key(project_id)
        try:
            entries = self.root.iterdir()
            for entry in entries:
                if _windows_namespace_key(entry.name) != requested_key:
                    continue
                stored_name = _stored_path_component_name(entry)
                if stored_name == project_id:
                    continue
                if _windows_namespace_key(stored_name) == requested_key:
                    raise RepositoryError(
                        f"project ID {project_id!r} conflicts with existing project "
                        f"identifier {stored_name!r} in the Windows path namespace",
                        OperationErrorCode.INVALID_METADATA,
                    )
        except RepositoryError:
            raise
        except OSError as error:
            raise RepositoryError(
                f"could not inspect project identifiers in {self.root}: {error}",
                OperationErrorCode.IO_ERROR,
            ) from error

    def _project_directory(self, project_id: str) -> Path:
        _validate_path_component(project_id, "project_id")
        self._reject_project_id_namespace_collision(project_id)
        path = self.root / project_id
        _ensure_within(self.root, path)
        return path

    def project_directory(self, project_id: str) -> Path:
        """Return a validated project directory path for diagnostics/tests."""

        return self._project_directory(project_id)

    def project_path(self, project_id: str) -> Path:
        return self._project_directory(project_id) / PROJECT_FILE_NAME

    def draft_path(self, project_id: str) -> Path:
        return self._project_directory(project_id) / DRAFT_FILE_NAME

    def assets_path(self, project_id: str) -> Path:
        return self._project_directory(project_id) / ASSETS_DIRECTORY_NAME

    def staging_path(self, project_id: str) -> Path:
        return self._project_directory(project_id) / STAGING_DIRECTORY_NAME

    @contextmanager
    def _repository_lock(self) -> Iterator[_WindowsDirectoryCapability | None]:
        with self._lock:
            self._ensure_root()
            if os.name != "nt":
                lock_path = self.root / ".repository.lock"
                with _platform_file_lock(lock_path):
                    yield None
                return

            root_identity = self._root_windows_identity
            if root_identity is None:
                raise RepositoryError(
                    "projects root identity is unavailable",
                    OperationErrorCode.INVALID_METADATA,
                )
            with _WindowsDirectoryCapability.open_root(
                self.root,
                root_identity,
            ) as root_capability:
                _invoke_security_race_hook("repository_root_pinned", self.root)
                lock_path = self.root / ".repository.lock"
                with _platform_file_lock(lock_path):
                    yield root_capability

    def _new_transaction_workspace(
        self,
        project_id: str,
        root_capability: _WindowsDirectoryCapability | None,
    ) -> _TransactionWorkspace:
        project_directory = self._project_directory(project_id)
        if os.name == "nt":
            if root_capability is None:
                raise RepositoryError(
                    "Windows transaction creation requires a pinned projects root",
                    OperationErrorCode.IO_ERROR,
                )
            capabilities: list[_WindowsDirectoryCapability] = []
            try:
                project_capability = root_capability.open_child(
                    project_id,
                    create_if_missing=True,
                )
                capabilities.append(project_capability)
                staging_capability = project_capability.open_child(
                    STAGING_DIRECTORY_NAME,
                    create_if_missing=True,
                )
                capabilities.append(staging_capability)
                transaction_id = uuid.uuid4().hex
                transaction_capability = staging_capability.open_child(
                    transaction_id,
                    create_if_missing=True,
                )
                capabilities.append(transaction_capability)
                assets_capability = transaction_capability.open_child(
                    ASSETS_DIRECTORY_NAME,
                    create_if_missing=True,
                )
                capabilities.append(assets_capability)
                return _TransactionWorkspace(
                    project_directory,
                    transaction_capability.path,
                    tuple(capabilities),
                )
            except BaseException:
                for capability in reversed(capabilities):
                    capability.close()
                raise

        _ensure_directory(project_directory, "project directory")
        staging_root = project_directory / STAGING_DIRECTORY_NAME
        _ensure_directory(staging_root, "project staging directory")
        transaction_directory = staging_root / uuid.uuid4().hex
        _ensure_within(project_directory, transaction_directory)
        _ensure_directory(transaction_directory / "assets", "transaction asset directory")
        return _TransactionWorkspace(project_directory, transaction_directory)

    def _read_committed_state(self, project_id: str) -> _CommittedState | None:
        project_directory = self._project_directory(project_id)
        _reject_link_or_reparse_point(project_directory, "project directory")
        if not project_directory.exists():
            return None
        if not project_directory.is_dir():
            raise RepositoryError(
                f"project path is not a directory: {project_directory}",
                OperationErrorCode.IO_ERROR,
            )
        project_path = project_directory / PROJECT_FILE_NAME
        _reject_link_or_reparse_point(project_path, "project manifest")
        if not project_path.exists():
            return None
        payload = _read_json(project_path, f"project {project_id!r}")
        state = self._parse_committed_payload(project_id, payload)
        self._validate_state_assets(state, project_directory)
        return state

    def _parse_committed_payload(self, project_id: str, payload: object) -> _CommittedState:
        if not isinstance(payload, Mapping):
            raise RepositoryError(
                "project manifest must be a JSON object",
                OperationErrorCode.SERIALIZATION_ERROR,
            )
        required = {"assets", "format_version", "project", "revision"}
        if set(payload) != required:
            raise RepositoryError(
                "project manifest must contain exactly format_version, revision, project, and assets",
                OperationErrorCode.SERIALIZATION_ERROR,
            )
        if (
            type(payload["format_version"]) is not int
            or payload["format_version"] != PROJECT_MANIFEST_VERSION
        ):
            raise RepositoryError(
                f"unsupported project manifest version {payload['format_version']!r}",
                OperationErrorCode.SERIALIZATION_ERROR,
            )
        revision = _ensure_non_negative_integer(payload["revision"], "revision")
        try:
            project = project_from_dict(payload["project"])
        except (ProjectSerializationError, TypeError, ValueError) as error:
            raise RepositoryError(
                f"invalid serialized project {project_id!r}: {error}",
                OperationErrorCode.SERIALIZATION_ERROR,
            ) from error
        if project.project_id != project_id:
            raise ProjectIdentityError(project_id, project.project_id)
        try:
            ensure_project_complete(project)
        except IncompleteProjectError as error:
            raise RepositoryError(str(error), OperationErrorCode.SERIALIZATION_ERROR) from error
        raw_assets = payload["assets"]
        if not isinstance(raw_assets, list):
            raise RepositoryError(
                "project manifest assets must be a list",
                OperationErrorCode.SERIALIZATION_ERROR,
            )
        assets: dict[str, AssetMetadata] = {}
        for raw_metadata in raw_assets:
            metadata = _metadata_from_dict(raw_metadata, project_id)
            if metadata.asset_id in assets:
                raise InvalidAssetMetadataError(
                    project_id, metadata.asset_id, "duplicate asset metadata"
                )
            assets[metadata.asset_id] = metadata
        referenced_ids = set(project.asset_ids)
        extra_ids = set(assets) - referenced_ids
        if extra_ids:
            extra_id = min(extra_ids)
            raise InvalidAssetMetadataError(
                project_id, extra_id, "asset is not referenced by the project"
            )
        return _CommittedState(project, revision, assets)

    def _validate_state_assets(self, state: _CommittedState, project_directory: Path) -> None:
        reader = _FileAssetReader(state.project.project_id, project_directory, state.assets)
        # The domain helper checks identity, presence, and MIME references.
        validate_project_asset_closure(state.project, reader)
        # Closure does not read bytes; do so here so load never returns a
        # snapshot whose referenced asset is already corrupt.
        for asset_id in state.project.asset_ids:
            reader.read(asset_id)

    def begin_snapshot(
        self,
        project_id: str,
        *,
        expected_revision: int | None = None,
    ) -> LocalProjectSnapshotTransaction:
        _validate_path_component(project_id, "project_id")
        _ensure_revision_token(expected_revision, "expected_revision")
        with self._repository_lock() as root_capability:
            state = self._read_committed_state(project_id)
            actual_revision = None if state is None else state.revision
            if actual_revision != expected_revision:
                raise RevisionConflictError(project_id, expected_revision, actual_revision)
            workspace = self._new_transaction_workspace(project_id, root_capability)
            return LocalProjectSnapshotTransaction(self, project_id, state, workspace)

    def _promote_staged_asset(
        self,
        transaction: LocalProjectSnapshotTransaction,
        staged: _StagedAsset,
    ) -> tuple[Path, bool]:
        destination = _asset_blob_path(
            self._project_directory(transaction.project_id), staged.metadata
        )
        _reject_link_or_reparse_point(destination, "committed asset")
        if destination.exists():
            try:
                existing = destination.read_bytes()
            except OSError as error:
                raise RepositoryError(
                    f"could not inspect existing asset {staged.metadata.asset_id!r}: {error}",
                    OperationErrorCode.IO_ERROR,
                ) from error
            _verify_asset_bytes(transaction.project_id, staged.metadata, existing)
            return destination, False
        _ensure_directory(destination.parent, "committed asset directory")
        _reject_link_or_reparse_point(staged.path, "staged asset")
        try:
            os.replace(staged.path, destination)
        except OSError as error:
            raise RepositoryError(
                f"could not promote asset {staged.metadata.asset_id!r}: {error}",
                OperationErrorCode.IO_ERROR,
            ) from error
        return destination, True

    def _open_windows_candidate_asset(
        self,
        transaction: LocalProjectSnapshotTransaction,
        project_capability: _WindowsDirectoryCapability,
        metadata: AssetMetadata,
        staged: _StagedAsset | None,
    ) -> _WindowsCandidateAsset:
        """Open an immutable candidate blob entirely through directory handles."""

        assets_capability = project_capability.open_child(
            ASSETS_DIRECTORY_NAME,
            create_if_missing=True,
        )
        asset_capability: _WindowsDirectoryCapability | None = None
        opened_file: _WindowsPathHandle | None = None
        newly_created = False
        api = _windows_file_system_api()
        try:
            asset_capability = assets_capability.open_child(
                metadata.asset_id,
                create_if_missing=True,
            )
            filename = f"{metadata.sha256}.bin"
            if staged is None:
                opened_file = asset_capability.open_existing_file(filename)
            else:
                # Re-read through the retained staging capability immediately
                # before copying. The destination handle remains non-writable
                # by other opens until publication completes.
                staged_data = transaction._read_staged_asset(staged)
                try:
                    opened_file = asset_capability.create_file(filename)
                    newly_created = True
                    api.write_open_file(opened_file, staged_data)
                    api.flush_open_file(opened_file)
                except FileExistsError:
                    opened_file = asset_capability.open_existing_file(filename)

            candidate = _WindowsCandidateAsset(
                metadata=metadata,
                path=asset_capability.path / filename,
                opened_file=opened_file,
                newly_created=newly_created,
            )
            _verify_asset_bytes(
                transaction.project_id,
                metadata,
                api.read_open_file(opened_file),
            )
            return candidate
        except BaseException:
            if opened_file is not None:
                if newly_created:
                    try:
                        api.mark_for_deletion(opened_file.value)
                    except OSError:
                        pass
                api.close(opened_file.value)
            raise
        finally:
            if asset_capability is not None:
                asset_capability.close()
            assets_capability.close()

    def _close_windows_candidate_assets(
        self,
        project_id: str,
        candidates: list[_WindowsCandidateAsset],
        *,
        rollback_new: bool,
        primary_error: BaseException | None,
    ) -> None:
        api = _windows_file_system_api()
        for candidate in reversed(candidates):
            if rollback_new and candidate.newly_created:
                try:
                    api.mark_for_deletion(candidate.opened_file.value)
                except BaseException as cleanup_error:  # noqa: BLE001
                    if primary_error is not None:
                        primary_error.add_note(
                            f"promoted asset rollback failed for {candidate.path}: {cleanup_error}"
                        )
                    self._record_cleanup_diagnostic_safely(
                        project_id,
                        "promoted asset rollback",
                        cleanup_error,
                    )
            api.close(candidate.opened_file.value)

    def _commit_transaction_windows(
        self,
        transaction: LocalProjectSnapshotTransaction,
        project: ConversionProject,
        asset_metadata: Mapping[str, AssetMetadata],
        revision: int,
        payload: Mapping[str, Any],
        cancellation: object | None,
        root_capability: _WindowsDirectoryCapability,
    ) -> ProjectSnapshot:
        """Commit while root, project, candidate assets, and publication stay pinned."""

        workspace = transaction._workspace
        workspace.verify_visible_project(root_capability, transaction.project_id)
        project_capability = workspace.windows_project
        _invoke_security_race_hook(
            "commit_before_writes",
            project_capability.path,
        )
        workspace.verify_visible_project(root_capability, transaction.project_id)

        candidate_snapshot: ProjectSnapshot | None = None
        candidates: list[_WindowsCandidateAsset] = []
        publication_state = _CommitPublicationState.PREPARING

        def mark_published() -> None:
            nonlocal publication_state
            publication_state = _CommitPublicationState.PUBLISHED

        try:
            for asset_id in project.asset_ids:
                _check_cancellation(cancellation)
                candidates.append(
                    self._open_windows_candidate_asset(
                        transaction,
                        project_capability,
                        asset_metadata[asset_id],
                        transaction._staged.get(asset_id),
                    )
                )

            _check_cancellation(cancellation)
            _invoke_security_race_hook(
                "commit_candidates_pinned",
                project_capability.path,
            )
            verified_bytes: dict[str, bytes] = {}
            for candidate in candidates:
                current_bytes = _windows_file_system_api().read_open_file(candidate.opened_file)
                _verify_asset_bytes(
                    transaction.project_id,
                    candidate.metadata,
                    current_bytes,
                )
                verified_bytes[candidate.metadata.asset_id] = current_bytes

            candidate_snapshot = ProjectSnapshot(
                project,
                revision,
                _MemoryAssetReader(
                    transaction.project_id,
                    asset_metadata,
                    verified_bytes,
                ),
            )
            _publish_project_manifest(
                project_capability.path / PROJECT_FILE_NAME,
                payload,
                mark_published,
                windows_project=project_capability,
            )
            return candidate_snapshot
        except BaseException as commit_error:
            if publication_state is _CommitPublicationState.PREPARING:
                try:
                    manifest_matches = project_capability.read_file(PROJECT_FILE_NAME) == (
                        _json_bytes(payload)
                    )
                except BaseException:  # noqa: BLE001 - absence means publication did not finish
                    manifest_matches = False
                if manifest_matches:
                    publication_state = _CommitPublicationState.PUBLISHED

            if publication_state is _CommitPublicationState.PUBLISHED:
                self._record_cleanup_diagnostic_safely(
                    transaction.project_id,
                    "post-publication commit finalization",
                    commit_error,
                )
                return cast(ProjectSnapshot, candidate_snapshot)

            self._close_windows_candidate_assets(
                transaction.project_id,
                candidates,
                rollback_new=True,
                primary_error=commit_error,
            )
            raise
        finally:
            if publication_state is _CommitPublicationState.PUBLISHED:
                # The explicit success and post-publication-error paths both
                # retain blobs and only release their anti-write handles.
                for candidate in candidates:
                    if candidate.opened_file.value:
                        _windows_file_system_api().close(candidate.opened_file.value)

    def _commit_transaction(
        self,
        transaction: LocalProjectSnapshotTransaction,
        project: ConversionProject,
        cancellation: object | None,
    ) -> ProjectSnapshot:
        with self._repository_lock() as root_capability:
            _check_cancellation(cancellation)
            current = self._read_committed_state(transaction.project_id)
            actual_revision = None if current is None else current.revision
            if actual_revision != transaction.base_revision:
                raise RevisionConflictError(
                    transaction.project_id,
                    transaction.base_revision,
                    actual_revision,
                )
            validate_transaction_commit(transaction, project)

            asset_metadata: dict[str, AssetMetadata] = {}
            for asset_id in project.asset_ids:
                _check_cancellation(cancellation)
                staged = transaction._staged.get(asset_id)
                if staged is not None:
                    data = transaction.read(asset_id)
                    computed = compute_asset_metadata(asset_id, data, staged.metadata.mime_type)
                    if computed != staged.metadata:
                        raise AssetIntegrityError(
                            transaction.project_id,
                            asset_id,
                            "staged metadata changed before commit",
                        )
                    asset_metadata[asset_id] = staged.metadata
                elif current is not None and asset_id in current.assets:
                    asset_metadata[asset_id] = current.assets[asset_id]
                else:
                    raise ProjectAssetClosureError(transaction.project_id, asset_id)

            revision = 0 if actual_revision is None else actual_revision + 1
            project_directory = self._project_directory(transaction.project_id)
            candidate_reader = _FileAssetReader(
                transaction.project_id,
                project_directory,
                asset_metadata,
            )
            candidate_snapshot: ProjectSnapshot | None = None
            payload = {
                "assets": [
                    _metadata_to_dict(asset_metadata[asset_id]) for asset_id in project.asset_ids
                ],
                "format_version": PROJECT_MANIFEST_VERSION,
                "project": project_to_dict(project),
                "revision": revision,
            }
            if os.name == "nt":
                if root_capability is None:
                    raise RepositoryError(
                        "Windows commit requires a pinned projects root",
                        OperationErrorCode.IO_ERROR,
                    )
                return self._commit_transaction_windows(
                    transaction,
                    project,
                    asset_metadata,
                    revision,
                    payload,
                    cancellation,
                    root_capability,
                )
            promoted: list[Path] = []
            publication_state = _CommitPublicationState.PREPARING

            def mark_published() -> None:
                nonlocal publication_state
                publication_state = _CommitPublicationState.PUBLISHED

            with ExitStack() as pinned_assets:
                pinned_windows_assets: list[tuple[AssetMetadata, _WindowsPathHandle]] = []
                try:
                    for asset_id in project.asset_ids:
                        _check_cancellation(cancellation)
                        staged = transaction._staged.get(asset_id)
                        if staged is None:
                            continue
                        destination, is_new = self._promote_staged_asset(transaction, staged)
                        if is_new:
                            promoted.append(destination)
                    _fsync_directory(self.assets_path(transaction.project_id))

                    for asset_id in project.asset_ids:
                        metadata = asset_metadata[asset_id]
                        asset_path = _asset_blob_path(project_directory, metadata)
                        if os.name == "nt":
                            opened_path = pinned_assets.enter_context(
                                _open_pinned_windows_asset(
                                    asset_path,
                                    transaction.project_id,
                                    metadata,
                                )
                            )
                            _verify_pinned_windows_asset(
                                transaction.project_id,
                                metadata,
                                opened_path,
                            )
                            pinned_windows_assets.append((metadata, opened_path))
                        else:
                            candidate_reader.read(asset_id)

                    candidate_snapshot = ProjectSnapshot(project, revision, candidate_reader)
                    _check_cancellation(cancellation)
                    for metadata, opened_path in pinned_windows_assets:
                        _verify_pinned_windows_asset(
                            transaction.project_id,
                            metadata,
                            opened_path,
                        )

                    _publish_project_manifest(
                        self.project_path(transaction.project_id),
                        payload,
                        mark_published,
                    )
                    return candidate_snapshot
                except BaseException as commit_error:
                    if publication_state is _CommitPublicationState.PREPARING and (
                        _manifest_matches_payload(
                            self.project_path(transaction.project_id),
                            payload,
                        )
                    ):
                        publication_state = _CommitPublicationState.PUBLISHED

                    if publication_state is _CommitPublicationState.PUBLISHED:
                        self._record_cleanup_diagnostic_safely(
                            transaction.project_id,
                            "post-publication commit finalization",
                            commit_error,
                        )
                        return cast(ProjectSnapshot, candidate_snapshot)

                    pinned_assets.close()
                    self._rollback_promoted_assets(
                        transaction.project_id,
                        promoted,
                        commit_error,
                    )
                    raise

    def _rollback_promoted_assets(
        self,
        project_id: str,
        promoted: list[Path],
        commit_error: BaseException,
    ) -> None:
        """Best-effort rollback used only before manifest publication."""

        for destination in reversed(promoted):
            try:
                if os.name == "nt":
                    if destination.exists():
                        destination_identity = _capture_windows_cleanup_identity(
                            destination,
                            "promoted asset rollback",
                        )
                        _secure_remove_windows_path(
                            destination,
                            "promoted asset rollback",
                            recursive=False,
                            require_directory=False,
                            expected_identity=destination_identity,
                        )
                else:
                    destination.unlink()
            except FileNotFoundError:
                pass
            except BaseException as cleanup_error:  # noqa: BLE001 - preserve primary error
                commit_error.add_note(
                    f"promoted asset rollback failed for {destination}: {cleanup_error}"
                )
                self._record_cleanup_diagnostic_safely(
                    project_id,
                    "promoted asset rollback",
                    cleanup_error,
                )
        _fsync_directory(self.assets_path(project_id))

    def save(
        self,
        project: ConversionProject,
        *,
        expected_revision: int | None = None,
        cancellation: object | None = None,
    ) -> ProjectSnapshot:
        ensure_project_complete(project)
        _validate_path_component(project.project_id, "project_id")
        _ensure_revision_token(expected_revision, "expected_revision")
        transaction = self.begin_snapshot(
            project.project_id,
            expected_revision=expected_revision,
        )
        return transaction.commit(project, cancellation=cancellation)

    def load_snapshot(self, project_id: str) -> ProjectSnapshot:
        _validate_path_component(project_id, "project_id")
        with self._repository_lock():
            state = self._read_committed_state(project_id)
            if state is None:
                raise ProjectNotFoundError(project_id)
            reader = _FileAssetReader(project_id, self._project_directory(project_id), state.assets)
            return ProjectSnapshot(state.project, state.revision, reader)

    def _parse_draft_payload(self, project_id: str, payload: object) -> DraftRecovery:
        if not isinstance(payload, Mapping):
            raise RepositoryError(
                "draft manifest must be a JSON object",
                OperationErrorCode.SERIALIZATION_ERROR,
            )
        required = {"base_revision", "draft_revision", "format_version", "project", "saved_at_ns"}
        if set(payload) != required:
            raise RepositoryError(
                "draft manifest has unexpected or missing fields",
                OperationErrorCode.SERIALIZATION_ERROR,
            )
        if (
            type(payload["format_version"]) is not int
            or payload["format_version"] != PROJECT_MANIFEST_VERSION
        ):
            raise RepositoryError(
                f"unsupported draft manifest version {payload['format_version']!r}",
                OperationErrorCode.SERIALIZATION_ERROR,
            )
        base_revision = payload["base_revision"]
        if base_revision is not None:
            base_revision = _ensure_non_negative_integer(base_revision, "base_revision")
        draft_revision = _ensure_non_negative_integer(payload["draft_revision"], "draft_revision")
        saved_at_ns = _ensure_non_negative_integer(payload["saved_at_ns"], "saved_at_ns")
        try:
            project = project_from_dict(payload["project"])
        except (ProjectSerializationError, TypeError, ValueError) as error:
            raise RepositoryError(
                f"invalid serialized draft {project_id!r}: {error}",
                OperationErrorCode.SERIALIZATION_ERROR,
            ) from error
        if project.project_id != project_id:
            raise ProjectIdentityError(project_id, project.project_id)
        if project.analysis_complete:
            raise RepositoryError(
                "draft manifest must contain an incomplete project",
                OperationErrorCode.SERIALIZATION_ERROR,
            )
        return DraftRecovery(project, base_revision, draft_revision, saved_at_ns)

    def _read_draft_record_unlocked(self, project_id: str) -> DraftRecovery:
        path = self.draft_path(project_id)
        _reject_link_or_reparse_point(path, "draft manifest")
        if not path.exists():
            raise ProjectNotFoundError(project_id)
        return self._parse_draft_payload(project_id, _read_json(path, f"draft {project_id!r}"))

    def load_draft_record(self, project_id: str) -> DraftRecovery:
        _validate_path_component(project_id, "project_id")
        with self._repository_lock():
            return self._read_draft_record_unlocked(project_id)

    def load_draft(self, project_id: str) -> ConversionProject:
        """Return the incomplete autosave, without changing the committed snapshot."""

        return self.load_draft_record(project_id).project

    def try_load_draft(self, project_id: str) -> DraftRecovery | None:
        try:
            return self.load_draft_record(project_id)
        except ProjectNotFoundError:
            return None

    def save_draft(
        self,
        project: ConversionProject,
        *,
        expected_revision: int | None = None,
        cancellation: object | None = None,
    ) -> None:
        if not isinstance(project, ConversionProject):
            raise TypeError("project must be a ConversionProject")
        if project.analysis_complete:
            raise ValueError("save_draft requires an incomplete project")
        _validate_path_component(project.project_id, "project_id")
        _ensure_revision_token(expected_revision, "expected_revision")
        _check_cancellation(cancellation)
        with self._repository_lock():
            state = self._read_committed_state(project.project_id)
            actual_revision = None if state is None else state.revision
            if actual_revision != expected_revision:
                raise RevisionConflictError(project.project_id, expected_revision, actual_revision)
            old_draft: DraftRecovery | None
            try:
                old_draft = self._read_draft_record_unlocked(project.project_id)
            except (ProjectNotFoundError, RepositoryError):
                old_draft = None
            draft_revision = 0 if old_draft is None else old_draft.draft_revision + 1
            payload = {
                "base_revision": actual_revision,
                "draft_revision": draft_revision,
                "format_version": PROJECT_MANIFEST_VERSION,
                "project": project_to_dict(project),
                "saved_at_ns": time.time_ns(),
            }
            _check_cancellation(cancellation)
            _atomic_write_json(self.draft_path(project.project_id), payload)

    def clear_draft(self, project_id: str) -> None:
        """Remove a recovery draft; the operation is idempotent."""

        _validate_path_component(project_id, "project_id")
        with self._repository_lock():
            path = self.draft_path(project_id)
            windows_identity = (
                _capture_windows_cleanup_identity(path, "draft manifest")
                if os.name == "nt" and path.exists()
                else None
            )
            _reject_link_or_reparse_components(
                self.root,
                path,
                "draft manifest cleanup",
            )
            if windows_identity is None and os.name == "nt":
                return
            if os.name != "nt" and not path.exists():
                return
            if os.name == "nt":
                _secure_remove_windows_path(
                    path,
                    "draft manifest",
                    recursive=False,
                    require_directory=False,
                    expected_identity=windows_identity,
                )
                return
            try:
                path.unlink()
            except FileNotFoundError:
                return
            _fsync_directory(path.parent)

    cleanup_draft = clear_draft
    discard_draft = clear_draft

    def cleanup_staging(self, project_id: str) -> None:
        """Remove orphaned staging directories after an interrupted process.

        Call this only when the application has no active transaction for the
        project.  Normal transaction completion calls the narrower internal
        cleanup that removes only its own transaction directory.
        """

        _validate_path_component(project_id, "project_id")
        with self._repository_lock() as root_capability:
            path = self.staging_path(project_id)
            windows_identity = (
                _capture_windows_cleanup_identity(path, "project staging directory")
                if os.name == "nt" and path.exists()
                else None
            )
            _reject_link_or_reparse_components(
                self.root,
                path,
                "staging cleanup",
            )
            if windows_identity is None and os.name == "nt":
                return
            if os.name != "nt" and not path.exists():
                return
            if os.name == "nt":
                _secure_remove_windows_path(
                    path,
                    "project staging directory",
                    recursive=True,
                    require_directory=True,
                    expected_identity=windows_identity,
                    quarantine_root=self.root,
                    quarantine_root_capability=root_capability,
                )
                return
            if not path.is_dir():
                raise RepositoryError(
                    f"staging path is not a directory: {path}",
                    OperationErrorCode.IO_ERROR,
                )
            shutil.rmtree(path)
            _fsync_directory(path.parent)

    cleanup_orphaned_staging = cleanup_staging

    def cleanup_project(self, project_id: str) -> None:
        """Remove one transient project directory, idempotently and safely.

        The repository owns only the project directory below ``root``.  This
        operation therefore removes manifests, staged assets, and committed
        asset blobs for the selected project, while never receiving or
        traversing a source PDF or an exported EPUB path.  Callers should use
        it after a queue item has finished and again during application close;
        a missing project is already clean.
        """

        _validate_path_component(project_id, "project_id")
        with self._repository_lock() as root_capability:
            project_directory = self._project_directory(project_id)
            windows_identity = (
                _capture_windows_cleanup_identity(project_directory, "project directory")
                if os.name == "nt" and project_directory.exists()
                else None
            )
            _reject_link_or_reparse_components(
                self.root,
                project_directory,
                "project deletion",
            )
            if windows_identity is None and os.name == "nt":
                return
            if os.name != "nt" and not project_directory.exists():
                return
            _ensure_within(self.root, project_directory)
            if os.name == "nt":
                _secure_remove_windows_path(
                    project_directory,
                    "project directory",
                    recursive=True,
                    require_directory=True,
                    expected_identity=windows_identity,
                    quarantine_root=self.root,
                    quarantine_root_capability=root_capability,
                )
                return
            if not project_directory.is_dir():
                project_directory.unlink()
                _fsync_directory(self.root)
                return
            shutil.rmtree(project_directory)
            _fsync_directory(self.root)

    # ``delete`` is the long-standing repository protocol name.  Keep it as
    # an explicit alias so existing composition roots retain the same safe,
    # idempotent cleanup semantics while new queue code can say what it does.
    delete = cleanup_project

    def list_project_ids(self) -> tuple[str, ...]:
        with self._repository_lock():
            if not self.root.exists():
                return ()
            _reject_link_or_reparse_point(self.root, "projects root")
            if not self.root.is_dir():
                raise RepositoryError(
                    f"projects root is not a directory: {self.root}",
                    OperationErrorCode.IO_ERROR,
                )
            identifiers: list[str] = []
            identifiers_by_namespace: dict[str, str] = {}
            for directory_entry in os.scandir(self.root):
                if directory_entry.name.startswith(QUARANTINE_PREFIX):
                    continue
                if not directory_entry.is_dir(follow_symlinks=False):
                    continue
                entry = Path(directory_entry.path)
                if os.name == "nt":
                    entry = _windows_extended_path(entry)
                if _is_link_or_reparse_point(entry):
                    continue
                stored_name = _stored_path_component_name(entry)
                try:
                    _validate_path_component(stored_name, "project_id")
                except ValueError as error:
                    raise RepositoryError(
                        f"stored project identifier {stored_name!r} is not valid: {error}",
                        OperationErrorCode.INVALID_METADATA,
                    ) from error
                has_project_state = (entry / PROJECT_FILE_NAME).is_file() or (
                    entry / DRAFT_FILE_NAME
                ).is_file()
                if not has_project_state:
                    continue
                namespace_key = _windows_namespace_key(stored_name)
                existing = identifiers_by_namespace.get(namespace_key)
                if existing is not None and existing != stored_name:
                    raise RepositoryError(
                        f"project identifiers {existing!r} and {stored_name!r} collide "
                        "in the Windows path namespace",
                        OperationErrorCode.INVALID_METADATA,
                    )
                identifiers_by_namespace[namespace_key] = stored_name
                identifiers.append(stored_name)
            return tuple(sorted(identifiers, key=lambda value: (value.casefold(), value)))

    def autosave(
        self,
        project_id: str,
        *,
        expected_revision: int | None = None,
    ) -> DraftAutosave:
        """Create a caller-driven debounce helper for one project."""

        return DraftAutosave(self, project_id, expected_revision=expected_revision)

    load = load_snapshot
    recover_draft = load_draft


class DraftAutosave:
    """Coalesce rapid draft updates until the caller explicitly flushes them.

    The class intentionally does not create a background timer.  A UI can call
    ``schedule`` on every edit and invoke ``flush`` from its existing debounce
    timer.  ``cancel`` drops only the pending write; ``cleanup`` also removes
    the persisted draft.  Every actual write uses :meth:`LocalProjectRepository.save_draft`.
    """

    def __init__(
        self,
        repository: LocalProjectRepository,
        project_id: str,
        *,
        expected_revision: int | None = None,
    ) -> None:
        _validate_path_component(project_id, "project_id")
        _ensure_revision_token(expected_revision, "expected_revision")
        self._repository = repository
        self._project_id = project_id
        self._expected_revision = expected_revision
        self._pending: tuple[ConversionProject, int | None] | None = None

    @property
    def project_id(self) -> str:
        return self._project_id

    def schedule(
        self,
        project: ConversionProject,
        *,
        expected_revision: int | None | object = _UNSET,
    ) -> None:
        if not isinstance(project, ConversionProject):
            raise TypeError("project must be a ConversionProject")
        if project.project_id != self._project_id:
            raise ProjectIdentityError(self._project_id, project.project_id)
        if project.analysis_complete:
            raise ValueError("DraftAutosave accepts only incomplete projects")
        selected_revision = (
            self._expected_revision if expected_revision is _UNSET else expected_revision
        )
        if selected_revision is not None and (
            type(selected_revision) is not int or selected_revision < 0
        ):
            raise ValueError("expected_revision must be None or a non-negative integer")
        self._pending = (project, selected_revision)

    def flush(self, *, cancellation: object | None = None) -> bool:
        pending = self._pending
        if pending is None:
            return False
        project, expected_revision = pending
        self._repository.save_draft(
            project,
            expected_revision=expected_revision,
            cancellation=cancellation,
        )
        self._pending = None
        return True

    def cancel(self) -> None:
        self._pending = None

    def cleanup(self) -> None:
        self.cancel()
        self._repository.clear_draft(self._project_id)


# Descriptive aliases keep application composition independent from the exact
# adapter naming choice.
FilesystemProjectRepository = LocalProjectRepository
FileProjectRepository = LocalProjectRepository
FileSystemProjectRepository = LocalProjectRepository
LocalFilesystemProjectRepository = LocalProjectRepository
FilesystemProjectSnapshotTransaction = LocalProjectSnapshotTransaction


__all__ = [
    "ASSETS_DIRECTORY_NAME",
    "DRAFT_FILE_NAME",
    "PROJECT_FILE_NAME",
    "PROJECT_MANIFEST_VERSION",
    "STAGING_DIRECTORY_NAME",
    "CleanupDiagnostic",
    "DraftAutosave",
    "DraftRecovery",
    "FileProjectRepository",
    "FileSystemProjectRepository",
    "FilesystemProjectRepository",
    "FilesystemProjectSnapshotTransaction",
    "LocalFilesystemProjectRepository",
    "LocalProjectRepository",
    "LocalProjectSnapshotTransaction",
    "default_projects_root",
]
