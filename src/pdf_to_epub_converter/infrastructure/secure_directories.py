"""Race-resistant creation of application-owned directories.

Windows descendants are opened or created relative to verified directory
handles. A renamed parent therefore cannot redirect a mutation into a junction
target. Each new component is identity-checked through a second lexical handle
chain before a deeper component is created. Returned paths are location labels,
not enduring capabilities; later mutations must reopen the captured identity.
"""

from __future__ import annotations

import ctypes
import ntpath
import os
import secrets
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Final, Self

from . import path_safety

DirectoryCreationHook = Callable[[Path], None]
DirectoryCleanupHook = Callable[[Path], None]

_MAX_UNIQUE_DIRECTORY_ATTEMPTS: Final[int] = 128


class SecureDirectoryError(RuntimeError):
    """Raised when a directory cannot be inspected or created safely."""


@dataclass(frozen=True, slots=True)
class DirectoryIdentity:
    """Stable filesystem identity used to reject path replacement."""

    volume_or_device: int
    file_index: int


@dataclass(frozen=True, slots=True)
class TrustedDirectory:
    """A path paired with the identity captured at its trust boundary."""

    path: Path
    identity: DirectoryIdentity
    final_path_key: str | None

    @classmethod
    def capture(cls, path: Path) -> Self:
        """Capture an existing real directory without retaining OS handles."""

        if not path.is_absolute():
            raise SecureDirectoryError("trusted directory root must be absolute")
        absolute_path = Path(os.path.abspath(path))
        if os.name == "nt":
            handles = _open_windows_directory_chain(absolute_path)
            try:
                identity = handles[-1].identity
                final_path_key = handles[-1].final_path_key()
                reparse_point = path_safety.find_existing_reparse_point(absolute_path)
                if reparse_point is not None:
                    raise SecureDirectoryError(
                        f"directory path contains a reparse point: {reparse_point}"
                    )
                visible_handles = _open_windows_directory_chain(absolute_path)
                try:
                    if visible_handles[-1].identity != identity:
                        raise SecureDirectoryError(
                            f"trusted directory changed while being captured: {absolute_path}"
                        )
                    if visible_handles[-1].final_path_key() != final_path_key:
                        raise SecureDirectoryError(
                            f"trusted directory path changed while being captured: {absolute_path}"
                        )
                finally:
                    _close_windows_handles(visible_handles)
            finally:
                _close_windows_handles(handles)
        else:
            absolute_path = _validate_existing_root(absolute_path)
            status = absolute_path.stat(follow_symlinks=False)
            identity = DirectoryIdentity(status.st_dev, status.st_ino)
            final_path_key = None
        return cls(absolute_path, identity, final_path_key)


def ensure_descendant_directories(
    trusted_root: TrustedDirectory,
    relative_paths: Iterable[Iterable[str]],
    *,
    before_create: DirectoryCreationHook | None = None,
) -> tuple[Path, ...]:
    """Create several descendants while one verified root session is pinned."""

    normalized_paths = tuple(tuple(parts) for parts in relative_paths)
    for parts in normalized_paths:
        for part in parts:
            _validate_child_name(part)

    created_paths: list[Path] = []
    with _PinnedDirectoryChain(
        trusted_root.path,
        expected_identity=trusted_root.identity,
        expected_final_path_key=trusted_root.final_path_key,
    ) as pinned_chain:
        for parts in normalized_paths:
            created_paths.append(pinned_chain.ensure_relative(parts, before_create))
    return tuple(created_paths)


def ensure_descendant_directory(
    trusted_root: TrustedDirectory,
    relative_parts: Iterable[str],
    *,
    before_create: DirectoryCreationHook | None = None,
) -> Path:
    """Create a descendant one component at a time beneath an existing root.

    ``trusted_root`` must already exist. This explicit trust boundary avoids a
    recursive creation operation whose untrusted parent could be replaced with
    a Windows junction between validation and mutation.
    """

    parts = tuple(relative_parts)
    return ensure_descendant_directories(
        trusted_root,
        (parts,),
        before_create=before_create,
    )[0]


