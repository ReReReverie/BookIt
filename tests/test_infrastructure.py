"""Focused tests for the shared application infrastructure."""

from __future__ import annotations

import ctypes
import gc
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from pdf_to_epub_converter.domain.contracts import (
    CancellationRequested,
    CancellationToken,
    ProgressReporter,
)
from pdf_to_epub_converter.domain.models import ProgressStage, ProgressUpdate
from pdf_to_epub_converter.infrastructure import (
    AnalysisProgressAggregator,
    ApplicationPathError,
    ApplicationPaths,
    CancellationTokenSource,
    FilenameError,
    PathNotFoundError,
    PathTypeError,
    PlatformNotSupportedError,
    QtUnavailableError,
    TaskError,
    TaskRunner,
    TaskState,
    TemporaryWorkspace,
    TemporaryWorkspaceError,
    is_windows_reserved_name,
    open_file,
    open_folder,
    path_safety,
    qt_available,
    sanitize_filename,
    secure_directories,
    suggested_epub_filename,
)
from pdf_to_epub_converter.infrastructure.filenames import DEFAULT_EPUB_BASENAME
from pdf_to_epub_converter.infrastructure.progress import ExportProgressAggregator


def _create_windows_junction(link: Path, target: Path) -> None:
    completed = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        pytest.skip(f"junction creation is unavailable: {completed.stderr.strip()}")


def _replace_directory(path: Path, original_path: Path, replacement: Path) -> None:
    path.rename(original_path)
    replacement.rename(path)


def _windows_short_path(path: Path) -> Path:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetShortPathNameW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_ulong,
    ]
    kernel32.GetShortPathNameW.restype = ctypes.c_ulong
    buffer = ctypes.create_unicode_buffer(32_768)
    length = kernel32.GetShortPathNameW(str(path), buffer, len(buffer))
    if length == 0 or length >= len(buffer):
        pytest.skip("Windows short-path aliases are unavailable")
    return Path(buffer.value)


def test_cancellation_source_is_a_domain_token_and_cancel_is_single_winner() -> None:
    source = CancellationTokenSource()
    assert isinstance(source.token, CancellationToken)
    assert not source.is_cancelled

    barrier = threading.Barrier(24)

    def request_cancellation() -> bool:
        barrier.wait()
        return source.cancel()

    with ThreadPoolExecutor(max_workers=24) as executor:
        results = list(executor.map(lambda _: request_cancellation(), range(24)))

    assert sum(results) == 1
    assert source.is_cancelled
    assert source.token.is_cancelled
    with pytest.raises(CancellationRequested):
        source.token.raise_if_cancelled()
    assert not source.cancel()


@pytest.mark.skipif(not qt_available(), reason="PySide6 is unavailable")
def test_task_runner_close_cancels_outstanding_operation_before_waiting() -> None:
    runner = TaskRunner()
    started = threading.Event()

    def operation(token: CancellationToken, _progress: ProgressReporter) -> object:
        started.set()
        while True:
            token.raise_if_cancelled()

    handle = runner.submit(operation)
    assert started.wait(timeout=5)

    runner.close(wait=True)

    assert handle.done
    assert handle.state is TaskState.CANCELLED
    with pytest.raises(CancellationRequested):
        handle.result()


def test_analysis_progress_never_regresses_when_adapter_reports_old_units() -> None:
    updates: list[int] = []
    aggregator = AnalysisProgressAggregator(
        callback=lambda progress: updates.append(progress.completed)
    )

    normalized = [
        aggregator.report(ProgressUpdate(ProgressStage.ANALYSIS, completed, 4))
        for completed in (0, 3, 1, 4)
    ]

    assert [progress.completed for progress in normalized] == [0, 3, 3, 4]
    assert [progress.fraction for progress in normalized] == sorted(
        progress.fraction for progress in normalized
    )
    assert updates == [0, 3, 3, 4]


