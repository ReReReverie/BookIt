"""Focused acceptance tests for local project persistence."""

from __future__ import annotations

import os
import subprocess
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from pdf_to_epub_converter.domain.contracts import (
    AssetIntegrityError,
    AssetNotFoundError,
    CancellationRequested,
    RepositoryError,
    RevisionConflictError,
    SnapshotStateError,
)
from pdf_to_epub_converter.domain.models import (
    ConversionProject,
    ImageBlock,
    PageAnalysis,
    PageBreakBlock,
    PageClassification,
    ParagraphBlock,
    ProjectWarning,
    RelinkOutcome,
    SourceFingerprint,
)
from pdf_to_epub_converter.persistence import (
    DraftAutosave,
    LocalProjectRepository,
    compare_source_path,
    filesystem,
    fingerprint_source,
    relink_project_source,
)


def _source(path: str = "book.pdf", *, digest: str = "a" * 64) -> SourceFingerprint:
    return SourceFingerprint(path, 5, 10, digest)


def _complete_project(
    project_id: str = "project-1",
    *,
    source_path: str = "book.pdf",
    digest: str = "a" * 64,
) -> ConversionProject:
    page = PageAnalysis(
        page_index=0,
        classification=PageClassification.TEXT,
        content_blocks=[ParagraphBlock("Persisted text", reading_order=0)],
    )
    return ConversionProject(
        project_id=project_id,
        source_path=source_path,
        source_fingerprint=_source(source_path, digest=digest),
        page_analyses=[page],
        analysis_complete=True,
    )


def _image_project(
    project_id: str = "project-1",
    *,
    asset_id: str = "page-image",
    mime_type: str = "image/png",
) -> ConversionProject:
    page = PageAnalysis(
        page_index=0,
        classification=PageClassification.IMAGE,
        content_blocks=[
            ImageBlock(asset_id=asset_id, mime_type=mime_type, is_full_page=True),
            PageBreakBlock(reading_order=1),
        ],
        warnings=[ProjectWarning("no_text_layer", "fallback", page_index=0)],
        has_text_layer=False,
    )
    return ConversionProject(
        project_id=project_id,
        source_path="book.pdf",
        source_fingerprint=_source(),
        page_analyses=[page],
        analysis_complete=True,
    )


def _create_directory_redirection(target: Path, link_path: Path) -> None:
    """Create a directory link, preferring a junction on Windows."""

    if os.name == "nt":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target)],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            return
    try:
        link_path.symlink_to(target, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"directory links are unavailable on this test filesystem: {error}")


def _remove_directory_redirection(link_path: Path) -> None:
    if os.name == "nt" and getattr(link_path, "is_junction", lambda: False)():
        os.rmdir(link_path)
    else:
        link_path.unlink()


def _swap_directory_for_redirection(directory: Path, target: Path) -> Path:
    backup = directory.with_name(f"{directory.name}-internal-backup")
    directory.rename(backup)
    _create_directory_redirection(target, directory)
    return backup


def _restore_swapped_directory(directory: Path, backup: Path) -> None:
    _remove_directory_redirection(directory)
    backup.rename(directory)


def _swap_directory_for_ordinary_directory(directory: Path, replacement: Path) -> Path:
    backup = directory.with_name(f"{directory.name}-internal-backup")
    directory.rename(backup)
    replacement.rename(directory)
    return backup


def _restore_ordinary_directory_swap(
    directory: Path,
    backup: Path,
    replacement: Path,
) -> None:
    directory.rename(replacement)
    backup.rename(directory)


def _raw_windows_path(path: Path) -> Path:
    if os.name != "nt":
        return path
    return Path("\\\\?\\" + str(path.absolute()))


def _isolated_repository(tmp_path: Path) -> LocalProjectRepository:
    root = tmp_path / "projects"
    root.mkdir()
    return LocalProjectRepository(root)


def test_default_root_uses_local_app_data_and_injected_root_isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local_app_data = tmp_path / "local-app-data"
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    default_root = local_app_data / "PDFToEPUBConverter" / "projects"
    default_root.mkdir(parents=True)
    injected_root = tmp_path / "projects"
    injected_root.mkdir()

    default_repository = LocalProjectRepository()
    injected_repository = LocalProjectRepository(injected_root)

    assert default_repository.root == local_app_data / "PDFToEPUBConverter" / "projects"
    assert injected_repository.list_project_ids() == ()


def test_staged_assets_commit_with_metadata_and_cleanup(tmp_path: Path) -> None:
    repository = LocalProjectRepository(tmp_path)
    project = _image_project()
    transaction = repository.begin_snapshot(project.project_id)

    metadata = transaction.stage_asset("page-image", b"image-bytes", "image/png")

    assert metadata.sha256 == sha256(b"image-bytes").hexdigest()
    assert metadata.size_bytes == len(b"image-bytes")
    assert transaction.metadata("page-image") == metadata
    assert transaction.read("page-image") == b"image-bytes"
    assert transaction.exists("page-image")

    snapshot = transaction.commit(project)

    assert snapshot.revision == 0
    assert snapshot.assets.metadata("page-image") == metadata
    assert snapshot.assets.read("page-image") == b"image-bytes"
    assert not repository.staging_path(project.project_id).exists()
    assert list(repository.assets_path(project.project_id).rglob("*.bin"))