def create_unique_directory(
    trusted_parent: TrustedDirectory,
    prefix: str,
    *,
    before_create: DirectoryCreationHook | None = None,
) -> TrustedDirectory:
    """Create and verify a unique child below an existing trusted parent."""

    _validate_child_name(prefix)

    with _PinnedDirectoryChain(
        trusted_parent.path,
        expected_identity=trusted_parent.identity,
        expected_final_path_key=trusted_parent.final_path_key,
    ) as pinned_chain:
        for _attempt in range(_MAX_UNIQUE_DIRECTORY_ATTEMPTS):
            child = trusted_parent.path / f"{prefix}{secrets.token_hex(8)}"
            identity_and_path = pinned_chain.create_unique_child(child, before_create)
            if identity_and_path is not None:
                identity, final_path_key = identity_and_path
                return TrustedDirectory(child, identity, final_path_key)

    raise SecureDirectoryError(
        f"could not allocate a unique directory below trusted parent {trusted_parent.path}"
    )


def quarantine_directory(
    trusted_parent: TrustedDirectory,
    trusted_child: TrustedDirectory,
    *,
    before_quarantine: DirectoryCleanupHook | None = None,
) -> Path:
    """Move a verified child to an unpredictable name by its open handle.

    The returned path names the quarantined original directory. Recursive
    cleanup may operate on that private name without touching a replacement
    installed at the public child path.
    """

    if trusted_child.path.parent != trusted_parent.path:
        raise SecureDirectoryError("quarantined directory must be a direct trusted child")
    if os.name != "nt":
        return _quarantine_directory_portably(
            trusted_parent,
            trusted_child,
            before_quarantine,
        )

    with _PinnedDirectoryChain(
        trusted_parent.path,
        expected_identity=trusted_parent.identity,
        expected_final_path_key=trusted_parent.final_path_key,
    ) as pinned_chain:
        child_handle, _created = _WindowsDirectoryHandle.open_relative(
            pinned_chain.root_handle,
            trusted_child.path.name,
            create_if_missing=None,
            require_delete=True,
        )
        try:
            if child_handle.identity != trusted_child.identity:
                raise SecureDirectoryError(
                    f"directory identity changed before cleanup: {trusted_child.path}"
                )
            _invoke_cleanup_hook(before_quarantine, trusted_child.path)
            quarantine_name = f".cleanup-{secrets.token_hex(16)}"
            child_handle.rename_relative(pinned_chain.root_handle, quarantine_name)
            return child_handle.final_path()
        finally:
            child_handle.close()


def write_file_bytes(
    trusted_root: TrustedDirectory,
    relative_parts: Iterable[str],
    data: bytes,
) -> None:
    """Create a new file through handles rooted at the captured identity.

    Existing names are rejected instead of overwritten so an attacker cannot
    redirect a write through a pre-positioned hard link.
    """

    parts = tuple(relative_parts)
    if not parts:
        raise SecureDirectoryError("file path must contain a filename")
    for part in parts:
        _validate_child_name(part)

    with _PinnedDirectoryChain(
        trusted_root.path,
        expected_identity=trusted_root.identity,
        expected_final_path_key=trusted_root.final_path_key,
    ) as pinned_chain:
        if os.name == "nt":
            pinned_chain.write_file(parts, data)
            return

        destination = pinned_chain.ensure_relative(parts[:-1], None) / parts[-1]
        with destination.open("xb") as destination_file:
            destination_file.write(data)


def _validate_existing_root(root: Path) -> Path:
    if not root.is_absolute():
        raise SecureDirectoryError("trusted directory root must be absolute")
    try:
        reparse_point = path_safety.find_existing_reparse_point(root)
    except OSError as error:
        raise SecureDirectoryError(f"could not inspect trusted directory root {root}") from error
    if reparse_point is not None:
        raise SecureDirectoryError(f"directory path contains a reparse point: {reparse_point}")
    if not root.exists() or not root.is_dir():
        raise SecureDirectoryError(f"trusted directory root does not exist: {root}")
    return Path(os.path.abspath(root))


def _validate_child_name(name: str) -> None:
    if not name or name in {".", ".."} or Path(name).name != name:
        raise SecureDirectoryError(f"unsafe directory component: {name!r}")