def test_export_progress_aggregates_generation_and_validation_monotonically() -> None:
    aggregator = ExportProgressAggregator()
    overall = [
        aggregator.report(ProgressUpdate(ProgressStage.EXPORT, 0, 2)).fraction,
        aggregator.report(ProgressUpdate(ProgressStage.EXPORT, 2, 2)).fraction,
        aggregator.report(ProgressUpdate(ProgressStage.VALIDATION, 0, 2)).fraction,
        aggregator.report(ProgressUpdate(ProgressStage.VALIDATION, 1, 2)).fraction,
        aggregator.report(ProgressUpdate(ProgressStage.VALIDATION, 2, 2)).fraction,
    ]

    assert overall == sorted(overall)
    assert overall[-1] == pytest.approx(1.0)


def test_application_paths_are_injectable_and_reject_project_traversal(tmp_path: Path) -> None:
    local_app_data = tmp_path / "local-app-data"
    local_app_data.mkdir()
    paths = ApplicationPaths(local_app_data)
    paths.ensure_directories()

    assert paths.application_root == tmp_path / "local-app-data" / "PDFToEPUBConverter"
    assert paths.projects_dir.is_dir()
    assert paths.cache_dir.is_dir()
    assert paths.temp_dir.is_dir()
    assert paths.ensure_project_dir("project-1").is_dir()

    with pytest.raises(ApplicationPathError):
        paths.project_dir("..")
    with pytest.raises(ApplicationPathError):
        paths.project_dir("nested/project")


def test_application_creation_hook_fails_before_portable_mutation(tmp_path: Path) -> None:
    local_app_data = tmp_path / "local-app-data"
    local_app_data.mkdir()

    def interrupt_creation(_candidate: Path) -> None:
        raise RuntimeError("injected creation race")

    paths = ApplicationPaths(
        local_app_data,
        directory_creation_hook=interrupt_creation,
    )
    with pytest.raises(ApplicationPathError, match="interrupted"):
        paths.ensure_directories()

    assert list(local_app_data.iterdir()) == []


def test_application_paths_require_localappdata_when_not_injected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    with pytest.raises(ApplicationPathError, match="LOCALAPPDATA"):
        ApplicationPaths()


def test_application_paths_do_not_create_a_missing_trust_root(tmp_path: Path) -> None:
    missing_root = tmp_path / "missing-local-app-data"

    with pytest.raises(ApplicationPathError, match="could not open directory component"):
        ApplicationPaths(missing_root)

    assert not missing_root.exists()


def test_application_and_workspace_paths_reject_simulated_reparse_parent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unsafe_parent = tmp_path / "simulated-reparse"
    unsafe_parent.mkdir()
    monkeypatch.setattr(
        path_safety,
        "find_existing_reparse_point",
        lambda _path: unsafe_parent,
    )

    with pytest.raises(ApplicationPathError, match="reparse point"):
        ApplicationPaths(unsafe_parent)
    with (
        pytest.raises(TemporaryWorkspaceError, match="reparse point"),
        TemporaryWorkspace(unsafe_parent),
    ):
        pass

    assert list(unsafe_parent.iterdir()) == []