def test_cleanup_project_is_idempotent_and_never_touches_source_or_output(
    tmp_path: Path,
) -> None:
    source = tmp_path / "book.pdf"
    output = tmp_path / "book.epub"
    source.write_bytes(b"source must survive")
    output.write_bytes(b"completed output must survive")

    repository = LocalProjectRepository(tmp_path)
    project = _image_project("transient-project")
    transaction = repository.begin_snapshot(project.project_id)
    transaction.stage_asset("page-image", b"temporary asset", "image/png")
    transaction.commit(project)
    assert repository.project_directory(project.project_id).is_dir()

    repository.cleanup_project(project.project_id)
    repository.cleanup_project(project.project_id)

    assert not repository.project_directory(project.project_id).exists()
    assert source.read_bytes() == b"source must survive"
    assert output.read_bytes() == b"completed output must survive"


def test_commit_requires_closure_and_abort_removes_staging(tmp_path: Path) -> None:
    repository = LocalProjectRepository(tmp_path)
    project = _image_project()
    transaction = repository.begin_snapshot(project.project_id)

    with pytest.raises(AssetNotFoundError):
        transaction.commit(project)

    assert not repository.staging_path(project.project_id).exists()
    with pytest.raises(SnapshotStateError):
        transaction.stage_asset("page-image", b"late", "image/png")


def test_revision_tokens_are_compare_and_swap_guards(tmp_path: Path) -> None:
    repository = LocalProjectRepository(tmp_path)
    original = _complete_project()
    first = repository.save(original)
    replacement = replace(
        original, source_path="moved.pdf", source_fingerprint=_source("moved.pdf")
    )

    with pytest.raises(RevisionConflictError):
        repository.begin_snapshot(original.project_id)

    transaction_one = repository.begin_snapshot(
        original.project_id, expected_revision=first.revision
    )
    transaction_two = repository.begin_snapshot(
        original.project_id, expected_revision=first.revision
    )
    committed = transaction_one.commit(replacement)

    with pytest.raises(RevisionConflictError):
        transaction_two.commit(original)

    loaded = repository.load_snapshot(original.project_id)
    assert loaded.revision == committed.revision == 1
    assert loaded.project.source_path == "moved.pdf"


class _Cancellation:
    def __init__(self) -> None:
        self.cancelled = False

    @property
    def is_cancelled(self) -> bool:
        return self.cancelled

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise CancellationRequested()


def test_cancelled_commit_preserves_last_good_snapshot_and_staging_cleanup(
    tmp_path: Path,
) -> None:
    repository = LocalProjectRepository(tmp_path)
    original = _image_project()
    first_transaction = repository.begin_snapshot(original.project_id)
    first_transaction.stage_asset("page-image", b"old", "image/png")
    first_transaction.commit(original)

    replacement = replace(
        original, source_path="new-book.pdf", source_fingerprint=_source("new-book.pdf")
    )
    transaction = repository.begin_snapshot(original.project_id, expected_revision=0)
    transaction.stage_asset("page-image", b"new", "image/png")
    cancellation = _Cancellation()
    cancellation.cancelled = True

    with pytest.raises(CancellationRequested):
        transaction.commit(replacement, cancellation=cancellation)

    loaded = repository.load_snapshot(original.project_id)
    assert loaded.revision == 0
    assert loaded.project == original
    assert loaded.assets.read("page-image") == b"old"
    assert not repository.staging_path(original.project_id).exists()


def test_corrupt_json_is_reported_as_serialization_error(tmp_path: Path) -> None:
    repository = LocalProjectRepository(tmp_path)
    project = _complete_project()
    repository.save(project)
    repository.project_path(project.project_id).write_text("{not-json", encoding="utf-8")

    with pytest.raises(RepositoryError) as error:
        repository.load_snapshot(project.project_id)

    assert error.value.error_code.name == "SERIALIZATION_ERROR"


def test_missing_and_corrupt_assets_are_typed_failures(tmp_path: Path) -> None:
    repository = LocalProjectRepository(tmp_path)
    project = _image_project()
    transaction = repository.begin_snapshot(project.project_id)
    transaction.stage_asset("page-image", b"asset", "image/png")
    transaction.commit(project)
    asset_path = next(repository.assets_path(project.project_id).rglob("*.bin"))

    asset_path.unlink()
    with pytest.raises(AssetNotFoundError):
        repository.load_snapshot(project.project_id)

    corrupt_root = tmp_path / "corrupt"
    corrupt_root.mkdir()
    corrupt_repository = LocalProjectRepository(corrupt_root)
    transaction = corrupt_repository.begin_snapshot(project.project_id)
    transaction.stage_asset("page-image", b"asset", "image/png")
    transaction.commit(project)
    asset_path = next(corrupt_repository.assets_path(project.project_id).rglob("*.bin"))
    asset_path.write_bytes(b"tampered")
    with pytest.raises(AssetIntegrityError):
        corrupt_repository.load_snapshot(project.project_id)


