"""Concrete application facade for the offline PDF-to-EPUB workflow."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import RLock
from typing import Any, Protocol, cast

from ..analysis.artifact import (
    PdfAnalysisArtifact,
    PdfPageArtifact,
    stage_analysis_assets,
)
from ..domain.contracts import (
    AssetReader,
    CancellationRequested,
    CancellationToken,
    DomainOperationError,
    EpubExporter,
    EpubValidator,
    ProjectAnalyzer,
    ProjectNotFoundError,
    ProjectRepository,
    ProjectSnapshot,
    SourceMissingError,
    commit_project_snapshot,
    run_analysis,
    run_export,
    save_complete_project,
    save_project_draft,
)
from ..domain.models import (
    AnalysisOptions,
    AnalysisResult,
    BookMetadata,
    ChapterDefinition,
    ContentBlock,
    ConversionProject,
    ExportOptions,
    ImageBlock,
    OperationErrorCode,
    PageBreakBlock,
    PageClassification,
    ProgressUpdate,
    ProjectWarning,
    RelinkOutcome,
    TextBlock,
    ValidationIssue,
)
from ..domain.models import (
    OperationStatus as DomainOperationStatus,
)
from ..ui.models import (
    AnalysisOutput,
    AutosaveState,
    ChapterView,
    Classification,
    ExportOutput,
    MetadataForm,
    PageReviewItem,
    ProgressEvent,
    ProjectView,
    StructureItem,
    ThumbnailView,
    UiScreen,
    UiState,
    ValidationView,
    WarningView,
)
from ..ui.models import (
    OperationStatus as UiOperationStatus,
)
from ..ui.models import ProgressReporter as UiProgressReporter
from .source import SourceFileService, SourceFileServiceProtocol

_UNSET = object()


class ArtifactAnalyzer(Protocol):
    """Optional analyzer extension that exposes bounded asset payloads."""

    def analyze_artifact(
        self,
        source_path: str,
        options: AnalysisOptions,
        *,
        progress: Any = None,
        cancellation: CancellationToken | None = None,
    ) -> PdfAnalysisArtifact:
        """Analyze a source and retain only the assets needed for staging/UI."""


@dataclass(slots=True)
class ProjectSession:
    """Opaque UI token containing one immutable project and its CAS state."""

    project: ConversionProject
    revision: int | None
    assets: AssetReader | None = None
    thumbnails: tuple[ThumbnailView | None, ...] = ()
    dirty: bool = False
    _lock: RLock = field(default_factory=RLock, repr=False, compare=False)
    _generation: int = field(default=0, repr=False, compare=False)

    def snapshot(self) -> tuple[ConversionProject, int | None, AssetReader | None, bool]:
        """Read the token atomically across an autosave worker boundary."""

        with self._lock:
            return self.project, self.revision, self.assets, self.dirty

    def generation(self) -> int:
        """Return the edit generation used to protect an in-flight autosave."""

        with self._lock:
            return self._generation

    def install(
        self,
        project: ConversionProject,
        *,
        revision: int | None | object = _UNSET,
        assets: AssetReader | None | object = _UNSET,
        dirty: bool | object = _UNSET,
    ) -> None:
        """Install a newer immutable snapshot while preserving token identity."""

        with self._lock:
            self.project = project
            self._generation += 1
            if revision is not _UNSET:
                self.revision = cast(int | None, revision)
            if assets is not _UNSET:
                self.assets = cast(AssetReader | None, assets)
            if dirty is not _UNSET:
                self.dirty = cast(bool, dirty)


class _EmptyAssetReader:
    """Asset reader for valid text-only projects with no asset references."""

    def __init__(self, project_id: str) -> None:
        self._project_id = project_id

    @property
    def project_id(self) -> str:
        return self._project_id

    def exists(self, asset_id: str) -> bool:
        del asset_id
        return False

    def metadata(self, asset_id: str) -> Any:
        raise KeyError(asset_id)

    def read(self, asset_id: str) -> bytes:
        raise KeyError(asset_id)


class ApplicationFacade:
    """Map domain snapshots to UI values and coordinate all adapters.

    Analysis, relinking, and export are synchronous methods by design: the UI
    controller supplies the scheduler and calls them in worker threads.  Pure
    edits only construct validated immutable domain snapshots; the controller's
    existing autosave callback commits those snapshots away from the GUI.
    """

    def __init__(
        self,
        repository: ProjectRepository,
        analyzer: ProjectAnalyzer,
        exporter: EpubExporter,
        validator: EpubValidator,
        *,
        analysis_options: AnalysisOptions | None = None,
        source_service: SourceFileServiceProtocol | None = None,
    ) -> None:
        if not isinstance(repository, ProjectRepository):
            raise TypeError("repository must implement ProjectRepository")
        if not isinstance(analyzer, ProjectAnalyzer):
            raise TypeError("analyzer must implement ProjectAnalyzer")
        if not isinstance(exporter, EpubExporter):
            raise TypeError("exporter must implement EpubExporter")
        if not isinstance(validator, EpubValidator):
            raise TypeError("validator must implement EpubValidator")
        self._repository = repository
        self._analyzer = analyzer
        self._exporter = exporter
        self._validator = validator
        self._analysis_options = analysis_options or AnalysisOptions()
        self._source_service = source_service or SourceFileService()
        self._active_project_id: str | None = None
        self._active_lock = RLock()

    # ------------------------------------------------------------------
    # Public project mapping and recovery

    @property
    def active_project_id(self) -> str | None:
        """Return the project currently selected by the one-project workflow."""

        with self._active_lock:
            return self._active_project_id

    def project_to_view(self, project: ConversionProject) -> ProjectView:
        """Map a domain snapshot to the immutable UI project view."""

        session = self._session_for(project)
        return self._view_for_session(session)

    to_project_view = project_to_view

    def view_to_project(self, project: object) -> ConversionProject:
        """Resolve the opaque UI token or accept a domain snapshot directly."""

        return self._session_for(project).snapshot()[0]

    from_project_view = view_to_project

    def project_to_ui_state(
        self,
        project: ConversionProject,
        *,
        screen: UiScreen = UiScreen.REVIEW,
        autosave: AutosaveState = AutosaveState.CLEAN,
    ) -> UiState:
        """Build the complete controller state for a recovered project."""

        view = self.project_to_view(project)
        return UiState(
            screen=screen,
            project=view,
            metadata=view.metadata,
            pages=view.pages,
            chapters=view.chapters,
            warnings=view.warnings,
            autosave=autosave,
        )

    to_ui_state = project_to_ui_state

    def ui_state_to_project(self, state: UiState) -> ConversionProject:
        """Resolve the active immutable project from a controller state."""

        if not isinstance(state, UiState):
            raise TypeError("state must be a UiState")
        if state.project is None:
            raise ValueError("the UI state does not contain an active project")
        return self.view_to_project(state.project.project_token)

    from_ui_state = ui_state_to_project

    def resume_project(self, project_id: str | None = None) -> ProjectView | None:
        """Load the one saved project, preferring a recoverable draft."""

        identifiers = tuple(self._repository.list_project_ids())
        if project_id is None:
            if not identifiers:
                return None
            project_id = identifiers[0]
        elif project_id not in identifiers:
            raise ProjectNotFoundError(project_id)

        snapshot: ProjectSnapshot | None = None
        try:
            snapshot = self._repository.load_snapshot(project_id)
        except ProjectNotFoundError:
            snapshot = None

        project: ConversionProject
        revision: int | None
        assets: AssetReader | None
        draft_record = self._load_draft_record(project_id)
        if draft_record is not None:
            project = cast(ConversionProject, getattr(draft_record, "project", draft_record))
            revision = (
                cast(int | None, getattr(draft_record, "base_revision", None))
                if snapshot is not None
                else None
            )
            assets = snapshot.assets if snapshot is not None else None
        elif snapshot is not None:
            project = snapshot.project
            revision = snapshot.revision
            assets = snapshot.assets
        else:
            raise ProjectNotFoundError(project_id)

        project, changed = self._refresh_source_link(project)
        if changed:
            if project.analysis_complete:
                saved = save_complete_project(
                    self._repository,
                    project,
                    expected_revision=revision,
                )
                revision = saved.revision
                assets = saved.assets
            else:
                save_project_draft(
                    self._repository,
                    project,
                    expected_revision=revision,
                )

        session = ProjectSession(project, revision, assets)
        self._set_active_project(project.project_id)
        return self._view_for_session(session)

    load_project = resume_project
    load_or_resume = resume_project
    load_resume = resume_project

    # ------------------------------------------------------------------
    # Analysis and source handling

    def analyze(
        self,
        source_path: str,
        *,
        progress: UiProgressReporter,
        cancellation: CancellationToken,
    ) -> AnalysisOutput:
        """Analyze, stage assets, CAS-commit, and map one PDF to the UI."""

        try:
            source = _validated_pdf_path(source_path)
            _raise_if_cancelled(cancellation)
            artifact_method = getattr(self._analyzer, "analyze_artifact", None)
            thumbnails: tuple[ThumbnailView | None, ...] = ()
            if callable(artifact_method):
                artifact = artifact_method(
                    source,
                    self._analysis_options,
                    progress=_DomainToUiProgressAdapter(progress),
                    cancellation=cancellation,
                )
                if not isinstance(artifact, PdfAnalysisArtifact):
                    raise TypeError("analyze_artifact must return PdfAnalysisArtifact")
                project = artifact.project
                thumbnails = _thumbnail_views(artifact.page_artifacts)
                project = self._normalize_analyzed_project(project, source, cancellation)
                artifact = _replace_artifact_project(artifact, project)
                _raise_if_cancelled(cancellation)
                snapshot = self._commit_analysis_artifact(artifact, cancellation)
            else:
                result = run_analysis(
                    self._analyzer,
                    source,
                    self._analysis_options,
                    progress=_DomainToUiProgressAdapter(progress),
                    cancellation=cancellation,
                )
                if result.status is DomainOperationStatus.CANCELLED:
                    self._save_cancelled_draft(source_path)
                    return AnalysisOutput(
                        status=UiOperationStatus.CANCELLED,
                        error_code=OperationErrorCode.CANCELLED.value,
                    )
                if result.status is DomainOperationStatus.FAILED or result.project is None:
                    return _analysis_output_from_result(result)
                project = self._normalize_analyzed_project(result.project, source, cancellation)
                if project.asset_ids:
                    raise DomainOperationError(
                        "the analyzer returned asset references without asset payloads",
                        OperationErrorCode.MISSING_ASSET,
                    )
                snapshot = self._commit_complete(project)

            session = ProjectSession(
                snapshot.project,
                snapshot.revision,
                snapshot.assets,
                thumbnails,
            )
            self._set_active_project(snapshot.project.project_id)
            view = self._view_for_session(session)
            return AnalysisOutput(
                status=UiOperationStatus.COMPLETED,
                project=view,
                warnings=view.warnings,
            )
        except CancellationRequested:
            self._save_cancelled_draft(source_path)
            return AnalysisOutput(
                status=UiOperationStatus.CANCELLED,
                error_code=OperationErrorCode.CANCELLED.value,
            )
        except Exception as error:  # noqa: BLE001 - facade returns typed UI values
            return _failed_analysis_output(error)

    import_pdf = analyze

    def relink_source(
        self,
        project: object,
        source_path: str,
        *,
        progress: UiProgressReporter,
        cancellation: CancellationToken,
    ) -> ProjectView:
        """Compare a replacement source, persist the transition, and map it."""

        session = self._session_for(project)
        source = str(Path(source_path).expanduser())
        _raise_if_cancelled(cancellation)
        _report_ui_progress(progress, "relink", 0, 1, "Checking the replacement PDF")
        updated, _result = self._source_service.relink(
            session.snapshot()[0],
            source,
            cancellation=cancellation,
        )
        _raise_if_cancelled(cancellation)
        if updated.analysis_complete:
            saved = self._commit_session(session, updated)
            session = saved
        else:
            session.install(updated, dirty=True)
        _report_ui_progress(progress, "relink", 1, 1, "Source check complete")
        self._set_active_project(updated.project_id)
        return self._view_for_session(session)

    # ------------------------------------------------------------------
    # Immutable editing operations

    def update_metadata(self, project: object, metadata: MetadataForm) -> ProjectView:
        """Return a metadata-edited snapshot; persistence remains autosaved."""

        session = self._session_for(project)
        current, _revision, _assets, _dirty = session.snapshot()
        if not isinstance(metadata, MetadataForm):
            raise TypeError("metadata must be a MetadataForm")
        cover_asset_id = _cover_asset_for_page(current, metadata.cover_page_index)
        author = metadata.author.strip()
        language = metadata.language.strip() or current.metadata.language
        if not language:
            language = "en"
        replacement = BookMetadata(
            title=metadata.title,
            authors=(author,) if author else (),
            language=language,
            identifier=current.metadata.identifier,
            publisher=current.metadata.publisher,
            description=current.metadata.description,
            subjects=current.metadata.subjects,
            rights=current.metadata.rights,
            published_date=current.metadata.published_date,
            cover_asset_id=cover_asset_id,
        )
        return self._edit_session(session, replace(current, metadata=replacement))

    def update_page_classification(
        self,
        project: object,
        page_index: int,
        classification: Classification,
    ) -> ProjectView:
        """Return a snapshot with one validated classification override."""

        session = self._session_for(project)
        current = session.snapshot()[0]
        if not isinstance(page_index, int) or isinstance(page_index, bool):
            raise TypeError("page_index must be an integer")
        if not 0 <= page_index < current.page_count:
            raise IndexError("page_index is outside the analyzed page range")
        selected = _page_classification(classification)
        pages = list(current.page_analyses)
        pages[page_index] = pages[page_index].with_classification_override(selected)
        return self._edit_session(session, replace(current, page_analyses=tuple(pages)))

    def add_chapter(
        self,
        project: object,
        title: str,
        start_page_index: int,
        end_page_index: int,
        level: int,
    ) -> ProjectView:
        """Add a validated chapter at its page-ordered position."""

        session = self._session_for(project)
        current = session.snapshot()[0]
        chapter_id = _new_chapter_id(current, start_page_index)
        chapter = ChapterDefinition(
            title=title,
            start_page_index=start_page_index,
            end_page_index=end_page_index,
            chapter_id=chapter_id,
            level=level,
        )
        chapters = list(current.chapters)
        chapters.append(chapter)
        chapters.sort(key=lambda item: item.start_page_index)
        return self._edit_session(session, replace(current, chapters=tuple(chapters)))

    def remove_chapter(self, project: object, chapter_id: str) -> ProjectView:
        """Remove one chapter by its stable UI/domain identifier."""

        session = self._session_for(project)
        current = session.snapshot()[0]
        index = _chapter_index(current.chapters, chapter_id)
        existing_chapters = tuple(current.chapters)
        chapters = existing_chapters[:index] + existing_chapters[index + 1 :]
        return self._edit_session(session, replace(current, chapters=chapters))

    def rename_chapter(self, project: object, chapter_id: str, title: str) -> ProjectView:
        """Rename one chapter while preserving its range and identity."""

        session = self._session_for(project)
        current = session.snapshot()[0]
        index = _chapter_index(current.chapters, chapter_id)
        chapters = list(current.chapters)
        chapters[index] = replace(chapters[index], title=title)
        return self._edit_session(session, replace(current, chapters=tuple(chapters)))

    def reorder_chapter(self, project: object, chapter_id: str, new_index: int) -> ProjectView:
        """Move a chapter while keeping the domain's page-order invariant.

        The core model intentionally couples chapter order to non-overlapping
        page ranges.  A UI reorder therefore moves the chapter metadata into
        the existing range slot rather than producing an invalid out-of-order
        snapshot.
        """

        session = self._session_for(project)
        current = session.snapshot()[0]
        if type(new_index) is not int:
            raise TypeError("new_index must be an integer")
        chapters = list(current.chapters)
        index = _chapter_index(current.chapters, chapter_id)
        if not 0 <= new_index < len(chapters):
            raise IndexError("new_index is outside the chapter range")
        chapter = chapters.pop(index)
        chapters.insert(new_index, chapter)
        original_slots = tuple(current.chapters)
        reordered = tuple(
            replace(
                item,
                start_page_index=slot.start_page_index,
                end_page_index=slot.end_page_index,
                level=slot.level,
            )
            for item, slot in zip(chapters, original_slots, strict=True)
        )
        return self._edit_session(session, replace(current, chapters=reordered))

    def assign_chapter_start(
        self,
        project: object,
        chapter_id: str,
        start_page_index: int,
    ) -> ProjectView:
        """Assign a chapter start and resolve all affected inclusive ends."""

        session = self._session_for(project)
        current = session.snapshot()[0]
        if type(start_page_index) is not int:
            raise TypeError("start_page_index must be an integer")
        if not 0 <= start_page_index < current.page_count:
            raise IndexError("start_page_index is outside the analyzed page range")
        index = _chapter_index(current.chapters, chapter_id)
        starts = [chapter.start_page_index for chapter in current.chapters]
        starts[index] = start_page_index
        if len(starts) != len(set(starts)):
            raise ValueError("chapter starts must be unique")
        if starts != sorted(starts):
            raise ValueError("chapter starts must remain in page order")
        chapters = []
        for chapter_index, chapter in enumerate(current.chapters):
            end = (
                starts[chapter_index + 1] - 1
                if chapter_index + 1 < len(starts)
                else current.page_count - 1
            )
            chapters.append(
                replace(
                    chapter,
                    start_page_index=starts[chapter_index],
                    end_page_index=end,
                )
            )
        return self._edit_session(session, replace(current, chapters=tuple(chapters)))

    def update_chapter(
        self,
        project: object,
        chapter_id: str,
        *,
        title: str,
        start_page_index: int,
        end_page_index: int,
        level: int,
    ) -> ProjectView:
        """Replace one complete chapter definition with domain validation."""

        session = self._session_for(project)
        current = session.snapshot()[0]
        index = _chapter_index(current.chapters, chapter_id)
        chapters = list(current.chapters)
        existing = chapters[index]
        chapters[index] = ChapterDefinition(
            title=title,
            start_page_index=start_page_index,
            end_page_index=end_page_index,
            chapter_id=existing.chapter_id,
            level=level,
        )
        return self._edit_session(session, replace(current, chapters=tuple(chapters)))

    # ------------------------------------------------------------------
    # Preview, autosave, and export

    def preview_structure(self, project: object) -> Sequence[StructureItem]:
        """Return a bounded deterministic outline of EPUB pages and blocks."""

        current = self._session_for(project).snapshot()[0]
        return _preview_structure(current)

    def output_exists(self, output_path: str) -> bool:
        """Return whether a destination already exists on local storage."""

        if not isinstance(output_path, str) or not output_path.strip():
            return False
        try:
            return Path(output_path).expanduser().exists()
        except (OSError, ValueError):
            return False

    def save_draft(self, project: object) -> None:
        """Commit a dirty complete snapshot or persist an incomplete draft.

        The shared repository reserves ``draft.json`` for incomplete projects.
        User edits are complete, validated snapshots, so this method commits
        them to ``project.json`` with the same CAS token.  This preserves the
        controller's autosave contract without allowing a draft to hide the
        last exportable snapshot.
        """

        session = self._session_for(project)
        current, _revision, _assets, dirty = session.snapshot()
        if not dirty:
            return
        if current.analysis_complete:
            self._commit_session(session, current)
            return
        revision = session.snapshot()[1]
        save_project_draft(self._repository, current, expected_revision=revision)
        session.install(current, dirty=False)

    def export(
        self,
        project: object,
        output_path: str,
        *,
        replace_existing: bool,
        progress: UiProgressReporter,
        cancellation: CancellationToken,
    ) -> ExportOutput:
        """Validate and atomically export one project to a local EPUB path."""

        try:
            if not isinstance(output_path, str) or not output_path.strip():
                raise DomainOperationError(
                    "an EPUB output path is required",
                    OperationErrorCode.INVALID_METADATA,
                )
            destination = str(Path(output_path).expanduser())
            if Path(destination).suffix.casefold() != ".epub":
                raise DomainOperationError(
                    "the output filename must use the .epub extension",
                    OperationErrorCode.INVALID_METADATA,
                )
            if not replace_existing and self.output_exists(destination):
                raise DomainOperationError(
                    "the output already exists; explicit replacement confirmation is required",
                    OperationErrorCode.OUTPUT_REPLACE_FAILED,
                )
            session = self._session_for(project)
            current, _revision, assets, _dirty = session.snapshot()
            if assets is None:
                assets = self._assets_for_project(current)
            if assets is None:
                assets = _EmptyAssetReader(current.project_id)
            result = run_export(
                self._exporter,
                current,
                ExportOptions(output_path=destination),
                assets,
                self._validator,
                progress=_DomainToUiProgressAdapter(progress),
                cancellation=cancellation,
            )
            return _export_output_from_result(result, current.warnings)
        except CancellationRequested:
            return ExportOutput(
                status=UiOperationStatus.CANCELLED,
                error_code=OperationErrorCode.CANCELLED.value,
            )
        except Exception as error:  # noqa: BLE001 - facade returns typed UI values
            return _failed_export_output(error)

    # ------------------------------------------------------------------
    # Internal session and persistence helpers

    def _session_for(self, value: object) -> ProjectSession:
        if isinstance(value, ProjectSession):
            return value
        if isinstance(value, ProjectView):
            return self._session_for(value.project_token)
        if isinstance(value, ConversionProject):
            snapshot = self._try_load_snapshot(value.project_id)
            if snapshot is not None:
                return ProjectSession(value, snapshot.revision, snapshot.assets)
            return ProjectSession(value, None)
        raise TypeError("project must be a ProjectSession, ConversionProject, or UI token")

    def _edit_session(self, session: ProjectSession, project: ConversionProject) -> ProjectView:
        session.install(project, dirty=True)
        return self._view_for_session(session)

    def _commit_complete(self, project: ConversionProject) -> ProjectSnapshot:
        revision = self._existing_revision(project.project_id)
        return save_complete_project(
            self._repository,
            project,
            expected_revision=revision,
        )

    def _commit_analysis_artifact(
        self,
        artifact: PdfAnalysisArtifact,
        cancellation: CancellationToken,
    ) -> ProjectSnapshot:
        revision = self._existing_revision(artifact.project.project_id)
        transaction = self._repository.begin_snapshot(
            artifact.project.project_id,
            expected_revision=revision,
        )
        try:
            stage_analysis_assets(artifact, transaction)
            _raise_if_cancelled(cancellation)
            return commit_project_snapshot(transaction, artifact.project)
        except BaseException as error:
            try:
                transaction.abort()
            except BaseException:  # noqa: BLE001 - preserve the commit failure
                error.add_note("analysis transaction cleanup failed")
            raise

    def _commit_session(
        self, session: ProjectSession, project: ConversionProject
    ) -> ProjectSession:
        _current_project, revision, _assets, _dirty = session.snapshot()
        generation = session.generation()
        saved = save_complete_project(
            self._repository,
            project,
            expected_revision=revision,
        )
        with session._lock:
            if session._generation == generation:
                session.project = saved.project
                session.revision = saved.revision
                session.assets = saved.assets
                session.dirty = False
                session._generation += 1
            else:
                # An edit arrived while the repository write was in flight.
                # Keep that newer immutable project and only advance its CAS
                # token/assets to the revision just committed.
                session.revision = saved.revision
                session.assets = saved.assets
        return session

    def _existing_revision(self, project_id: str) -> int | None:
        snapshot = self._try_load_snapshot(project_id)
        return None if snapshot is None else snapshot.revision

    def _try_load_snapshot(self, project_id: str) -> ProjectSnapshot | None:
        try:
            return self._repository.load_snapshot(project_id)
        except ProjectNotFoundError:
            return None

    def _assets_for_project(self, project: ConversionProject) -> AssetReader | None:
        snapshot = self._try_load_snapshot(project.project_id)
        if snapshot is None:
            return None
        return snapshot.assets

    def _load_draft_record(self, project_id: str) -> object | None:
        loader = getattr(self._repository, "try_load_draft", None)
        if callable(loader):
            return cast(object | None, loader(project_id))
        loader = getattr(self._repository, "load_draft_record", None)
        if callable(loader):
            try:
                return cast(object | None, loader(project_id))
            except ProjectNotFoundError:
                return None
        loader = getattr(self._repository, "load_draft", None)
        if callable(loader):
            try:
                return cast(object | None, loader(project_id))
            except ProjectNotFoundError:
                return None
        return None

    def _set_active_project(self, project_id: str) -> None:
        with self._active_lock:
            self._active_project_id = project_id

    def _normalize_analyzed_project(
        self,
        project: ConversionProject,
        source_path: str,
        cancellation: CancellationToken,
    ) -> ConversionProject:
        if not isinstance(project, ConversionProject):
            raise TypeError("analyzer project must be a ConversionProject")
        _raise_if_cancelled(cancellation)
        source_fingerprint = project.source_fingerprint
        if source_fingerprint is None or project.source_path != source_path:
            source_fingerprint = self._source_service.fingerprint(
                source_path,
                cancellation=cancellation,
            )
        metadata = project.metadata
        fallback_title = Path(source_path).stem.strip() or "Untitled"
        title = metadata.title.strip()
        if not title or title.casefold() == "untitled":
            metadata = replace(metadata, title=fallback_title)
        normalized = replace(
            project,
            source_path=source_path,
            source_fingerprint=source_fingerprint,
            metadata=metadata,
            source_link_status=RelinkOutcome.MATCHED,
        )
        active_id = self.active_project_id
        if active_id is not None and active_id != normalized.project_id:
            normalized = replace(normalized, project_id=active_id)
        return normalized

    def _refresh_source_link(self, project: ConversionProject) -> tuple[ConversionProject, bool]:
        if project.source_path is None and project.source_fingerprint is None:
            return project, False
        updated, _result = self._source_service.relink(project, project.source_path)
        return updated, updated != project

    def _view_for_session(self, session: ProjectSession) -> ProjectView:
        project, _revision, _assets, _dirty = session.snapshot()
        return _project_view(project, session)

    export_epub = export
    relink = relink_source
    save_autosave = save_draft

    def _save_cancelled_draft(self, source_path: str) -> None:
        """Retain a small resumable source draft without touching last-good state."""

        try:
            source = str(Path(source_path).expanduser())
            fingerprint = self._source_service.fingerprint(source)
            project_id = self.active_project_id or f"pdf-{fingerprint.sha256[:32]}"
            draft = ConversionProject(
                project_id=project_id,
                source_path=source,
                source_fingerprint=fingerprint,
                metadata=BookMetadata(title=Path(source).stem or "Untitled"),
                analysis_complete=False,
            )
            snapshot = self._try_load_snapshot(project_id)
            save_project_draft(
                self._repository,
                draft,
                expected_revision=None if snapshot is None else snapshot.revision,
            )
        except Exception:  # noqa: BLE001 - recovery must not mask cancellation
            return


class ConversionApplicationFacade(ApplicationFacade):
    """Descriptive alias used by composition roots and integrations."""


ApplicationService = ApplicationFacade
ConversionFacade = ApplicationFacade


class _DomainToUiProgressAdapter:
    """Translate strict domain progress updates to UI progress events."""

    def __init__(self, target: UiProgressReporter) -> None:
        self._target = target

    def report(self, update: ProgressUpdate) -> None:
        if not isinstance(update, ProgressUpdate):
            raise TypeError("progress update must be a ProgressUpdate")
        self._target.report(
            ProgressEvent(
                stage=update.stage.value,
                completed=update.completed,
                total=update.total,
                message=update.message,
                current_page_index=update.current_page_index,
            )
        )


def _validated_pdf_path(source_path: str) -> str:
    if not isinstance(source_path, str) or not source_path.strip():
        raise SourceMissingError(source_path if isinstance(source_path, str) else None)
    path = Path(source_path).expanduser()
    if path.suffix.casefold() != ".pdf" or not path.is_file():
        raise SourceMissingError(str(path))
    return str(path)


def _raise_if_cancelled(cancellation: CancellationToken | None) -> None:
    if cancellation is None:
        return
    if cancellation.is_cancelled:
        cancellation.raise_if_cancelled()
        raise CancellationRequested()
    cancellation.raise_if_cancelled()


def _analysis_output_from_result(result: AnalysisResult) -> AnalysisOutput:
    if result.status is DomainOperationStatus.CANCELLED:
        return AnalysisOutput(
            status=UiOperationStatus.CANCELLED,
            error_code=OperationErrorCode.CANCELLED.value,
        )
    warnings = _warning_views(result.warnings)
    return AnalysisOutput(
        status=UiOperationStatus.FAILED,
        warnings=warnings,
        error_code=result.error_code.value if result.error_code else "analysis_failed",
        error_message=result.error_message or "PDF analysis failed.",
    )


def _failed_analysis_output(error: Exception) -> AnalysisOutput:
    code = _error_code(error, OperationErrorCode.ANALYSIS_FAILED)
    return AnalysisOutput(
        status=UiOperationStatus.FAILED,
        error_code=code.value,
        error_message=_error_message(error),
    )


def _export_output_from_result(
    result: Any,
    warnings: Sequence[ProjectWarning],
) -> ExportOutput:
    status = {
        DomainOperationStatus.COMPLETED: UiOperationStatus.COMPLETED,
        DomainOperationStatus.CANCELLED: UiOperationStatus.CANCELLED,
        DomainOperationStatus.FAILED: UiOperationStatus.FAILED,
    }[result.status]
    return ExportOutput(
        status=status,
        output_path=result.output_path,
        warnings=_warning_views((*warnings, *result.warnings)),
        validation_issues=_validation_views(result.validation_errors),
        error_code=result.error_code.value if result.error_code else None,
        error_message=result.error_message,
        output_committed=result.output_committed,
    )


def _failed_export_output(error: Exception) -> ExportOutput:
    code = _error_code(error, OperationErrorCode.EXPORT_FAILED)
    validation_issues: tuple[ValidationView, ...] = ()
    issues = getattr(error, "issues", ())
    if issues:
        validation_issues = _validation_views(issues)
    if code is OperationErrorCode.VALIDATION_FAILED and not validation_issues:
        validation_issues = (ValidationView("validation_failed", _error_message(error)),)
    return ExportOutput(
        status=UiOperationStatus.FAILED,
        validation_issues=validation_issues,
        error_code=code.value,
        error_message=_error_message(error),
    )


def _error_code(error: Exception, fallback: OperationErrorCode) -> OperationErrorCode:
    if isinstance(error, DomainOperationError):
        return error.error_code
    if isinstance(error, FileNotFoundError):
        return OperationErrorCode.SOURCE_MISSING
    if isinstance(error, OSError):
        return OperationErrorCode.IO_ERROR
    return fallback


def _error_message(error: Exception) -> str:
    message = str(error).strip()
    return message or error.__class__.__name__


def _project_view(project: ConversionProject, session: ProjectSession) -> ProjectView:
    metadata = project.metadata
    cover_page_index = _page_for_asset(project, metadata.cover_asset_id)
    form = MetadataForm(
        title=metadata.title,
        author=metadata.authors[0] if metadata.authors else "",
        language=metadata.language,
        cover_page_index=cover_page_index,
    )
    page_warnings = {
        page.page_index: _warning_views(page.warnings) for page in project.page_analyses
    }
    thumbnails = session.thumbnails
    pages: list[PageReviewItem] = []
    for page in project.page_analyses:
        thumbnail = thumbnails[page.page_index] if page.page_index < len(thumbnails) else None
        text_preview = " ".join(block.text for block in page.text_blocks)[:240]
        pages.append(
            PageReviewItem(
                page_index=page.page_index,
                detected_classification=Classification(page.detected_classification.value),
                selected_classification=Classification(page.effective_classification.value),
                thumbnail=thumbnail,
                warnings=page_warnings.get(page.page_index, ()),
                has_text_layer=page.has_text_layer,
                text_character_count=page.text_character_count,
                text_preview=text_preview,
            )
        )
    chapters = tuple(
        ChapterView(
            chapter_id=chapter.chapter_id or _fallback_chapter_id(index),
            title=chapter.title,
            start_page_index=chapter.start_page_index,
            end_page_index=chapter.end_page_index,
            level=chapter.level,
        )
        for index, chapter in enumerate(project.chapters)
    )
    warnings = _warning_views(
        tuple(
            dict.fromkeys(
                (
                    *project.warnings,
                    *(warning for page in project.page_analyses for warning in page.warnings),
                )
            )
        )
    )
    source_path = project.source_path or "(source unavailable)"
    return ProjectView(
        project_token=session,
        project_id=project.project_id,
        source_path=source_path,
        metadata=form,
        pages=tuple(pages),
        chapters=chapters,
        warnings=warnings,
        can_export=project.can_export,
        source_status=project.source_link_status.value,
    )


def _warning_views(warnings: Sequence[ProjectWarning]) -> tuple[WarningView, ...]:
    result: list[WarningView] = []
    seen: set[tuple[str, str, int | None, str, str | None]] = set()
    for warning in warnings:
        if not isinstance(warning, ProjectWarning):
            continue
        key = (
            warning.code,
            warning.message,
            warning.page_index,
            warning.severity.value,
            warning.block_id,
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(
            WarningView(
                code=warning.code,
                message=warning.message,
                page_index=warning.page_index,
                severity=warning.severity.value,
                block_id=warning.block_id,
            )
        )
    return tuple(result)


def _validation_views(issues: Sequence[ValidationIssue]) -> tuple[ValidationView, ...]:
    return tuple(
        ValidationView(issue.code, issue.message, issue.path)
        for issue in issues
        if isinstance(issue, ValidationIssue)
    )


def _thumbnail_views(artifacts: Sequence[PdfPageArtifact]) -> tuple[ThumbnailView | None, ...]:
    thumbnails: list[ThumbnailView | None] = []
    for artifact in artifacts:
        thumbnail = artifact.thumbnail
        thumbnails.append(
            None if thumbnail is None else ThumbnailView(thumbnail.data, thumbnail.mime_type)
        )
    return tuple(thumbnails)


def _replace_artifact_project(
    artifact: PdfAnalysisArtifact,
    project: ConversionProject,
) -> PdfAnalysisArtifact:
    if artifact.project is project:
        return artifact
    return PdfAnalysisArtifact(
        project=project,
        assets=artifact.assets,
        page_artifacts=artifact.page_artifacts,
    )


def _page_classification(classification: Classification) -> PageClassification:
    if not isinstance(classification, Classification):
        raise TypeError("classification must be a Classification")
    return PageClassification(classification.value)


def _cover_asset_for_page(project: ConversionProject, page_index: int | None) -> str | None:
    if page_index is None:
        return None
    if type(page_index) is not int or not 0 <= page_index < project.page_count:
        raise IndexError("cover_page_index is outside the analyzed page range")
    image_blocks = project.page_analyses[page_index].image_blocks
    if not image_blocks:
        raise ValueError("the selected cover page does not contain an image")
    return image_blocks[0].asset_id


def _page_for_asset(project: ConversionProject, asset_id: str | None) -> int | None:
    if asset_id is None:
        return None
    for page in project.page_analyses:
        if any(image.asset_id == asset_id for image in page.image_blocks):
            return page.page_index
    return None


def _new_chapter_id(project: ConversionProject, start_page_index: int) -> str:
    existing = {chapter.chapter_id for chapter in project.chapters if chapter.chapter_id}
    base = f"chapter-{start_page_index + 1}"
    candidate = base
    suffix = 2
    while candidate in existing:
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate


def _fallback_chapter_id(index: int) -> str:
    return f"chapter-{index + 1}"


def _chapter_index(chapters: Sequence[ChapterDefinition], chapter_id: str) -> int:
    if not isinstance(chapter_id, str) or not chapter_id.strip():
        raise ValueError("chapter_id must be a non-empty string")
    for index, chapter in enumerate(chapters):
        if chapter.chapter_id == chapter_id or (
            chapter.chapter_id is None and _fallback_chapter_id(index) == chapter_id
        ):
            return index
    raise KeyError(f"chapter {chapter_id!r} was not found")


def _preview_structure(project: ConversionProject) -> tuple[StructureItem, ...]:
    items: list[StructureItem] = [
        StructureItem("mimetype", "EPUB mimetype", "file"),
        StructureItem("META-INF/container.xml", "Container", "container"),
        StructureItem("OEBPS/content.opf", "Package metadata", "package"),
        StructureItem("OEBPS/nav.xhtml", "Navigation", "navigation"),
        StructureItem("OEBPS/styles.css", "Stylesheet", "style"),
    ]
    if project.cover_asset_id is not None:
        items.append(StructureItem("OEBPS/cover.xhtml", "Cover", "cover"))

    sections = project.export_sections()
    for section_number, section in enumerate(sections, start=1):
        document_path = f"OEBPS/chapters/section-{section_number:03d}.xhtml"
        kind = "chapter" if not section.automatic else "section"
        depth = max(0, section.level - 1)
        items.append(StructureItem(document_path, section.title, kind, depth))
        for page_index in range(section.start_page_index, section.end_page_index + 1):
            page = project.page_analyses[page_index]
            page_path = f"{document_path}#page-{page_index + 1:04d}"
            items.append(StructureItem(page_path, f"Page {page_index + 1}", "page", depth + 1))
            for block in page.ordered_blocks:
                items.append(
                    StructureItem(
                        f"{page_path}#block-{_block_identifier(block)}",
                        _block_label(block, page_index),
                        block.block_type.value,
                        depth + 2,
                    )
                )

    for asset_index, asset_id in enumerate(project.asset_ids, start=1):
        label = (
            "Cover image" if asset_id == project.cover_asset_id else f"Image asset {asset_index}"
        )
        extension = _asset_extension(project, asset_id)
        filename = (
            f"cover{extension}"
            if asset_id == project.cover_asset_id
            else f"asset-{asset_index:03d}{extension}"
        )
        items.append(StructureItem(f"OEBPS/images/{filename}", label, "image", 1))
    return tuple(items)


def _block_identifier(block: ContentBlock) -> str:
    if isinstance(block, TextBlock):
        return block.block_id or f"text-{block.reading_order}"
    if isinstance(block, ImageBlock):
        return block.block_id or block.asset_id
    if isinstance(block, PageBreakBlock):
        return block.block_id or f"pagebreak-{block.reading_order}"
    return f"block-{getattr(block, 'reading_order', 0)}"


def _block_label(block: ContentBlock, page_index: int) -> str:
    if isinstance(block, TextBlock):
        text = " ".join(block.text.split())[:72]
        return f"Text: {text}"
    if isinstance(block, ImageBlock):
        return f"Image: {block.asset_id}"
    if isinstance(block, PageBreakBlock):
        return f"Page break after page {page_index + 1}"
    return "Content block"


def _asset_extension(project: ConversionProject, asset_id: str) -> str:
    """Return the deterministic EPUB suffix used for one referenced asset."""

    mime_types = {
        image.asset_id: image.mime_type
        for page in project.page_analyses
        for image in page.image_blocks
    }
    return {
        "image/avif": ".avif",
        "image/bmp": ".bmp",
        "image/gif": ".gif",
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/svg+xml": ".svg",
        "image/tiff": ".tif",
        "image/webp": ".webp",
    }.get(mime_types.get(asset_id, ""), ".img")


def _report_ui_progress(
    progress: UiProgressReporter,
    stage: str,
    completed: int,
    total: int,
    message: str,
) -> None:
    progress.report(ProgressEvent(stage, completed, total, message))


__all__ = [
    "ApplicationFacade",
    "ApplicationService",
    "ArtifactAnalyzer",
    "ConversionApplicationFacade",
    "ConversionFacade",
    "ProjectSession",
]