def _invoke_creation_hook(
    before_create: DirectoryCreationHook | None,
    child: Path,
) -> None:
    if before_create is None:
        return
    try:
        before_create(child)
    except Exception as error:
        raise SecureDirectoryError(f"directory creation interrupted for {child}") from error


def _invoke_cleanup_hook(
    before_cleanup: DirectoryCleanupHook | None,
    child: Path,
) -> None:
    if before_cleanup is None:
        return
    try:
        before_cleanup(child)
    except Exception as error:
        raise SecureDirectoryError(f"directory cleanup interrupted for {child}") from error


def _quarantine_directory_portably(
    trusted_parent: TrustedDirectory,
    trusted_child: TrustedDirectory,
    before_quarantine: DirectoryCleanupHook | None,
) -> Path:
    child_status = trusted_child.path.stat(follow_symlinks=False)
    current_identity = DirectoryIdentity(child_status.st_dev, child_status.st_ino)
    if current_identity != trusted_child.identity:
        raise SecureDirectoryError(
            f"directory identity changed before cleanup: {trusted_child.path}"
        )
    _invoke_cleanup_hook(before_quarantine, trusted_child.path)
    quarantine_path = trusted_parent.path / f".cleanup-{secrets.token_hex(16)}"
    trusted_child.path.rename(quarantine_path)
    return quarantine_path


def _remove_partial_directory(path: Path) -> None:
    """Remove only the just-created leaf, never anything reached through it."""

    try:
        path.rmdir()
    except FileNotFoundError:
        return
    except OSError as error:
        raise SecureDirectoryError(f"could not remove partial directory {path}") from error