def test_draft_recovery_never_replaces_committed_snapshot_and_is_debounce_friendly(
    tmp_path: Path,
) -> None:
    repository = LocalProjectRepository(tmp_path)
    committed = _complete_project()
    snapshot = repository.save(committed)
    draft_one = ConversionProject(project_id=committed.project_id, analysis_complete=False)
    draft_two = draft_one.replace(metadata=replace(draft_one.metadata, title="latest draft"))

    repository.save_draft(draft_one, expected_revision=snapshot.revision)
    autosave = DraftAutosave(repository, committed.project_id, expected_revision=snapshot.revision)
    autosave.schedule(draft_one)
    autosave.schedule(draft_two)
    assert autosave.flush()
    assert repository.load_draft(project_id=committed.project_id) == draft_two
    assert repository.load_draft_record(committed.project_id).draft_revision == 1
    assert repository.load_snapshot(committed.project_id).project == committed

    autosave.cleanup()
    assert repository.try_load_draft(committed.project_id) is None


def test_draft_only_project_is_listed_and_delete_removes_owned_state(tmp_path: Path) -> None:
    repository = LocalProjectRepository(tmp_path)
    draft = ConversionProject(project_id="draft-only", analysis_complete=False)
    repository.save_draft(draft)
    other = _image_project("other-project")
    transaction = repository.begin_snapshot(other.project_id)
    transaction.stage_asset("page-image", b"other", "image/png")
    transaction.commit(other)

    assert repository.list_project_ids() == ("draft-only", "other-project")
    repository.delete("draft-only")
    assert repository.try_load_draft("draft-only") is None
    repository.delete(other.project_id)
    assert not repository.project_directory(other.project_id).exists()
    assert repository.list_project_ids() == ()


def test_source_fingerprint_and_relink_outcomes(tmp_path: Path) -> None:
    original_path = tmp_path / "book.pdf"
    original_path.write_bytes(b"same content")
    analyzed = fingerprint_source(original_path)

    matched = compare_source_path(analyzed, original_path)
    assert matched.outcome is RelinkOutcome.MATCHED

    moved_path = tmp_path / "moved.pdf"
    moved_path.write_bytes(original_path.read_bytes())
    moved = compare_source_path(analyzed, moved_path)
    assert moved.outcome is RelinkOutcome.MOVED_SAME_CONTENT

    changed_path = tmp_path / "changed.pdf"
    changed_path.write_bytes(b"changed content")
    changed = compare_source_path(analyzed, changed_path)
    assert changed.outcome is RelinkOutcome.CHANGED_REQUIRES_REANALYSIS

    missing = compare_source_path(analyzed, tmp_path / "missing.pdf")
    assert missing.outcome is RelinkOutcome.MISSING

    project = replace(
        _complete_project(source_path=str(original_path), digest=analyzed.sha256),
        source_fingerprint=analyzed,
    )
    project_result = relink_project_source(project, moved_path)
    assert project_result.outcome is RelinkOutcome.MOVED_SAME_CONTENT
    assert project.source_link_status is RelinkOutcome.MOVED_SAME_CONTENT
    assert project.source_path == str(moved_path)


def test_failed_manifest_replace_preserves_previous_snapshot_and_cleans_assets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = LocalProjectRepository(tmp_path)
    original = _image_project()
    transaction = repository.begin_snapshot(original.project_id)
    transaction.stage_asset("page-image", b"old", "image/png")
    transaction.commit(original)

    replacement = replace(
        original, source_path="replacement.pdf", source_fingerprint=_source("replacement.pdf")
    )
    transaction = repository.begin_snapshot(original.project_id, expected_revision=0)
    transaction.stage_asset("page-image", b"new", "image/png")

    def fail_manifest(*args: object, **kwargs: object) -> None:
        raise OSError("simulated manifest failure")

    monkeypatch.setattr(filesystem, "_publish_project_manifest", fail_manifest)
    with pytest.raises(OSError):
        transaction.commit(replacement)

    loaded = repository.load_snapshot(original.project_id)
    assert loaded.revision == 0
    assert loaded.project == original
    assert loaded.assets.read("page-image") == b"old"
    assert not repository.staging_path(original.project_id).exists()


def test_post_commit_cleanup_failure_is_reported_without_failing_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = LocalProjectRepository(tmp_path)
    project = _complete_project()
    transaction = repository.begin_snapshot(project.project_id)

    original_cleanup = transaction._cleanup_staging

    class CleanupInterruption(BaseException):
        pass

    def fail_cleanup() -> None:
        raise CleanupInterruption("simulated post-commit cleanup failure")

    monkeypatch.setattr(transaction, "_cleanup_staging", fail_cleanup)
    snapshot = transaction.commit(project)

    assert snapshot.revision == 0
    assert repository.load_snapshot(project.project_id).revision == 0
    assert isinstance(transaction.post_commit_cleanup_error, CleanupInterruption)
    assert repository.cleanup_diagnostics[-1].operation == "post-commit staging cleanup"
    drained_diagnostics = repository.drain_cleanup_diagnostics()
    assert drained_diagnostics[-1].error_type == "CleanupInterruption"
    assert repository.cleanup_diagnostics == ()
    assert repository.staging_path(project.project_id).exists()

    monkeypatch.setattr(transaction, "_cleanup_staging", original_cleanup)
    repository.cleanup_staging(project.project_id)