def test_reparse_detection_uses_windows_file_attributes_portably(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class ReparsePointStatus:
        st_file_attributes = 0x0400

    monkeypatch.setattr(Path, "lstat", lambda _path: ReparsePointStatus())

    assert path_safety.is_reparse_point(tmp_path)


@pytest.mark.skipif(os.name != "nt", reason="Windows junction regression")
def test_windows_junction_roots_are_rejected_without_mutating_target(tmp_path: Path) -> None:
    external_target = tmp_path / "external-target"
    external_target.mkdir()
    marker = external_target / "keep.txt"
    marker.write_text("unchanged", encoding="utf-8")
    junction = tmp_path / "junction"

    completed = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(external_target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        pytest.skip(f"junction creation is unavailable: {completed.stderr.strip()}")

    try:
        with pytest.raises(ApplicationPathError, match="reparse point"):
            ApplicationPaths(junction).ensure_directories()
        with (
            pytest.raises(TemporaryWorkspaceError, match="reparse point"),
            TemporaryWorkspace(junction),
        ):
            pass

        assert marker.read_text(encoding="utf-8") == "unchanged"
        assert list(external_target.iterdir()) == [marker]
    finally:
        junction.rmdir()


def test_temporary_workspace_cleans_up_on_success_error_and_cancellation(
    tmp_path: Path,
) -> None:
    with TemporaryWorkspace(tmp_path) as workspace:
        workspace_path = workspace.path
        workspace.write_text("output.epub", "temporary")
    assert not workspace_path.exists()

    with pytest.raises(RuntimeError), TemporaryWorkspace(tmp_path) as workspace:
        failed_path = workspace.path
        raise RuntimeError("operation failed")
    assert not failed_path.exists()

    with pytest.raises(CancellationRequested), TemporaryWorkspace(tmp_path) as workspace:
        cancelled_path = workspace.path
        raise CancellationRequested()
    assert not cancelled_path.exists()


def test_temporary_workspace_rejects_a_nonexistent_caller_parent(tmp_path: Path) -> None:
    missing_parent = tmp_path / "missing-parent"

    with (
        pytest.raises(TemporaryWorkspaceError, match="could not open directory component"),
        TemporaryWorkspace(missing_parent),
    ):
        pass

    assert not missing_parent.exists()


def test_temporary_workspace_creation_hook_leaves_parent_unchanged(tmp_path: Path) -> None:
    entries_before = list(tmp_path.iterdir())

    def interrupt_creation(_candidate: Path) -> None:
        raise RuntimeError("injected creation race")

    with (
        pytest.raises(TemporaryWorkspaceError, match="could not create"),
        TemporaryWorkspace(tmp_path, directory_creation_hook=interrupt_creation),
    ):
        pass

    assert list(tmp_path.iterdir()) == entries_before


@pytest.mark.skipif(os.name != "nt", reason="Windows junction race regression")
def test_application_creation_race_does_not_mutate_junction_target(tmp_path: Path) -> None:
    local_app_data = tmp_path / "local-app-data"
    local_app_data.mkdir()
    original_parent = tmp_path / "original-local-app-data"
    external_target = tmp_path / "external-target"
    external_target.mkdir()
    marker = external_target / "keep.bin"
    marker.write_bytes(b"unchanged application target")
    target_listing_before = [entry.name for entry in external_target.iterdir()]

    def replace_parent_with_junction(_candidate: Path) -> None:
        local_app_data.rename(original_parent)
        _create_windows_junction(local_app_data, external_target)

    paths = ApplicationPaths(
        local_app_data,
        directory_creation_hook=replace_parent_with_junction,
    )
    try:
        with pytest.raises(ApplicationPathError, match="reparse point"):
            paths.ensure_directories()

        assert marker.read_bytes() == b"unchanged application target"
        assert [entry.name for entry in external_target.iterdir()] == target_listing_before
        assert list(original_parent.iterdir()) == []
    finally:
        if local_app_data.is_junction():
            local_app_data.rmdir()


@pytest.mark.skipif(os.name != "nt", reason="Windows junction race regression")
def test_workspace_creation_race_cleans_partial_without_mutating_target(
    tmp_path: Path,
) -> None:
    workspace_parent = tmp_path / "workspace-parent"
    workspace_parent.mkdir()
    original_parent = tmp_path / "original-workspace-parent"
    external_target = tmp_path / "external-target"
    external_target.mkdir()
    marker = external_target / "keep.bin"
    marker.write_bytes(b"unchanged workspace target")
    target_listing_before = [entry.name for entry in external_target.iterdir()]

    def replace_parent_with_junction(_candidate: Path) -> None:
        workspace_parent.rename(original_parent)
        _create_windows_junction(workspace_parent, external_target)

    try:
        with (
            pytest.raises(TemporaryWorkspaceError, match="could not create"),
            TemporaryWorkspace(
                workspace_parent,
                directory_creation_hook=replace_parent_with_junction,
            ),
        ):
            pass

        assert marker.read_bytes() == b"unchanged workspace target"
        assert [entry.name for entry in external_target.iterdir()] == target_listing_before
        assert list(original_parent.iterdir()) == []
    finally:
        if workspace_parent.is_junction():
            workspace_parent.rmdir()


@pytest.mark.skipif(os.name != "nt", reason="Windows identity race regression")
def test_application_rejects_ordinary_trust_root_replacement(tmp_path: Path) -> None:
    local_app_data = tmp_path / "local-app-data"
    local_app_data.mkdir()
    original_root = tmp_path / "original-local-app-data"
    attacker_root = tmp_path / "attacker-root"
    attacker_root.mkdir()
    marker = attacker_root / "keep.txt"
    marker.write_text("unchanged", encoding="utf-8")
    paths = ApplicationPaths(
        local_app_data,
        directory_creation_hook=lambda _candidate: _replace_directory(
            local_app_data,
            original_root,
            attacker_root,
        ),
    )

    try:
        with pytest.raises(ApplicationPathError):
            paths.ensure_directories()

        assert (local_app_data / marker.name).read_text(encoding="utf-8") == "unchanged"
        assert [entry.name for entry in local_app_data.iterdir()] == ["keep.txt"]
        assert list(original_root.iterdir()) == []
    finally:
        if local_app_data.exists() and not attacker_root.exists():
            local_app_data.rename(attacker_root)
        if original_root.exists() and not local_app_data.exists():
            original_root.rename(local_app_data)


@pytest.mark.skipif(os.name != "nt", reason="Windows identity race regression")
def test_workspace_rejects_ordinary_trust_root_replacement(tmp_path: Path) -> None:
    workspace_parent = tmp_path / "workspace-parent"
    workspace_parent.mkdir()
    original_parent = tmp_path / "original-workspace-parent"
    attacker_parent = tmp_path / "attacker-parent"
    attacker_parent.mkdir()
    marker = attacker_parent / "keep.txt"
    marker.write_text("unchanged", encoding="utf-8")
    workspace = TemporaryWorkspace(
        workspace_parent,
        directory_creation_hook=lambda _candidate: _replace_directory(
            workspace_parent,
            original_parent,
            attacker_parent,
        ),
    )

    try:
        with pytest.raises(TemporaryWorkspaceError, match="could not create"):
            workspace.__enter__()

        assert (workspace_parent / marker.name).read_text(encoding="utf-8") == "unchanged"
        assert [entry.name for entry in workspace_parent.iterdir()] == ["keep.txt"]
        assert list(original_parent.iterdir()) == []
    finally:
        if workspace_parent.exists() and not attacker_parent.exists():
            workspace_parent.rename(attacker_parent)
        if original_parent.exists() and not workspace_parent.exists():
            original_parent.rename(workspace_parent)


@pytest.mark.skipif(os.name != "nt", reason="Windows cleanup race regression")
def test_workspace_cleanup_preserves_ordinary_replacement(tmp_path: Path) -> None:
    replacement_path: Path | None = None

    def replace_workspace(workspace_path: Path) -> None:
        nonlocal replacement_path
        original_path = workspace_path.with_name(f"{workspace_path.name}-original")
        workspace_path.rename(original_path)
        workspace_path.mkdir()
        replacement_path = workspace_path
        (workspace_path / "attacker.txt").write_text("preserve", encoding="utf-8")

    with TemporaryWorkspace(tmp_path, directory_cleanup_hook=replace_workspace) as workspace:
        workspace.write_text("owned.txt", "delete me")

    assert replacement_path is not None
    assert (replacement_path / "attacker.txt").read_text(encoding="utf-8") == "preserve"
    assert [entry.name for entry in replacement_path.iterdir()] == ["attacker.txt"]


@pytest.mark.skipif(os.name != "nt", reason="Windows cleanup race regression")
def test_workspace_cleanup_preserves_junction_target(tmp_path: Path) -> None:
    external_target = tmp_path / "external-target"
    external_target.mkdir()
    marker = external_target / "keep.bin"
    marker.write_bytes(b"unchanged cleanup target")
    workspace_path: Path | None = None

    def replace_workspace_with_junction(path: Path) -> None:
        nonlocal workspace_path
        original_path = path.with_name(f"{path.name}-original")
        path.rename(original_path)
        _create_windows_junction(path, external_target)
        workspace_path = path

    try:
        with TemporaryWorkspace(
            tmp_path,
            directory_cleanup_hook=replace_workspace_with_junction,
        ) as workspace:
            workspace.write_text("owned.txt", "delete me")

        assert marker.read_bytes() == b"unchanged cleanup target"
        assert [entry.name for entry in external_target.iterdir()] == ["keep.bin"]
        assert workspace_path is not None and workspace_path.is_junction()
    finally:
        if workspace_path is not None and workspace_path.is_junction():
            workspace_path.rmdir()


@pytest.mark.skipif(os.name != "nt", reason="Windows handle-backed write regression")
def test_workspace_write_rejects_directory_identity_replacement(tmp_path: Path) -> None:
    with TemporaryWorkspace(tmp_path) as workspace:
        workspace_path = workspace.path
        original_path = workspace_path.with_name(f"{workspace_path.name}-original")
        workspace_path.rename(original_path)
        workspace_path.mkdir()
        marker = workspace_path / "keep.txt"
        marker.write_text("unchanged", encoding="utf-8")
        try:
            with pytest.raises(TemporaryWorkspaceError, match="safely write"):
                workspace.write_text("redirected.txt", "must not be written")

            assert marker.read_text(encoding="utf-8") == "unchanged"
            assert not (workspace_path / "redirected.txt").exists()
        finally:
            marker.unlink()
            workspace_path.rmdir()
            original_path.rename(workspace_path)


def test_workspace_write_refuses_to_overwrite_existing_names(tmp_path: Path) -> None:
    with TemporaryWorkspace(tmp_path) as workspace:
        workspace.write_text("result.txt", "original")

        with pytest.raises(TemporaryWorkspaceError, match="safely write"):
            workspace.write_text("result.txt", "replacement")

        assert workspace.lexical_path_for("result.txt").read_text(encoding="utf-8") == "original"


@pytest.mark.skipif(os.name != "nt", reason="Windows ctypes layout regression")
def test_windows_disposition_uses_one_byte_boolean_and_handles_do_not_leak(
    tmp_path: Path,
) -> None:
    assert ctypes.sizeof(secure_directories._FileDispositionInformation) == 1

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetProcessHandleCount.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel32.GetProcessHandleCount.restype = ctypes.c_int
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p

    def process_handle_count() -> int:
        count = ctypes.c_ulong()
        succeeded = kernel32.GetProcessHandleCount(
            kernel32.GetCurrentProcess(),
            ctypes.byref(count),
        )
        assert succeeded
        return int(count.value)

    handles_before = process_handle_count()
    for index in range(100):
        with TemporaryWorkspace(tmp_path) as workspace:
            workspace.write_text(f"cycle-{index}.txt", "temporary")
    gc.collect()

    assert process_handle_count() <= handles_before + 2


@pytest.mark.skipif(os.name != "nt", reason="Windows short-path regression")
def test_workspace_cleanup_accepts_genuine_windows_short_path_alias(tmp_path: Path) -> None:
    long_parent = tmp_path / "Workspace Parent With Long Name"
    long_parent.mkdir()
    short_parent = _windows_short_path(long_parent)
    if short_parent == long_parent:
        pytest.skip("8.3 aliases are not enabled for this volume")

    with TemporaryWorkspace(short_parent) as workspace:
        workspace_path = workspace.path
        workspace.write_text("result.txt", "temporary")

    assert not workspace_path.exists()
    assert list(long_parent.iterdir()) == []


def test_temporary_workspace_rejects_paths_that_escape_its_directory(tmp_path: Path) -> None:
    with (
        TemporaryWorkspace(tmp_path) as workspace,
        pytest.raises(TemporaryWorkspaceError, match="escapes"),
    ):
        workspace.lexical_path_for("../outside.txt")


@pytest.mark.parametrize(
    "unsafe_prefix",
    [r"..\escaped-", "../escaped-", r"C:\escaped-"],
)
def test_temporary_workspace_rejects_prefixes_with_windows_or_posix_paths(
    tmp_path: Path,
    unsafe_prefix: str,
) -> None:
    escaped_directories_before = set(tmp_path.parent.glob("escaped-*"))

    with pytest.raises(TemporaryWorkspaceError, match="prefix"):
        TemporaryWorkspace(tmp_path, prefix=unsafe_prefix)

    assert set(tmp_path.parent.glob("escaped-*")) == escaped_directories_before


def test_temporary_workspace_division_uses_contained_path_joining(tmp_path: Path) -> None:
    with TemporaryWorkspace(tmp_path) as workspace:
        safe_path = workspace / r"nested\book.epub"
        assert safe_path == workspace.path / "nested" / "book.epub"

        with pytest.warns(DeprecationWarning, match="lexical only"):
            assert workspace.path_for("book.epub") == workspace.path / "book.epub"

        with pytest.raises(TemporaryWorkspaceError, match="escapes"):
            _ = workspace / "../outside.epub"
        with pytest.raises(TemporaryWorkspaceError, match="escapes"):
            _ = workspace / r"..\outside.epub"
        with pytest.raises(TemporaryWorkspaceError, match="relative"):
            _ = workspace / r"C:\outside.epub"
        with pytest.raises(TemporaryWorkspaceError, match="colon"):
            workspace.lexical_path_for(r"safe\Y:outside.txt")


def test_filename_sanitization_handles_invalid_and_reserved_windows_names() -> None:
    assert sanitize_filename('  Quarterly: "Results"?.pdf  ') == "Quarterly_ _Results__.pdf"
    assert sanitize_filename("CON.epub") == "CON_.epub"
    assert is_windows_reserved_name("con.txt")
    assert not is_windows_reserved_name("contents.txt")


@pytest.mark.parametrize(
    ("unsafe_name", "expected_name"),
    [
        ("CON.tar.gz", "CON_.tar.gz"),
        ("aux.backup.zip", "aux_.backup.zip"),
        ("LPT9.release.epub", "LPT9_.release.epub"),
    ],
)
def test_filename_sanitization_checks_reserved_basename_before_first_dot(
    unsafe_name: str,
    expected_name: str,
) -> None:
    assert is_windows_reserved_name(unsafe_name)
    assert sanitize_filename(unsafe_name) == expected_name


@pytest.mark.parametrize(
    ("unsafe_name", "expected_name"),
    [
        ("COM¹", "COM¹_"),
        ("com².txt", "com²_.txt"),
        ("LPT³.backup.epub", "LPT³_.backup.epub"),
        ("lpt¹. ", "lpt¹_"),
        ("COM² .tar.gz", "COM²_.tar.gz"),
    ],
)
def test_superscript_windows_device_names_are_reserved(
    unsafe_name: str,
    expected_name: str,
) -> None:
    assert is_windows_reserved_name(unsafe_name)
    sanitized_name = sanitize_filename(unsafe_name)
    assert sanitized_name == expected_name
    assert not is_windows_reserved_name(sanitized_name)


def test_filename_sanitization_uses_bounded_fallback_for_oversized_extensions() -> None:
    oversized_extension_name = f"report.{('x' * 100)}"

    result = sanitize_filename(oversized_extension_name, max_length=20)
    repeated_result = sanitize_filename(oversized_extension_name, max_length=20)
    custom_fallback = sanitize_filename(
        oversized_extension_name,
        fallback="safe-output",
        max_length=20,
    )

    assert result == DEFAULT_EPUB_BASENAME
    assert repeated_result == result
    assert custom_fallback == "safe-output"
    assert len(result) <= 20
    assert len(custom_fallback) <= 20
    assert not is_windows_reserved_name(result)


def test_suggested_epub_filename_adds_extension_and_resolves_case_insensitive_conflicts(
    tmp_path: Path,
) -> None:
    (tmp_path / "Book.epub").write_text("existing", encoding="utf-8")
    (tmp_path / "Book (1).epub").write_text("existing", encoding="utf-8")

    suggestion = suggested_epub_filename(r"C:\Books\Book.pdf", destination_dir=tmp_path)
    assert suggestion == "Book (2).epub"

    assert (
        suggested_epub_filename(
            "CON.pdf",
            existing_names=["con_.epub"],
        )
        == "CON_ (1).epub"
    )

    with pytest.raises(FilenameError):
        suggested_epub_filename("book.pdf", destination_dir=tmp_path / "missing")


def test_suggested_epub_filename_normalizes_windows_trailing_dots_and_spaces() -> None:
    suggestion = suggested_epub_filename(
        "book.pdf",
        existing_names=["BOOK.EPUB.", "book (1).EPUB "],
    )

    assert suggestion == "book (2).epub"


def test_open_helpers_raise_explicit_errors_without_invoking_a_shell(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = tmp_path / "missing.pdf"
    with pytest.raises(PathNotFoundError):
        open_file(missing)

    folder = tmp_path / "folder"
    folder.mkdir()
    with pytest.raises(PathTypeError):
        open_file(folder)

    file_path = tmp_path / "book.epub"
    file_path.write_text("epub", encoding="utf-8")
    with pytest.raises(PathTypeError):
        open_folder(file_path)

    monkeypatch.setattr(
        "pdf_to_epub_converter.infrastructure.external_open.sys.platform",
        "linux",
    )
    with pytest.raises(PlatformNotSupportedError):
        open_file(file_path)


def test_qt_import_guard_blocks_pyside6_before_task_runner_import() -> None:
    project_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    source_root = project_root / "src"
    pythonpath_entries = [str(source_root)]
    existing_pythonpath = environment.get("PYTHONPATH")
    if existing_pythonpath:
        pythonpath_entries.append(existing_pythonpath)
    environment["PYTHONPATH"] = os.pathsep.join(pythonpath_entries)
    script = """
from importlib.abc import MetaPathFinder
import sys


class BlockPySide6(MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname == "PySide6" or fullname.startswith("PySide6."):
            raise ModuleNotFoundError("PySide6 intentionally blocked", name=fullname)
        return None


sys.meta_path.insert(0, BlockPySide6())

from pdf_to_epub_converter.infrastructure.task_runner import (
    QtUnavailableError,
    TaskRunner,
    qt_available,
)

assert not qt_available()
try:
    TaskRunner()
except QtUnavailableError as error:
    assert "PySide6" in str(error)
else:
    raise AssertionError("TaskRunner did not reject a missing PySide6 import")
"""

    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=project_root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr


def test_qt_task_runner_returns_typed_result_and_succeeds() -> None:
    if not qt_available():
        pytest.skip("PySide6 is not installed")

    def operation(_token: CancellationToken, _progress: ProgressReporter) -> int:
        return 42

    runner = TaskRunner()
    try:
        handle = runner.submit(operation)
        result: int = handle.result(timeout=5)
        assert result == 42
        assert handle.state is TaskState.SUCCEEDED
    finally:
        runner.close(wait=True)


def test_qt_import_guard_is_actionable_when_pyside_is_unavailable() -> None:
    if qt_available():
        pytest.skip("PySide6 is installed; Qt behavior belongs to pytest-qt coverage")

    with pytest.raises(QtUnavailableError, match="PySide6"):
        TaskRunner()


def test_task_error_reports_module_qualified_exception_type() -> None:
    failure = TaskError(ValueError("invalid task input"), "traceback details")

    assert failure.exception_type == "builtins.ValueError"
    assert failure.message == "invalid task input"
    assert failure.traceback == "traceback details"