class _PinnedDirectoryChain(AbstractContextManager["_PinnedDirectoryChain"]):
    """Keep existing Windows path components stable during creation."""

    def __init__(
        self,
        root: Path,
        *,
        expected_identity: DirectoryIdentity | None = None,
        expected_final_path_key: str | None = None,
    ) -> None:
        self._handles: list[_WindowsDirectoryHandle] = []
        self._root = root
        self._expected_identity = expected_identity
        self._expected_final_path_key = expected_final_path_key

    def __enter__(self) -> Self:
        if os.name == "nt":
            self._handles = _open_windows_directory_chain(self._root)
            if (
                self._expected_identity is not None
                and self._handles[-1].identity != self._expected_identity
            ):
                self.__exit__(None, None, None)
                raise SecureDirectoryError(f"trusted directory identity changed: {self._root}")
            if (
                self._expected_final_path_key is not None
                and self._handles[-1].final_path_key() != self._expected_final_path_key
            ):
                self.__exit__(None, None, None)
                raise SecureDirectoryError(f"trusted directory final path changed: {self._root}")
        elif self._expected_identity is not None:
            root_status = self._root.stat(follow_symlinks=False)
            current_identity = DirectoryIdentity(root_status.st_dev, root_status.st_ino)
            if current_identity != self._expected_identity:
                raise SecureDirectoryError(f"trusted directory identity changed: {self._root}")
        return self

    @property
    def root_handle(self) -> _WindowsDirectoryHandle:
        """Return the verified root handle for native relative operations."""

        if os.name != "nt" or not self._handles:
            raise RuntimeError("a Windows directory chain is not open")
        return self._handles[-1]

    def ensure_relative(
        self,
        relative_parts: Iterable[str],
        before_create: DirectoryCreationHook | None,
    ) -> Path:
        """Ensure one path, then return to the pinned root for sibling work."""

        starting_handle_count = len(self._handles)
        current = self._root
        try:
            for part in relative_parts:
                child = current / part
                self.ensure_child(child, before_create)
                current = child
            return current
        finally:
            while len(self._handles) > starting_handle_count:
                self._handles.pop().close()

    def ensure_child(
        self,
        child: Path,
        before_create: DirectoryCreationHook | None,
    ) -> None:
        if os.name == "nt":
            if not os.path.lexists(child):
                _invoke_creation_hook(before_create, child)
            handle, created = _WindowsDirectoryHandle.open_relative(
                self._handles[-1],
                child.name,
                create_if_missing=True,
            )
            self._append_verified_handle(child, handle, created)
            return

        created = False
        if not os.path.lexists(child):
            _invoke_creation_hook(before_create, child)
            try:
                child.mkdir()
                created = True
            except FileExistsError:
                pass
            except OSError as error:
                raise SecureDirectoryError(f"could not create directory {child}") from error
        try:
            self._verify_portable_directory(child)
        except Exception:
            if created:
                _remove_partial_directory(child)
            raise

    def create_unique_child(
        self,
        child: Path,
        before_create: DirectoryCreationHook | None,
    ) -> tuple[DirectoryIdentity, str | None] | None:
        _invoke_creation_hook(before_create, child)
        if os.name == "nt":
            try:
                handle, _created = _WindowsDirectoryHandle.open_relative(
                    self._handles[-1],
                    child.name,
                    create_if_missing=False,
                )
            except FileExistsError:
                return None
            self._append_verified_handle(child, handle, created=True)
            identity_and_path = (handle.identity, handle.final_path_key())
            self._handles.pop().close()
            return identity_and_path

        try:
            child.mkdir()
        except FileExistsError:
            return None
        except OSError as error:
            raise SecureDirectoryError(f"could not create directory {child}") from error
        try:
            self._verify_portable_directory(child)
        except Exception:
            _remove_partial_directory(child)
            raise
        child_status = child.stat(follow_symlinks=False)
        return DirectoryIdentity(child_status.st_dev, child_status.st_ino), None

    def write_file(self, relative_parts: tuple[str, ...], data: bytes) -> None:
        """Write one file relative to this chain's verified Windows root."""

        starting_handle_count = len(self._handles)
        current = self._root
        try:
            for part in relative_parts[:-1]:
                child = current / part
                self.ensure_child(child, None)
                current = child
            file_handle = _WindowsFileHandle.open_relative(
                self._handles[-1],
                relative_parts[-1],
            )
            try:
                file_handle.write_all(data)
            finally:
                file_handle.close()
        finally:
            while len(self._handles) > starting_handle_count:
                self._handles.pop().close()

    def _append_verified_handle(
        self,
        child: Path,
        handle: _WindowsDirectoryHandle,
        created: bool,
    ) -> None:
        self._handles.append(handle)
        try:
            visible_handles = _open_windows_directory_chain(child)
            try:
                if visible_handles[-1].identity != handle.identity:
                    raise SecureDirectoryError(f"directory path changed during creation: {child}")
            finally:
                _close_windows_handles(visible_handles)
        except Exception:
            failed_handle = self._handles.pop()
            try:
                if created:
                    failed_handle.mark_for_deletion()
            finally:
                failed_handle.close()
            raise

    @staticmethod
    def _verify_portable_directory(path: Path) -> None:
        if path_safety.is_reparse_point(path):
            raise SecureDirectoryError(f"directory path contains a reparse point: {path}")
        if not path.is_dir():
            raise SecureDirectoryError(f"path is not a real directory: {path}")

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        while self._handles:
            self._handles.pop().close()


def _path_components(path: Path) -> Iterable[Path]:
    absolute_path = Path(os.path.abspath(path))
    current = Path(absolute_path.anchor)
    yield current
    for component_name in absolute_path.parts[1:]:
        current /= component_name
        yield current


def _open_windows_directory_chain(path: Path) -> list[_WindowsDirectoryHandle]:
    components = iter(_path_components(path))
    anchor = next(components)
    handles = [_WindowsDirectoryHandle.open_anchor(anchor)]
    try:
        for component in components:
            handle, _created = _WindowsDirectoryHandle.open_relative(
                handles[-1],
                component.name,
                create_if_missing=None,
            )
            handles.append(handle)
    except Exception:
        _close_windows_handles(handles)
        raise
    return handles


def _close_windows_handles(handles: list[_WindowsDirectoryHandle]) -> None:
    while handles:
        handles.pop().close()