def test_clear_draft_rejects_link_or_reparse_traversal(tmp_path: Path) -> None:
    repository = _isolated_repository(tmp_path)
    repository.list_project_ids()
    project_directory = repository.project_directory("project-1")
    project_directory.mkdir()
    external_directory = tmp_path / "outside-draft"
    external_directory.mkdir()
    sentinel = external_directory / "sentinel.txt"
    sentinel.write_text("do not delete", encoding="utf-8")
    redirected_draft = project_directory / filesystem.DRAFT_FILE_NAME
    _create_directory_redirection(external_directory, redirected_draft)

    try:
        with pytest.raises(RepositoryError, match="link or reparse point"):
            repository.clear_draft("project-1")
        assert sentinel.read_text(encoding="utf-8") == "do not delete"
    finally:
        _remove_directory_redirection(redirected_draft)


def test_cleanup_staging_rejects_link_or_reparse_traversal(tmp_path: Path) -> None:
    repository = _isolated_repository(tmp_path)
    repository.list_project_ids()
    project_directory = repository.project_directory("project-1")
    project_directory.mkdir()
    external_directory = tmp_path / "outside-staging"
    external_directory.mkdir()
    sentinel = external_directory / "sentinel.txt"
    sentinel.write_text("do not delete", encoding="utf-8")
    redirected_staging = project_directory / filesystem.STAGING_DIRECTORY_NAME
    _create_directory_redirection(external_directory, redirected_staging)

    try:
        with pytest.raises(RepositoryError, match="link or reparse point"):
            repository.cleanup_staging("project-1")
        assert sentinel.read_text(encoding="utf-8") == "do not delete"
    finally:
        _remove_directory_redirection(redirected_staging)


def test_repository_lock_rejects_external_hardlink_without_writing_victim(
    tmp_path: Path,
) -> None:
    repository_root = tmp_path / "projects"
    repository_root.mkdir()
    victim = tmp_path / "outside-lock.bin"
    original_bytes = b"external file must remain unchanged"
    victim.write_bytes(original_bytes)
    try:
        os.link(victim, repository_root / ".repository.lock")
    except OSError as error:
        pytest.skip(f"hard links are unavailable on this test filesystem: {error}")

    repository = LocalProjectRepository(repository_root)
    with pytest.raises(RepositoryError, match="hard-linked"):
        repository.list_project_ids()

    assert victim.read_bytes() == original_bytes


def test_repository_lock_rejects_reparse_point(tmp_path: Path) -> None:
    repository_root = tmp_path / "projects"
    repository_root.mkdir()
    external_directory = tmp_path / "outside-lock"
    external_directory.mkdir()
    sentinel = external_directory / "sentinel.txt"
    sentinel.write_text("do not touch", encoding="utf-8")
    redirected_lock = repository_root / ".repository.lock"
    _create_directory_redirection(external_directory, redirected_lock)

    try:
        repository = LocalProjectRepository(repository_root)
        with pytest.raises(RepositoryError, match="link or reparse point"):
            repository.list_project_ids()
        assert sentinel.read_text(encoding="utf-8") == "do not touch"
    finally:
        _remove_directory_redirection(redirected_lock)


def test_project_ids_are_case_insensitive_for_collision_detection(tmp_path: Path) -> None:
    repository = LocalProjectRepository(tmp_path)
    repository.save(_complete_project("Foo"))

    with pytest.raises(RepositoryError, match="Windows path namespace"):
        repository.begin_snapshot("foo")

    assert repository.list_project_ids() == ("Foo",)
    assert repository.load_snapshot("Foo").project.project_id == "Foo"


def test_staged_metadata_verifies_current_bytes_before_closure(tmp_path: Path) -> None:
    repository = LocalProjectRepository(tmp_path)
    project = _image_project()
    transaction = repository.begin_snapshot(project.project_id)
    transaction.stage_asset("page-image", b"original", "image/png")
    staged_path = next(repository.staging_path(project.project_id).rglob("page-image.bin"))
    staged_path.write_bytes(b"tampered")

    with pytest.raises(AssetIntegrityError):
        transaction.metadata("page-image")
    with pytest.raises(AssetIntegrityError):
        transaction.commit(project)

    assert not repository.project_path(project.project_id).exists()
    assert not repository.staging_path(project.project_id).exists()


@pytest.mark.skipif(os.name != "nt", reason="junction replacement race is Windows-specific")
def test_clear_draft_resists_project_directory_junction_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = _isolated_repository(tmp_path)
    draft = ConversionProject(project_id="project-1", analysis_complete=False)
    repository.save_draft(draft)
    project_directory = repository.project_directory(draft.project_id)
    external_directory = tmp_path / "external-draft"
    external_directory.mkdir()
    external_draft = external_directory / filesystem.DRAFT_FILE_NAME
    external_bytes = b"external draft must survive"
    external_draft.write_bytes(external_bytes)
    original_validation = filesystem._reject_link_or_reparse_components
    backup: Path | None = None

    def validate_then_swap(root: Path, candidate: Path, description: str) -> None:
        nonlocal backup
        original_validation(root, candidate, description)
        if description == "draft manifest cleanup" and backup is None:
            backup = _swap_directory_for_redirection(project_directory, external_directory)

    monkeypatch.setattr(filesystem, "_reject_link_or_reparse_components", validate_then_swap)
    try:
        with pytest.raises(RepositoryError, match="outside its expected location"):
            repository.clear_draft(draft.project_id)
        assert external_draft.read_bytes() == external_bytes
    finally:
        if backup is not None:
            _restore_swapped_directory(project_directory, backup)


