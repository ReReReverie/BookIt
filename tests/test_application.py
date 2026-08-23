"""Application-facade composition tests using local fakes and temp storage."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from pdf_to_epub_converter.analysis.artifact import (
    AnalysisAsset,
    PdfAnalysisArtifact,
    PdfPageArtifact,
)
from pdf_to_epub_converter.application.facade import ApplicationFacade
from pdf_to_epub_converter.domain.contracts import (
    CancellationRequested,
    DomainOperationError,
    RevisionConflictError,
)
from pdf_to_epub_converter.domain.models import (
    AnalysisOptions,
    AnalysisResult,
    BookMetadata,
    ChapterDefinition,
    ConversionProject,
    ImageBlock,
    OperationErrorCode,
    PageAnalysis,
    PageBreakBlock,
    PageClassification,
    ParagraphBlock,
    ProjectWarning,
)
from pdf_to_epub_converter.epub.exporter import EpubExporter
from pdf_to_epub_converter.epub.validator import EpubStructuralValidator
from pdf_to_epub_converter.infrastructure.cancellation import CancellationTokenSource
from pdf_to_epub_converter.infrastructure.paths import ApplicationPaths
from pdf_to_epub_converter.persistence import LocalProjectRepository, fingerprint_source
from pdf_to_epub_converter.ui.models import (
    Classification,
    MetadataForm,
    ProgressEvent,
    UiScreen,
    UiState,
)
from pdf_to_epub_converter.ui.models import OperationStatus as UiStatus
from pdf_to_epub_converter.ui.qt_compat import QtUnavailableError


class RecordingProgress:
    """Capture UI progress events without requiring Qt."""

    def __init__(self) -> None:
        self.events: list[ProgressEvent] = []

    def report(self, update: ProgressEvent) -> None:
        self.events.append(update)


class FakeAnalyzer:
    """Artifact-producing analyzer with explicit failure/cancellation modes."""

    def __init__(self) -> None:
        self.mode = "success"
        self.calls: list[str] = []

    def analyze(
        self,
        source_path: str,
        options: AnalysisOptions,
        *,
        progress: Any = None,
        cancellation: Any = None,
    ) -> AnalysisResult:
        del options, progress, cancellation
        raise AssertionError(f"artifact path was not selected for {source_path}")

    def analyze_artifact(
        self,
        source_path: str,
        options: AnalysisOptions,
        *,
        progress: Any = None,
        cancellation: Any = None,
    ) -> PdfAnalysisArtifact:
        del options, progress
        self.calls.append(source_path)
        if self.mode == "cancel":
            raise CancellationRequested()
        if self.mode == "fail":
            raise DomainOperationError(
                "synthetic analyzer failure", OperationErrorCode.ANALYSIS_FAILED
            )

        fingerprint = fingerprint_source(source_path, cancellation=cancellation)
        text_page = PageAnalysis(
            page_index=0,
            classification=PageClassification.TEXT,
            content_blocks=(ParagraphBlock("A short paragraph", reading_order=0, block_id="text"),),
        )
        image_page = PageAnalysis(
            page_index=1,
            classification=PageClassification.IMAGE,
            content_blocks=(
                ImageBlock(
                    asset_id="page-image",
                    is_full_page=True,
                    mime_type="image/png",
                    reading_order=0,
                    block_id="image",
                ),
                PageBreakBlock(reading_order=1, block_id="page-break"),
            ),
            warnings=(
                ProjectWarning(
                    "no_text_layer",
                    "The fixture page has no text layer.",
                    page_index=1,
                ),
            ),
            has_text_layer=False,
        )
        project = ConversionProject(
            project_id="fixture-project",
            source_path=source_path,
            source_fingerprint=fingerprint,
            metadata=BookMetadata(title="", authors=("Test Author",)),
            page_analyses=(text_page, image_page),
            analysis_complete=True,
        )
        image = AnalysisAsset("page-image", "image/png", b"bounded-image-bytes")
        thumbnails = (
            PdfPageArtifact(0, text_page, AnalysisAsset("thumbnail-0", "image/png", b"thumb-0")),
            PdfPageArtifact(1, image_page, AnalysisAsset("thumbnail-1", "image/png", b"thumb-1")),
        )
        return PdfAnalysisArtifact(project, (image,), thumbnails)


def make_facade(tmp_path: Path) -> tuple[ApplicationFacade, FakeAnalyzer, Path]:
    source = tmp_path / "source-book.pdf"
    source.write_bytes(b"source-pdf")
    projects = tmp_path / "projects"
    projects.mkdir()
    analyzer = FakeAnalyzer()
    repository = LocalProjectRepository(projects)
    facade = ApplicationFacade(
        repository,
        analyzer,
        EpubExporter(),
        EpubStructuralValidator(),
    )
    return facade, analyzer, source


def analyze(facade: ApplicationFacade, source: Path) -> Any:
    output = facade.analyze(
        str(source),
        progress=RecordingProgress(),
        cancellation=CancellationTokenSource().token,
    )
    assert output.status is UiStatus.COMPLETED, output.error_message
    assert output.project is not None
    return output.project


def test_import_stages_assets_and_maps_state_with_filename_fallback(tmp_path: Path) -> None:
    facade, analyzer, source = make_facade(tmp_path)

    view = analyze(facade, source)

    assert analyzer.calls == [str(source)]
    assert view.project_id == "fixture-project"
    assert view.metadata.title == "source-book"
    assert view.metadata.author == "Test Author"
    assert len(view.pages) == 2
    assert view.pages[0].selected_classification is Classification.TEXT
    assert view.pages[1].selected_classification is Classification.IMAGE
    assert view.pages[0].thumbnail is not None

    repository = facade._repository  # type: ignore[attr-defined]
    snapshot = repository.load_snapshot("fixture-project")
    assert snapshot.assets.read("page-image") == b"bounded-image-bytes"


@pytest.mark.parametrize(
    "mode, expected", [("fail", UiStatus.FAILED), ("cancel", UiStatus.CANCELLED)]
)
def test_import_failure_and_cancellation_are_typed(
    tmp_path: Path, mode: str, expected: UiStatus
) -> None:
    facade, analyzer, source = make_facade(tmp_path)
    analyzer.mode = mode

    output = facade.analyze(
        str(source),
        progress=RecordingProgress(),
        cancellation=CancellationTokenSource().token,
    )

    assert output.status is expected
    if expected is UiStatus.FAILED:
        assert output.error_code == OperationErrorCode.ANALYSIS_FAILED.value
        assert output.error_message
    else:
        assert output.error_code == OperationErrorCode.CANCELLED.value
        repository = facade._repository  # type: ignore[attr-defined]
        assert repository.list_project_ids()


def test_edits_are_immutable_and_autosave_uses_cas(tmp_path: Path) -> None:
    facade, _analyzer, source = make_facade(tmp_path)
    view = analyze(facade, source)
    original_project = facade.view_to_project(view.project_token)

    edited = facade.update_metadata(
        view.project_token,
        MetadataForm("Edited title", "Edited author", "en", cover_page_index=1),
    )
    classified = facade.update_page_classification(
        edited.project_token,
        0,
        Classification.TEXT,
    )
    chapter = facade.add_chapter(classified.project_token, "First", 0, 0, 1)
    chapter = facade.rename_chapter(chapter.project_token, "chapter-1", "Renamed")

    assert original_project.metadata.title == "source-book"
    assert facade.view_to_project(chapter.project_token).metadata.title == "Edited title"
    assert chapter.metadata.cover_page_index == 1
    assert chapter.chapters[0].title == "Renamed"

    facade.save_draft(chapter.project_token)
    saved = facade._repository.load_snapshot("fixture-project")  # type: ignore[attr-defined]
    assert saved.revision == 1
    assert saved.project.metadata.title == "Edited title"

    # An external writer advances the revision after the UI token was created.
    stale = facade.project_to_view(saved.project)
    external = saved.project.replace(metadata=replace_metadata(saved.project, "external"))
    facade._repository.save(external, expected_revision=saved.revision)  # type: ignore[attr-defined]
    changed = facade.update_metadata(stale.project_token, MetadataForm("stale", "Author", "en"))
    with pytest.raises(RevisionConflictError):
        facade.save_draft(changed.project_token)


def test_update_chapter_replaces_complete_definition_and_autosaves(tmp_path: Path) -> None:
    facade, _analyzer, source = make_facade(tmp_path)
    pages = tuple(
        PageAnalysis(
            page_index=page_index,
            classification=PageClassification.TEXT,
            content_blocks=(
                ParagraphBlock(
                    f"Page {page_index + 1}",
                    reading_order=0,
                    block_id=f"text-{page_index}",
                ),
            ),
        )
        for page_index in range(4)
    )
    original = ConversionProject(
        project_id="chapter-update-project",
        source_path=str(source),
        source_fingerprint=fingerprint_source(source),
        metadata=BookMetadata(title="Chapter update"),
        page_analyses=pages,
        chapters=(
            ChapterDefinition("First", 0, 0, chapter_id="first", level=1),
            ChapterDefinition("Original", 2, 2, chapter_id="second", level=2),
        ),
        analysis_complete=True,
    )
    facade._repository.save(original)  # type: ignore[attr-defined]
    view = facade.project_to_view(original)

    updated = facade.update_chapter(
        view.project_token,
        "second",
        title="Updated",
        start_page_index=1,
        end_page_index=3,
        level=1,
    )

    assert original.chapters[1] == ChapterDefinition("Original", 2, 2, chapter_id="second", level=2)
    assert updated.chapters[1].title == "Updated"
    assert updated.chapters[1].start_page_index == 1
    assert updated.chapters[1].end_page_index == 3
    assert updated.chapters[1].level == 1

    facade.save_draft(updated.project_token)
    saved = facade._repository.load_snapshot("chapter-update-project")  # type: ignore[attr-defined]
    assert saved.revision == 1
    assert saved.project.chapters[1] == ChapterDefinition(
        "Updated", 1, 3, chapter_id="second", level=1
    )

    with pytest.raises(ValueError, match="ordered and non-overlapping"):
        facade.update_chapter(
            updated.project_token,
            "second",
            title="Invalid overlap",
            start_page_index=0,
            end_page_index=3,
            level=1,
        )


def replace_metadata(project: ConversionProject, title: str) -> BookMetadata:
    return BookMetadata(
        title=title,
        authors=project.metadata.authors,
        language=project.metadata.language,
        identifier=project.metadata.identifier,
        publisher=project.metadata.publisher,
        description=project.metadata.description,
        subjects=project.metadata.subjects,
        rights=project.metadata.rights,
        published_date=project.metadata.published_date,
        cover_asset_id=project.metadata.cover_asset_id,
    )


def test_relink_moved_and_changed_source_states(tmp_path: Path) -> None:
    facade, _analyzer, source = make_facade(tmp_path)
    view = analyze(facade, source)
    moved = tmp_path / "moved-book.pdf"
    shutil.copyfile(source, moved)

    moved_view = facade.relink_source(
        view.project_token,
        str(moved),
        progress=RecordingProgress(),
        cancellation=CancellationTokenSource().token,
    )
    assert moved_view.source_status == "moved_same_content"
    assert moved_view.can_export

    changed = tmp_path / "changed-book.pdf"
    changed.write_bytes(b"different source")
    changed_view = facade.relink_source(
        moved_view.project_token,
        str(changed),
        progress=RecordingProgress(),
        cancellation=CancellationTokenSource().token,
    )
    assert changed_view.source_status == "changed_requires_reanalysis"
    assert not changed_view.can_export


def test_preview_export_validation_and_replace_confirmation(tmp_path: Path) -> None:
    facade, _analyzer, source = make_facade(tmp_path)
    view = analyze(facade, source)
    chapters = facade.add_chapter(view.project_token, "Chapter One", 0, 1, 1)
    structure = tuple(facade.preview_structure(chapters.project_token))

    assert any(item.kind == "chapter" and item.label == "Chapter One" for item in structure)
    assert any(item.kind == "page" and item.label == "Page 2" for item in structure)
    assert any(item.kind == "text" for item in structure)
    assert any(item.kind == "image" for item in structure)

    output_path = tmp_path / "book.epub"
    export_progress = RecordingProgress()
    result = facade.export(
        chapters.project_token,
        str(output_path),
        replace_existing=False,
        progress=export_progress,
        cancellation=CancellationTokenSource().token,
    )
    assert result.status is UiStatus.COMPLETED
    assert result.output_committed
    assert output_path.is_file()
    assert export_progress.events
    assert all(isinstance(event, ProgressEvent) for event in export_progress.events)
    assert any(event.stage == "export" and event.completed > 0 for event in export_progress.events)
    assert any(event.stage == "validation" and event.total > 0 for event in export_progress.events)

    output_path.write_bytes(b"sentinel")
    rejected = facade.export(
        chapters.project_token,
        str(output_path),
        replace_existing=False,
        progress=RecordingProgress(),
        cancellation=CancellationTokenSource().token,
    )
    assert rejected.status is UiStatus.FAILED
    assert rejected.error_code == OperationErrorCode.OUTPUT_REPLACE_FAILED.value
    assert output_path.read_bytes() == b"sentinel"

    replaced = facade.export(
        chapters.project_token,
        str(output_path),
        replace_existing=True,
        progress=RecordingProgress(),
        cancellation=CancellationTokenSource().token,
    )
    assert replaced.status is UiStatus.COMPLETED
    assert output_path.read_bytes() != b"sentinel"


def test_resume_prefers_saved_project_and_refreshes_missing_source(tmp_path: Path) -> None:
    facade, _analyzer, source = make_facade(tmp_path)
    view = analyze(facade, source)
    source.unlink()

    resumed = facade.resume_project()

    assert resumed is not None
    assert resumed.source_status == "missing"
    assert not resumed.can_export
    assert resumed.project_id == view.project_id


def test_startup_dependency_guard_is_actionable(monkeypatch: pytest.MonkeyPatch) -> None:
    from pdf_to_epub_converter import app

    monkeypatch.setattr(app, "require_qt", lambda: (_ for _ in ()).throw(QtUnavailableError()))
    with pytest.raises(app.ApplicationNotReadyError, match="PySide6"):
        app.build_application([])


def test_clear_persisted_projects_removes_only_app_owned_session_state(tmp_path: Path) -> None:
    from pdf_to_epub_converter.app import clear_persisted_projects

    projects = tmp_path / "projects"
    projects.mkdir()
    repository = LocalProjectRepository(projects)
    source = tmp_path / "source.pdf"
    source.write_bytes(b"source must survive")
    output = tmp_path / "export.epub"
    output.write_bytes(b"export must survive")

    facade = ApplicationFacade(
        repository,
        FakeAnalyzer(),
        EpubExporter(),
        EpubStructuralValidator(),
    )
    # Seed the repository under test with both the committed snapshot and the
    # incomplete draft shape used by older builds.
    view = analyze(facade, source)
    seeded_snapshot = repository.load_snapshot(view.project_id)
    repository.save_draft(
        ConversionProject(
            project_id=view.project_id,
            source_path=str(source),
            source_fingerprint=fingerprint_source(source),
            metadata=BookMetadata(title="stale session"),
            analysis_complete=False,
        ),
        expected_revision=seeded_snapshot.revision,
    )

    assert repository.list_project_ids() == (view.project_id,)
    assert clear_persisted_projects(repository) == (view.project_id,)
    assert repository.list_project_ids() == ()
    assert source.read_bytes() == b"source must survive"
    assert output.read_bytes() == b"export must survive"


def test_build_application_starts_fresh_for_two_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stale project is never restored, even when a second session follows the first."""

    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from pdf_to_epub_converter import app

    class CloseOnlyScheduler:
        def __init__(self) -> None:
            self.closed = False

        def close(self, *, wait: bool = True) -> None:
            assert wait
            self.closed = True

    local_app_data = tmp_path / "localappdata"
    local_app_data.mkdir()
    paths = ApplicationPaths(local_app_data)
    paths.ensure_directories()
    repository = LocalProjectRepository(projects_root=paths.projects_dir)
    source = tmp_path / "source.pdf"
    source.write_bytes(b"source must survive both launches")
    output = tmp_path / "export.epub"
    output.write_bytes(b"export must survive both launches")

    def seed_session() -> None:
        facade = ApplicationFacade(
            repository,
            FakeAnalyzer(),
            EpubExporter(),
            EpubStructuralValidator(),
        )
        view = analyze(facade, source)
        snapshot = repository.load_snapshot(view.project_id)
        repository.save_draft(
            ConversionProject(
                project_id=view.project_id,
                source_path=str(source),
                source_fingerprint=fingerprint_source(source),
                metadata=BookMetadata(title="legacy session"),
                analysis_complete=False,
            ),
            expected_revision=snapshot.revision,
        )

    def launch() -> Any:
        return app.build_application(
            paths=paths,
            repository=repository,
            analyzer=FakeAnalyzer(),
            exporter=EpubExporter(),
            validator=EpubStructuralValidator(),
            scheduler=CloseOnlyScheduler(),
            opener=object(),
        )

    seed_session()
    first = launch()
    try:
        assert first.controller.state == UiState()
        assert first.controller.state.screen is UiScreen.IMPORT
        assert repository.list_project_ids() == ()
        repository.save_draft(ConversionProject(project_id="runtime-only"))
        assert repository.list_project_ids() == ("runtime-only",)
    finally:
        first.window.close()
        first.close()
        assert repository.list_project_ids() == ()

    seed_session()
    second = launch()
    try:
        assert second.controller.state == UiState()
        assert second.controller.state.screen is UiScreen.IMPORT
        assert repository.list_project_ids() == ()
        assert source.read_bytes() == b"source must survive both launches"
        assert output.read_bytes() == b"export must survive both launches"
    finally:
        second.window.close()
        second.close()