if os.name == "nt":
    from ctypes import wintypes

    _FILE_READ_ATTRIBUTES: Final[int] = 0x0080
    _FILE_SHARE_READ: Final[int] = 0x00000001
    _FILE_SHARE_WRITE: Final[int] = 0x00000002
    _FILE_SHARE_DELETE: Final[int] = 0x00000004
    _OPEN_EXISTING: Final[int] = 3
    _FILE_FLAG_BACKUP_SEMANTICS: Final[int] = 0x02000000
    _FILE_FLAG_OPEN_REPARSE_POINT: Final[int] = 0x00200000
    _FILE_ATTRIBUTE_DIRECTORY: Final[int] = 0x00000010
    _FILE_ATTRIBUTE_REPARSE_POINT: Final[int] = 0x00000400
    _FILE_ATTRIBUTE_NORMAL: Final[int] = 0x00000080
    _DELETE: Final[int] = 0x00010000
    _GENERIC_WRITE: Final[int] = 0x40000000
    _SYNCHRONIZE: Final[int] = 0x00100000
    _FILE_LIST_DIRECTORY: Final[int] = 0x0001
    _FILE_ADD_SUBDIRECTORY: Final[int] = 0x0004
    _FILE_OPEN: Final[int] = 1
    _FILE_CREATE: Final[int] = 2
    _FILE_OPEN_IF: Final[int] = 3
    _FILE_DIRECTORY_FILE: Final[int] = 0x00000001
    _FILE_NON_DIRECTORY_FILE: Final[int] = 0x00000040
    _FILE_SYNCHRONOUS_IO_NONALERT: Final[int] = 0x00000020
    _FILE_OPEN_REPARSE_POINT: Final[int] = 0x00200000
    _OBJ_CASE_INSENSITIVE: Final[int] = 0x00000040
    _FILE_DISPOSITION_INFO_CLASS: Final[int] = 4
    _NT_FILE_RENAME_INFORMATION_CLASS: Final[int] = 10
    _STATUS_OBJECT_NAME_COLLISION: Final[int] = 0xC0000035

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _create_file = _kernel32.CreateFileW
    _create_file.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _create_file.restype = wintypes.HANDLE

    _get_file_information = _kernel32.GetFileInformationByHandle
    _get_file_information.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
    _get_file_information.restype = wintypes.BOOL

    _get_final_path = _kernel32.GetFinalPathNameByHandleW
    _get_final_path.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    _get_final_path.restype = wintypes.DWORD

    _get_long_path = _kernel32.GetLongPathNameW
    _get_long_path.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    _get_long_path.restype = wintypes.DWORD

    _write_file = _kernel32.WriteFile
    _write_file.argtypes = [
        wintypes.HANDLE,
        wintypes.LPCVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    _write_file.restype = wintypes.BOOL

    _close_handle = _kernel32.CloseHandle
    _close_handle.argtypes = [wintypes.HANDLE]
    _close_handle.restype = wintypes.BOOL

    _set_file_information = _kernel32.SetFileInformationByHandle
    _set_file_information.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    _set_file_information.restype = wintypes.BOOL

    _ntdll = ctypes.WinDLL("ntdll")
    _rtl_nt_status_to_dos_error = _ntdll.RtlNtStatusToDosError
    _rtl_nt_status_to_dos_error.argtypes = [ctypes.c_long]
    _rtl_nt_status_to_dos_error.restype = wintypes.ULONG

    class _ByHandleFileInformation(ctypes.Structure):
        _fields_ = [
            ("file_attributes", wintypes.DWORD),
            ("creation_time", wintypes.FILETIME),
            ("last_access_time", wintypes.FILETIME),
            ("last_write_time", wintypes.FILETIME),
            ("volume_serial_number", wintypes.DWORD),
            ("file_size_high", wintypes.DWORD),
            ("file_size_low", wintypes.DWORD),
            ("number_of_links", wintypes.DWORD),
            ("file_index_high", wintypes.DWORD),
            ("file_index_low", wintypes.DWORD),
        ]

    class _UnicodeString(ctypes.Structure):
        _fields_ = [
            ("length", wintypes.USHORT),
            ("maximum_length", wintypes.USHORT),
            ("buffer", wintypes.LPWSTR),
        ]

    class _ObjectAttributes(ctypes.Structure):
        _fields_ = [
            ("length", wintypes.ULONG),
            ("root_directory", wintypes.HANDLE),
            ("object_name", ctypes.POINTER(_UnicodeString)),
            ("attributes", wintypes.ULONG),
            ("security_descriptor", wintypes.LPVOID),
            ("security_quality_of_service", wintypes.LPVOID),
        ]

    class _IoStatusUnion(ctypes.Union):
        _fields_ = [  # noqa: RUF012 - ctypes requires this mutable class descriptor.
            ("status", ctypes.c_long),
            ("pointer", wintypes.LPVOID),
        ]

    class _IoStatusBlock(ctypes.Structure):
        _anonymous_ = ("result",)
        _fields_ = [("result", _IoStatusUnion), ("information", ctypes.c_size_t)]

    class _FileDispositionInformation(ctypes.Structure):
        _fields_ = [("delete_file", wintypes.BOOLEAN)]

    _nt_create_file = _ntdll.NtCreateFile
    _nt_create_file.argtypes = [
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.ULONG,
        ctypes.POINTER(_ObjectAttributes),
        ctypes.POINTER(_IoStatusBlock),
        ctypes.POINTER(ctypes.c_longlong),
        wintypes.ULONG,
        wintypes.ULONG,
        wintypes.ULONG,
        wintypes.ULONG,
        wintypes.LPVOID,
        wintypes.ULONG,
    ]
    _nt_create_file.restype = ctypes.c_long

    _nt_set_information_file = _ntdll.NtSetInformationFile
    _nt_set_information_file.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_IoStatusBlock),
        wintypes.LPVOID,
        wintypes.ULONG,
        ctypes.c_int,
    ]
    _nt_set_information_file.restype = ctypes.c_long