@pytest.mark.skipif(os.name != "nt", reason="junction replacement race is Windows-specific")
def test_cleanup_staging_resists_project_directory_junction_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = _isolated_repository(tmp_path)
    repository.list_project_ids()
    project_directory = repository.project_directory("project-1")
    staging_directory = project_directory / filesystem.STAGING_DIRECTORY_NAME
    staging_directory.mkdir(parents=True)
    (staging_directory / "internal.txt").write_text("internal", encoding="utf-8")
    external_directory = tmp_path / "external-project"
    external_staging = external_directory / filesystem.STAGING_DIRECTORY_NAME
    external_staging.mkdir(parents=True)
    sentinel = external_staging / "sentinel.txt"
    sentinel.write_text("external staging must survive", encoding="utf-8")
    original_validation = filesystem._reject_link_or_reparse_components
    backup: Path | None = None

    def validate_then_swap(root: Path, candidate: Path, description: str) -> None:
        nonlocal backup
        original_validation(root, candidate, description)
        if description == "staging cleanup" and backup is None:
            backup = _swap_directory_for_redirection(project_directory, external_directory)

    monkeypatch.setattr(filesystem, "_reject_link_or_reparse_components", validate_then_swap)
    try:
        with pytest.raises(RepositoryError, match="outside its expected location"):
            repository.cleanup_staging("project-1")
        assert sentinel.read_text(encoding="utf-8") == "external staging must survive"
    finally:
        if backup is not None:
            _restore_swapped_directory(project_directory, backup)


@pytest.mark.skipif(os.name != "nt", reason="junction replacement race is Windows-specific")
def test_repository_save_reports_post_commit_junction_swap_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = _isolated_repository(tmp_path)
    project = _complete_project()
    project_directory = repository.project_directory(project.project_id)
    external_directory = tmp_path / "external-project"
    external_directory.mkdir()
    original_validation = filesystem._reject_link_or_reparse_components
    backup: Path | None = None
    sentinel: Path | None = None

    def validate_then_swap(root: Path, candidate: Path, description: str) -> None:
        nonlocal backup, sentinel
        original_validation(root, candidate, description)
        if description != "transaction staging directory" or backup is not None:
            return
        external_transaction = external_directory / candidate.relative_to(project_directory)
        (external_transaction / "assets").mkdir(parents=True)
        sentinel = external_transaction / "sentinel.txt"
        sentinel.write_text("external transaction must survive", encoding="utf-8")
        backup = _swap_directory_for_redirection(project_directory, external_directory)

    monkeypatch.setattr(filesystem, "_reject_link_or_reparse_components", validate_then_swap)
    try:
        snapshot = repository.save(project)
        assert snapshot.revision == 0
        assert backup is not None
        assert sentinel is not None
        assert sentinel.read_text(encoding="utf-8") == "external transaction must survive"
        diagnostic = repository.cleanup_diagnostics[-1]
        assert diagnostic.project_id == project.project_id
        assert diagnostic.operation == "post-commit staging cleanup"
        assert diagnostic.error_type == "RepositoryError"
    finally:
        if backup is not None:
            _restore_swapped_directory(project_directory, backup)

    assert repository.load_snapshot(project.project_id).revision == 0
    repository.cleanup_staging(project.project_id)


def test_repository_lock_hardlink_race_never_initializes_shared_inode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository_root = tmp_path / "projects"
    repository_root.mkdir()
    external_alias = tmp_path / "external-lock-alias"
    repository = LocalProjectRepository(repository_root)
    original_validation = filesystem._validate_open_repository_lock
    validation_count = 0

    def validate_then_link(path: Path, descriptor: int) -> None:
        nonlocal validation_count
        original_validation(path, descriptor)
        validation_count += 1
        if validation_count == 1:
            try:
                os.link(path, external_alias)
            except OSError as error:
                pytest.skip(f"hard links are unavailable on this test filesystem: {error}")

    monkeypatch.setattr(filesystem, "_validate_open_repository_lock", validate_then_link)
    with pytest.raises(RepositoryError, match="hard-linked"):
        repository.list_project_ids()

    assert external_alias.read_bytes() == b""
    assert (repository_root / ".repository.lock").read_bytes() == b""


@pytest.mark.parametrize(
    "project_id",
    ["Foo.", "Foo ", "CON.txt", "nul.backup", "LPT1.json"],
)
def test_project_ids_reject_windows_namespace_aliases(tmp_path: Path, project_id: str) -> None:
    repository = LocalProjectRepository(tmp_path)

    with pytest.raises(ValueError):
        repository.save(_complete_project(project_id))
    with pytest.raises(ValueError):
        repository.load_snapshot(project_id)

    assert repository.list_project_ids() == ()


def test_stored_trailing_dot_alias_is_rejected_consistently(tmp_path: Path) -> None:
    repository_root = tmp_path / "projects"
    repository_root.mkdir()
    raw_alias = _raw_windows_path(repository_root / "Foo.")
    try:
        raw_alias.mkdir()
    except OSError as error:
        pytest.skip(f"raw trailing-dot names are unavailable: {error}")

    repository = LocalProjectRepository(repository_root)
    try:
        with pytest.raises(RepositoryError, match="stored project identifier"):
            repository.list_project_ids()
        with pytest.raises(RepositoryError, match="Windows path namespace"):
            repository.save(_complete_project("Foo"))
        with pytest.raises(RepositoryError, match="Windows path namespace"):
            repository.load_snapshot("Foo")
    finally:
        os.rmdir(raw_alias)