def test_small_reportlab_pdf_reaches_real_analyzer_when_available(tmp_path: Path) -> None:
    reportlab = pytest.importorskip("reportlab.pdfgen.canvas")
    from pdf_to_epub_converter.analysis.pdf_analyzer import PdfProjectAnalyzer

    source = tmp_path / "generated.pdf"
    canvas = reportlab.Canvas(str(source), pagesize=(240, 320))
    canvas.setTitle("Generated title")
    canvas.setAuthor("Generated author")
    canvas.drawString(40, 270, "A bounded integration page")
    canvas.save()

    projects = tmp_path / "projects"
    projects.mkdir()
    facade = ApplicationFacade(
        LocalProjectRepository(projects),
        PdfProjectAnalyzer(),
        EpubExporter(),
        EpubStructuralValidator(),
    )
    analysis_progress = RecordingProgress()
    output = facade.analyze(
        str(source),
        progress=analysis_progress,
        cancellation=CancellationTokenSource().token,
    )

    assert output.status is UiStatus.COMPLETED, output.error_message
    assert output.project is not None
    assert output.project.pages
    assert analysis_progress.events
    assert all(isinstance(event, ProgressEvent) for event in analysis_progress.events)
    assert analysis_progress.events[0].stage == "analysis"
    assert analysis_progress.events[0].completed == 0
    assert analysis_progress.events[0].total == 2
    assert any(
        event.stage == "analysis" and event.completed == 1 and event.current_page_index == 0
        for event in analysis_progress.events
    )