class _WindowsDirectoryHandle:
    """A Windows directory handle used for handle-relative child operations."""

    def __init__(self, value: int, identity: DirectoryIdentity) -> None:
        self._value = value
        self.identity = identity

    @classmethod
    def open_anchor(cls, path: Path) -> Self:
        if os.name != "nt":
            raise RuntimeError("Windows directory handles are unavailable on this platform")

        handle = _create_file(
            str(path),
            _FILE_READ_ATTRIBUTES,
            _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
            None,
            _OPEN_EXISTING,
            _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
        invalid_handle = ctypes.c_void_p(-1).value
        if handle == invalid_handle:
            raise SecureDirectoryError(
                f"could not pin directory {path}: {ctypes.WinError(ctypes.get_last_error())}"
            )

        return cls._from_open_handle(handle, path)

    @classmethod
    def open_relative(
        cls,
        parent: _WindowsDirectoryHandle,
        child_name: str,
        *,
        create_if_missing: bool | None,
        require_delete: bool = False,
    ) -> tuple[Self, bool]:
        """Open or create one child relative to the pinned parent handle.

        Win32's public directory-creation API accepts a path and would resolve
        a swapped parent again. ``NtCreateFile`` accepts ``RootDirectory``, so
        the mutation remains attached to the already verified parent object.
        """

        if os.name != "nt":
            raise RuntimeError("Windows directory handles are unavailable on this platform")

        name_buffer = ctypes.create_unicode_buffer(child_name)
        object_name = _UnicodeString(
            len(child_name) * ctypes.sizeof(ctypes.c_wchar),
            (len(child_name) + 1) * ctypes.sizeof(ctypes.c_wchar),
            ctypes.cast(name_buffer, wintypes.LPWSTR),
        )
        object_attributes = _ObjectAttributes(
            ctypes.sizeof(_ObjectAttributes),
            parent._value,
            ctypes.pointer(object_name),
            _OBJ_CASE_INSENSITIVE,
            None,
            None,
        )
        io_status = _IoStatusBlock()
        output_handle = wintypes.HANDLE()
        if create_if_missing is None:
            disposition = _FILE_OPEN
        elif create_if_missing:
            disposition = _FILE_OPEN_IF
        else:
            disposition = _FILE_CREATE

        desired_access = _FILE_LIST_DIRECTORY | _FILE_READ_ATTRIBUTES | _SYNCHRONIZE
        if create_if_missing is not None:
            desired_access |= _FILE_ADD_SUBDIRECTORY | _DELETE
        elif require_delete:
            desired_access |= _DELETE

        status = _nt_create_file(
            ctypes.byref(output_handle),
            desired_access,
            ctypes.byref(object_attributes),
            ctypes.byref(io_status),
            None,
            _FILE_ATTRIBUTE_DIRECTORY,
            _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
            disposition,
            _FILE_DIRECTORY_FILE | _FILE_SYNCHRONOUS_IO_NONALERT | _FILE_OPEN_REPARSE_POINT,
            None,
            0,
        )
        unsigned_status = status & 0xFFFFFFFF
        if unsigned_status == _STATUS_OBJECT_NAME_COLLISION:
            raise FileExistsError(child_name)
        if status < 0:
            windows_error = _rtl_nt_status_to_dos_error(status)
            raise SecureDirectoryError(
                f"could not open directory component {child_name!r}: "
                f"{ctypes.WinError(windows_error)}"
            )

        handle_value = output_handle.value
        if handle_value is None:
            raise SecureDirectoryError(
                f"Windows returned no handle for directory component {child_name!r}"
            )
        created = io_status.information == 2
        return cls._from_open_handle(handle_value, Path(child_name)), created

    @classmethod
    def _from_open_handle(cls, handle: int, path: Path) -> Self:
        result: Self | None = None
        try:
            information = _ByHandleFileInformation()
            if not _get_file_information(handle, ctypes.byref(information)):
                raise SecureDirectoryError(
                    f"could not inspect pinned directory {path}: "
                    f"{ctypes.WinError(ctypes.get_last_error())}"
                )
            if information.file_attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
                raise SecureDirectoryError(f"directory path contains a reparse point: {path}")
            if not information.file_attributes & _FILE_ATTRIBUTE_DIRECTORY:
                raise SecureDirectoryError(f"path is not a directory: {path}")
            identity = DirectoryIdentity(
                int(information.volume_serial_number),
                (int(information.file_index_high) << 32) | int(information.file_index_low),
            )
            result = cls(handle, identity)
        except Exception:
            _close_handle(handle)
            raise
        assert result is not None
        return result

    def mark_for_deletion(self) -> None:
        """Delete an empty partial directory by identity when this handle closes."""

        deletion = _FileDispositionInformation(True)
        if not _set_file_information(
            self._value,
            _FILE_DISPOSITION_INFO_CLASS,
            ctypes.byref(deletion),
            ctypes.sizeof(deletion),
        ):
            raise SecureDirectoryError(
                "could not remove a partially created directory: "
                f"{ctypes.WinError(ctypes.get_last_error())}"
            )

    def rename_relative(
        self,
        parent: _WindowsDirectoryHandle,
        destination_name: str,
    ) -> None:
        """Rename this opened directory beneath a pinned parent handle."""

        _validate_child_name(destination_name)
        name_type = wintypes.WCHAR * len(destination_name)

        class _FileRenameInformation(ctypes.Structure):
            _fields_ = [
                ("replace_if_exists", wintypes.BOOLEAN),
                ("root_directory", wintypes.HANDLE),
                ("file_name_length", wintypes.DWORD),
                ("file_name", name_type),
            ]

        rename_information = _FileRenameInformation()
        rename_information.replace_if_exists = False
        rename_information.root_directory = parent._value
        rename_information.file_name_length = len(destination_name.encode("utf-16-le"))
        rename_information.file_name = destination_name
        io_status = _IoStatusBlock()
        status = _nt_set_information_file(
            self._value,
            ctypes.byref(io_status),
            ctypes.byref(rename_information),
            ctypes.sizeof(rename_information),
            _NT_FILE_RENAME_INFORMATION_CLASS,
        )
        if status < 0:
            windows_error = _rtl_nt_status_to_dos_error(status)
            raise SecureDirectoryError(
                f"could not quarantine opened directory: {ctypes.WinError(windows_error)}"
            )

    def final_path(self) -> Path:
        """Return the current path of this handle after a quarantine rename."""

        buffer_size = 32_768
        buffer = ctypes.create_unicode_buffer(buffer_size)
        length = _get_final_path(self._value, buffer, buffer_size, 0)
        if length == 0 or length >= buffer_size:
            raise SecureDirectoryError(
                "could not resolve quarantined directory: "
                f"{ctypes.WinError(ctypes.get_last_error())}"
            )
        final_path = str(buffer.value)
        if final_path.startswith("\\\\?\\UNC\\"):
            final_path = f"\\\\{final_path[8:]}"
        elif final_path.startswith("\\\\?\\"):
            final_path = final_path[4:]
        return Path(final_path)

    def final_path_key(self) -> str:
        """Return a case-folded long-path key for alias-tolerant comparison."""

        final_path = str(self.final_path())
        buffer_size = 32_768
        buffer = ctypes.create_unicode_buffer(buffer_size)
        length = _get_long_path(final_path, buffer, buffer_size)
        if 0 < length < buffer_size:
            final_path = str(buffer.value)
        return ntpath.normcase(ntpath.normpath(final_path))

    def close(self) -> None:
        if self._value:
            _close_handle(self._value)
            self._value = 0


class _WindowsFileHandle:
    """A writable file opened relative to a verified directory handle."""

    def __init__(self, value: int) -> None:
        self._value = value

    @classmethod
    def open_relative(
        cls,
        parent: _WindowsDirectoryHandle,
        filename: str,
    ) -> Self:
        if os.name != "nt":
            raise RuntimeError("Windows file handles are unavailable on this platform")

        name_buffer = ctypes.create_unicode_buffer(filename)
        object_name = _UnicodeString(
            len(filename) * ctypes.sizeof(ctypes.c_wchar),
            (len(filename) + 1) * ctypes.sizeof(ctypes.c_wchar),
            ctypes.cast(name_buffer, wintypes.LPWSTR),
        )
        object_attributes = _ObjectAttributes(
            ctypes.sizeof(_ObjectAttributes),
            parent._value,
            ctypes.pointer(object_name),
            _OBJ_CASE_INSENSITIVE,
            None,
            None,
        )
        io_status = _IoStatusBlock()
        output_handle = wintypes.HANDLE()
        status = _nt_create_file(
            ctypes.byref(output_handle),
            _GENERIC_WRITE | _FILE_READ_ATTRIBUTES | _SYNCHRONIZE,
            ctypes.byref(object_attributes),
            ctypes.byref(io_status),
            None,
            _FILE_ATTRIBUTE_NORMAL,
            _FILE_SHARE_READ,
            _FILE_CREATE,
            _FILE_NON_DIRECTORY_FILE | _FILE_SYNCHRONOUS_IO_NONALERT | _FILE_OPEN_REPARSE_POINT,
            None,
            0,
        )
        if status < 0:
            windows_error = _rtl_nt_status_to_dos_error(status)
            raise SecureDirectoryError(
                f"could not open writable file {filename!r}: {ctypes.WinError(windows_error)}"
            )
        handle_value = output_handle.value
        if handle_value is None:
            raise SecureDirectoryError(f"Windows returned no handle for file {filename!r}")

        information = _ByHandleFileInformation()
        if not _get_file_information(handle_value, ctypes.byref(information)):
            _close_handle(handle_value)
            raise SecureDirectoryError(
                f"could not inspect writable file {filename!r}: "
                f"{ctypes.WinError(ctypes.get_last_error())}"
            )
        if information.file_attributes & (
            _FILE_ATTRIBUTE_DIRECTORY | _FILE_ATTRIBUTE_REPARSE_POINT
        ):
            _close_handle(handle_value)
            raise SecureDirectoryError(f"writable path is not a regular file: {filename!r}")
        return cls(handle_value)

    def write_all(self, data: bytes) -> None:
        """Write all bytes, checking each native write result."""

        offset = 0
        while offset < len(data):
            chunk = data[offset : offset + 1024 * 1024]
            buffer = ctypes.create_string_buffer(chunk)
            written = wintypes.DWORD()
            if not _write_file(
                self._value,
                buffer,
                len(chunk),
                ctypes.byref(written),
                None,
            ):
                raise SecureDirectoryError(
                    f"could not write workspace file: {ctypes.WinError(ctypes.get_last_error())}"
                )
            if written.value == 0:
                raise SecureDirectoryError("Windows wrote zero bytes to a workspace file")
            offset += int(written.value)

    def close(self) -> None:
        if self._value:
            _close_handle(self._value)
            self._value = 0