def test_rollback_cleanup_failure_is_attached_and_observable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = LocalProjectRepository(tmp_path)
    project = _complete_project()
    transaction = repository.begin_snapshot(project.project_id)

    def fail_commit(*args: object, **kwargs: object) -> object:
        raise OSError("primary commit failure")

    def fail_cleanup() -> None:
        raise RuntimeError("rollback cleanup failure")

    monkeypatch.setattr(repository, "_commit_transaction", fail_commit)
    monkeypatch.setattr(transaction, "_cleanup_staging", fail_cleanup)
    with pytest.raises(OSError, match="primary commit failure") as captured:
        transaction.commit(project)

    assert any("rollback cleanup failure" in note for note in captured.value.__notes__)
    diagnostic = repository.cleanup_diagnostics[-1]
    assert diagnostic.operation == "commit rollback"
    assert diagnostic.error_type == "RuntimeError"


@pytest.mark.skipif(os.name != "nt", reason="directory replacement race is Windows-specific")
def test_cleanup_staging_resists_ordinary_directory_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = _isolated_repository(tmp_path)
    repository.list_project_ids()
    project_directory = repository.project_directory("project-1")
    staging_directory = project_directory / filesystem.STAGING_DIRECTORY_NAME
    staging_directory.mkdir(parents=True)
    (staging_directory / "internal.txt").write_text("internal", encoding="utf-8")
    external_directory = tmp_path / "ordinary-external-project"
    external_staging = external_directory / filesystem.STAGING_DIRECTORY_NAME
    external_staging.mkdir(parents=True)
    sentinel = external_staging / "sentinel.txt"
    sentinel.write_text("ordinary external directory must survive", encoding="utf-8")
    original_validation = filesystem._reject_link_or_reparse_components
    backup: Path | None = None

    def validate_then_swap(root: Path, candidate: Path, description: str) -> None:
        nonlocal backup
        original_validation(root, candidate, description)
        if description == "staging cleanup" and backup is None:
            backup = _swap_directory_for_ordinary_directory(
                project_directory,
                external_directory,
            )

    monkeypatch.setattr(filesystem, "_reject_link_or_reparse_components", validate_then_swap)
    try:
        with pytest.raises(RepositoryError, match="filesystem identity changed"):
            repository.cleanup_staging("project-1")
        moved_sentinel = project_directory / filesystem.STAGING_DIRECTORY_NAME / sentinel.name
        assert moved_sentinel.read_text(encoding="utf-8") == (
            "ordinary external directory must survive"
        )
    finally:
        if backup is not None:
            _restore_ordinary_directory_swap(
                project_directory,
                backup,
                external_directory,
            )


@pytest.mark.skipif(os.name != "nt", reason="directory replacement race is Windows-specific")
def test_post_commit_cleanup_resists_ordinary_directory_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = _isolated_repository(tmp_path)
    project = _complete_project()
    project_directory = repository.project_directory(project.project_id)
    external_directory = tmp_path / "ordinary-external-project"
    external_directory.mkdir()
    original_validation = filesystem._reject_link_or_reparse_components
    backup: Path | None = None
    sentinel_name = "ordinary-sentinel.txt"

    def validate_then_swap(root: Path, candidate: Path, description: str) -> None:
        nonlocal backup
        original_validation(root, candidate, description)
        if description != "transaction staging directory" or backup is not None:
            return
        external_transaction = external_directory / candidate.relative_to(project_directory)
        (external_transaction / "assets").mkdir(parents=True)
        (external_transaction / sentinel_name).write_text("survive", encoding="utf-8")
        backup = _swap_directory_for_ordinary_directory(
            project_directory,
            external_directory,
        )

    monkeypatch.setattr(filesystem, "_reject_link_or_reparse_components", validate_then_swap)
    try:
        snapshot = repository.save(project)
        assert snapshot.revision == 0
        assert backup is not None
        moved_sentinels = list(project_directory.rglob(sentinel_name))
        assert len(moved_sentinels) == 1
        assert moved_sentinels[0].read_text(encoding="utf-8") == "survive"
        assert repository.cleanup_diagnostics[-1].operation == ("post-commit staging cleanup")
    finally:
        if backup is not None:
            _restore_ordinary_directory_swap(
                project_directory,
                backup,
                external_directory,
            )

    assert repository.load_snapshot(project.project_id).revision == 0


def test_replace_then_raise_after_manifest_publication_returns_loadable_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = LocalProjectRepository(tmp_path)
    project = _image_project()
    transaction = repository.begin_snapshot(project.project_id)
    transaction.stage_asset("page-image", b"published asset", "image/png")
    original_replace = filesystem.os.replace

    class PublicationInterruption(BaseException):
        pass

    if os.name == "nt":
        windows_api = filesystem._windows_file_system_api()
        original_native_replace = windows_api.replace_open_file

        def native_replace_then_raise(
            opened_file: object,
            destination_parent: object,
            filename: str,
        ) -> None:
            original_native_replace(opened_file, destination_parent, filename)
            raise PublicationInterruption("raised after manifest replacement")

        monkeypatch.setattr(windows_api, "replace_open_file", native_replace_then_raise)
    else:

        def replace_then_raise(source: Path, destination: Path) -> None:
            original_replace(source, destination)
            if Path(destination).name == filesystem.PROJECT_FILE_NAME:
                raise PublicationInterruption("raised after manifest replacement")

        monkeypatch.setattr(filesystem.os, "replace", replace_then_raise)
    snapshot = transaction.commit(project)

    assert snapshot.revision == 0
    loaded = repository.load_snapshot(project.project_id)
    assert loaded.revision == 0
    assert loaded.assets.read("page-image") == b"published asset"
    diagnostic = repository.cleanup_diagnostics[0]
    assert diagnostic.operation == "post-publication commit finalization"
    assert diagnostic.error_type == "PublicationInterruption"


def test_promoted_asset_tampering_fails_before_manifest_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = LocalProjectRepository(tmp_path)
    project = _image_project()
    transaction = repository.begin_snapshot(project.project_id)
    transaction.stage_asset("page-image", b"verified bytes", "image/png")
    if os.name == "nt":
        tamper_errors: list[OSError] = []

        def attempt_tamper(point: str, _path: Path) -> None:
            if point != "commit_candidates_pinned":
                return
            destination = next(repository.assets_path(project.project_id).rglob("*.bin"))
            try:
                destination.write_bytes(b"tampered bytes")
            except OSError as error:
                tamper_errors.append(error)

        monkeypatch.setattr(filesystem, "_SECURITY_RACE_HOOK", attempt_tamper)
        snapshot = transaction.commit(project)

        assert snapshot.revision == 0
        assert tamper_errors
        assert repository.load_snapshot(project.project_id).assets.read("page-image") == (
            b"verified bytes"
        )
        return

    original_promote = repository._promote_staged_asset

    def promote_then_tamper(
        current_transaction: object,
        staged: object,
    ) -> tuple[Path, bool]:
        destination, is_new = original_promote(current_transaction, staged)
        destination.write_bytes(b"tampered bytes")
        return destination, is_new

    monkeypatch.setattr(repository, "_promote_staged_asset", promote_then_tamper)
    with pytest.raises(AssetIntegrityError):
        transaction.commit(project)

    assert not repository.project_path(project.project_id).exists()


@pytest.mark.skipif(os.name != "nt", reason="pinned asset sharing is Windows-specific")
def test_pinned_asset_blocks_tampering_until_manifest_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = LocalProjectRepository(tmp_path)
    project = _image_project()
    transaction = repository.begin_snapshot(project.project_id)
    transaction.stage_asset("page-image", b"immutable window", "image/png")
    original_publish = filesystem._publish_project_manifest
    tamper_errors: list[OSError] = []

    def attempt_tamper_then_publish(
        path: Path,
        payload: object,
        mark_published: object,
        **kwargs: object,
    ) -> None:
        asset_path = next(repository.assets_path(project.project_id).rglob("*.bin"))
        try:
            asset_path.write_bytes(b"tampered during publication")
        except OSError as error:
            tamper_errors.append(error)
        original_publish(path, payload, mark_published, **kwargs)

    monkeypatch.setattr(filesystem, "_publish_project_manifest", attempt_tamper_then_publish)
    snapshot = transaction.commit(project)

    assert snapshot.revision == 0
    assert tamper_errors
    assert repository.load_snapshot(project.project_id).assets.read("page-image") == (
        b"immutable window"
    )


def test_repository_rejects_junction_root(tmp_path: Path) -> None:
    external_root = tmp_path / "external-root"
    external_root.mkdir()
    sentinel = external_root / "sentinel.txt"
    sentinel.write_text("root target must remain untouched", encoding="utf-8")
    redirected_root = tmp_path / "redirected-projects"
    _create_directory_redirection(external_root, redirected_root)

    try:
        with pytest.raises(RepositoryError, match="configured projects root"):
            LocalProjectRepository(redirected_root)
        assert sentinel.read_text(encoding="utf-8") == "root target must remain untouched"
    finally:
        _remove_directory_redirection(redirected_root)


@pytest.mark.skipif(os.name != "nt", reason="junction ancestors are Windows-specific")
def test_repository_rejects_nonexistent_root_below_junction(tmp_path: Path) -> None:
    external_parent = tmp_path / "external-parent"
    external_parent.mkdir()
    redirected_parent = tmp_path / "redirected-parent"
    _create_directory_redirection(external_parent, redirected_parent)
    configured_root = redirected_parent / "new-projects"

    try:
        with pytest.raises(RepositoryError, match="configured projects root"):
            LocalProjectRepository(configured_root)
        assert not (external_parent / "new-projects").exists()
    finally:
        _remove_directory_redirection(redirected_parent)


@pytest.mark.skipif(os.name != "nt", reason="junction replacement race is Windows-specific")
def test_stage_asset_pins_project_against_junction_replacement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = _isolated_repository(tmp_path)
    project = _image_project()
    transaction = repository.begin_snapshot(project.project_id)
    project_directory = repository.project_directory(project.project_id)
    external_directory = tmp_path / "external-stage-target"
    external_directory.mkdir()
    sentinel = external_directory / "sentinel.txt"
    sentinel.write_text("stage target must remain untouched", encoding="utf-8")
    replacement_errors: list[OSError] = []

    def attempt_project_replacement(point: str, _path: Path) -> None:
        if point != "stage_asset_before_write":
            return
        try:
            _swap_directory_for_redirection(project_directory, external_directory)
        except OSError as error:
            replacement_errors.append(error)

    monkeypatch.setattr(filesystem, "_SECURITY_RACE_HOOK", attempt_project_replacement)
    transaction.stage_asset("page-image", b"internal bytes", "image/png")

    assert replacement_errors
    assert sentinel.read_text(encoding="utf-8") == "stage target must remain untouched"
    assert not (external_directory / filesystem.STAGING_DIRECTORY_NAME).exists()
    assert transaction.read("page-image") == b"internal bytes"
    transaction.abort()


@pytest.mark.skipif(os.name != "nt", reason="directory replacement race is Windows-specific")
@pytest.mark.parametrize("replacement_kind", ["ordinary", "junction"])
def test_precommit_pins_project_against_directory_replacement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replacement_kind: str,
) -> None:
    repository = _isolated_repository(tmp_path)
    project = _complete_project()
    transaction = repository.begin_snapshot(project.project_id)
    project_directory = repository.project_directory(project.project_id)
    external_directory = tmp_path / f"external-commit-{replacement_kind}"
    external_directory.mkdir()
    sentinel = external_directory / "sentinel.txt"
    sentinel.write_text("commit target must remain untouched", encoding="utf-8")
    replacement_errors: list[OSError] = []

    def attempt_project_replacement(point: str, _path: Path) -> None:
        if point != "commit_before_writes":
            return
        try:
            if replacement_kind == "junction":
                _swap_directory_for_redirection(project_directory, external_directory)
            else:
                _swap_directory_for_ordinary_directory(
                    project_directory,
                    external_directory,
                )
        except OSError as error:
            replacement_errors.append(error)

    monkeypatch.setattr(filesystem, "_SECURITY_RACE_HOOK", attempt_project_replacement)
    snapshot = transaction.commit(project)

    assert snapshot.revision == 0
    assert replacement_errors
    assert sentinel.read_text(encoding="utf-8") == "commit target must remain untouched"
    assert not (external_directory / filesystem.PROJECT_FILE_NAME).exists()
    assert repository.load_snapshot(project.project_id).revision == 0


@pytest.mark.skipif(os.name != "nt", reason="staged write race is Windows-specific")
def test_commit_rehashes_staged_bytes_changed_at_precommit_hook(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = LocalProjectRepository(tmp_path)
    project = _image_project()
    transaction = repository.begin_snapshot(project.project_id)
    transaction.stage_asset("page-image", b"verified first", "image/png")
    staged_path = next(repository.staging_path(project.project_id).rglob("page-image.bin"))

    def alter_after_initial_validation(point: str, _path: Path) -> None:
        if point == "commit_before_writes":
            staged_path.write_bytes(b"changed after initial validation")

    monkeypatch.setattr(filesystem, "_SECURITY_RACE_HOOK", alter_after_initial_validation)
    with pytest.raises(AssetIntegrityError):
        transaction.commit(project)

    assert not repository.project_path(project.project_id).exists()
    assert not repository.staging_path(project.project_id).exists()


@pytest.mark.skipif(os.name != "nt", reason="root replacement race is Windows-specific")
def test_repository_root_handle_blocks_replacement_before_lock_creation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = _isolated_repository(tmp_path)
    external_directory = tmp_path / "external-root-target"
    external_directory.mkdir()
    sentinel = external_directory / "sentinel.txt"
    sentinel.write_text("root target must remain untouched", encoding="utf-8")
    replacement_errors: list[OSError] = []

    def attempt_root_replacement(point: str, path: Path) -> None:
        if point != "repository_root_pinned":
            return
        try:
            _swap_directory_for_redirection(path, external_directory)
        except OSError as error:
            replacement_errors.append(error)

    monkeypatch.setattr(filesystem, "_SECURITY_RACE_HOOK", attempt_root_replacement)
    assert repository.list_project_ids() == ()

    assert replacement_errors
    assert sentinel.read_text(encoding="utf-8") == "root target must remain untouched"
    assert not (external_directory / ".repository.lock").exists()


@pytest.mark.skipif(os.name != "nt", reason="parent junction race is Windows-specific")
def test_nonexistent_root_parent_swap_never_creates_external_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configured_parent = tmp_path / "configured-parent"
    configured_parent.mkdir()
    configured_root = configured_parent / "projects"
    external_parent = tmp_path / "external-parent-race"
    external_parent.mkdir()
    sentinel = external_parent / "sentinel.txt"
    sentinel.write_text("external parent must remain untouched", encoding="utf-8")
    parent_backup = tmp_path / "configured-parent-backup"
    swapped = False

    def redirect_parent_before_validation(point: str, path: Path) -> None:
        nonlocal swapped
        if point != "repository_root_before_validation" or path != configured_root:
            return
        configured_parent.rename(parent_backup)
        _create_directory_redirection(external_parent, configured_parent)
        swapped = True

    monkeypatch.setattr(filesystem, "_SECURITY_RACE_HOOK", redirect_parent_before_validation)
    try:
        with pytest.raises(RepositoryError, match="configured projects root"):
            LocalProjectRepository(configured_root)
        assert swapped
        assert sentinel.read_text(encoding="utf-8") == "external parent must remain untouched"
        assert not (external_parent / "projects").exists()
    finally:
        if swapped:
            _remove_directory_redirection(configured_parent)
            parent_backup.rename(configured_parent)
