"""Focused coverage for strict project serialization and schema migrations."""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from typing import Any

import pytest

from pdf_to_epub_converter.domain import (
    BookMetadata,
    BoundingBox,
    ChapterDefinition,
    ConversionProject,
    HeadingBlock,
    ImageBlock,
    PageAnalysis,
    PageClassification,
    ProjectSerializationError,
    ProjectWarning,
    RelinkOutcome,
    SourceFingerprint,
    TextBlockKind,
    WarningSeverity,
    canonical_project_json,
    project_from_dict,
    project_from_json,
    project_to_dict,
    project_to_json,
    serialization,
)


def _complete_project() -> ConversionProject:
    """Build one valid project containing metadata, blocks, warnings, and chapters."""

    bounds = BoundingBox(left=0.0, top=0.0, right=100.0, bottom=120.0)
    heading = HeadingBlock(
        text="A heading",
        bounds=bounds,
        reading_order=0,
        block_id="heading-1",
    )
    image = ImageBlock(
        asset_id="asset-1",
        bounds=bounds,
        mime_type="image/png",
        alt_text="An illustration",
        reading_order=1,
        block_id="image-1",
    )
    page_warning = ProjectWarning(
        code="low_confidence",
        message="The page classification may need review.",
        page_index=0,
        severity=WarningSeverity.WARNING,
        block_id="heading-1",
    )
    page = PageAnalysis(
        page_index=0,
        classification=PageClassification.MIXED,
        content_blocks=[heading, image],
        classification_override=PageClassification.MIXED,
        warnings=[page_warning],
        page_width=600,
        page_height=800,
        has_text_layer=True,
        text_character_count=42,
    )
    source_path = r"C:\Books\source.pdf"
    fingerprint = SourceFingerprint(
        source_path=source_path,
        size_bytes=1024,
        modified_time_ns=123456789,
        sha256="a" * 64,
    )
    return ConversionProject(
        project_id="project-1",
        source_path=source_path,
        source_fingerprint=fingerprint,
        metadata=BookMetadata(
            title="A book",
            authors=["An Author"],
            language="en",
            identifier="book-1",
            publisher="A Publisher",
            description="A description",
            subjects=["fiction"],
            rights="All rights reserved",
            published_date="2026-08-14",
            cover_asset_id="asset-1",
        ),
        page_analyses=[page],
        chapters=[
            ChapterDefinition(
                title="Chapter One",
                start_page_index=0,
                end_page_index=0,
                chapter_id="chapter-1",
                level=1,
            )
        ],
        warnings=[
            ProjectWarning(
                code="project_note",
                message="A project-level note.",
                severity=WarningSeverity.INFO,
            )
        ],
        analysis_complete=True,
        source_link_status=RelinkOutcome.MATCHED,
    )


V0_FIXTURE: dict[str, Any] = {
    "schema_version": 0,
    "project": {
        "project_id": "legacy-project",
        "metadata": {"title": "Legacy book"},
        "page_analyses": [
            {
                "page_index": 0,
                "classification": "text",
                "content_blocks": [
                    {
                        "type": "text",
                        "text": "Legacy text",
                    }
                ],
            }
        ],
        "chapters": [
            {
                "title": "Legacy chapter",
                "start_page_index": 0,
            }
        ],
        "warnings": [],
    },
}

V0_ZERO_PAGE_COMPLETE_FIXTURE: dict[str, Any] = {
    "schema_version": 0,
    "project": {
        "project_id": "legacy-zero-page",
        "source_path": "legacy.pdf",
        "source_fingerprint": {
            "source_path": "legacy.pdf",
            "size_bytes": 100,
            "modified_time_ns": 200,
            "sha256": "b" * 64,
        },
        "source_link_status": RelinkOutcome.MATCHED.value,
        "metadata": {"title": "Legacy empty analysis"},
        "page_analyses": [],
        "chapters": [],
        "warnings": [],
        "analysis_complete": True,
    },
}


def test_valid_project_has_json_safe_deterministic_round_trip() -> None:
    project = _complete_project()

    serialized = project_to_dict(project)
    json.dumps(serialized, allow_nan=False)
    canonical = canonical_project_json(project)

    assert canonical == canonical_project_json(project_from_json(canonical))
    assert project_to_dict(project_from_json(project_to_json(project))) == serialized
    assert canonical == json.dumps(
        serialized,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    assert canonical.index('"project"') < canonical.index('"schema_version"')


def test_standalone_custom_cover_round_trips_without_page_body_reference() -> None:
    project = _complete_project()
    project = replace(
        project,
        metadata=replace(project.metadata, cover_asset_id="custom-cover"),
    )

    payload = project_to_dict(project)
    restored = project_from_dict(payload)

    assert restored == project
    assert restored.cover_asset_id == "custom-cover"
    assert all(
        image.asset_id != "custom-cover"
        for page in restored.page_analyses
        for image in page.image_blocks
    )


def test_v0_fixture_migrates_and_reserializes_as_strict_v1() -> None:
    migrated_project = project_from_dict(copy.deepcopy(V0_FIXTURE))
    migrated_payload = project_to_dict(migrated_project)

    assert migrated_payload["schema_version"] == 1
    assert migrated_payload["project"] == {
        "analysis_complete": False,
        "chapters": [
            {
                "chapter_id": None,
                "end_page_index": 0,
                "level": 1,
                "start_page_index": 0,
                "title": "Legacy chapter",
            }
        ],
        "metadata": {
            "authors": [],
            "cover_asset_id": None,
            "description": None,
            "identifier": None,
            "language": "en",
            "published_date": None,
            "publisher": None,
            "rights": None,
            "subjects": [],
            "title": "Legacy book",
        },
        "page_analyses": [
            {
                "classification": "text",
                "classification_override": None,
                "content_blocks": [
                    {
                        "block_id": None,
                        "bounds": None,
                        "kind": TextBlockKind.PARAGRAPH.value,
                        "reading_order": 0,
                        "text": "Legacy text",
                        "type": "text",
                    }
                ],
                "has_text_layer": True,
                "page_height": None,
                "page_index": 0,
                "page_width": None,
                "text_character_count": 0,
                "warnings": [],
            }
        ],
        "project_id": "legacy-project",
        "source_fingerprint": None,
        "source_link_status": "matched",
        "source_path": None,
        "warnings": [],
    }

    first_migration = serialization.PROJECT_MIGRATIONS[0](copy.deepcopy(V0_FIXTURE))
    second_migration = serialization.PROJECT_MIGRATIONS[0](copy.deepcopy(first_migration))
    assert first_migration == second_migration
    assert canonical_project_json(migrated_project) == canonical_project_json(
        project_from_json(canonical_project_json(migrated_project))
    )


def test_complete_project_without_source_identity_is_rejected_during_loading() -> None:
    payload = project_to_dict(_complete_project())
    payload["project"]["source_path"] = None
    payload["project"]["source_fingerprint"] = None
    payload["project"]["source_link_status"] = RelinkOutcome.MISSING.value

    with pytest.raises(ProjectSerializationError, match=r"root\.project.*complete project"):
        project_from_dict(payload)


def test_migration_cannot_create_complete_project_without_source_identity() -> None:
    legacy_payload = copy.deepcopy(V0_FIXTURE)
    legacy_payload["project"]["analysis_complete"] = True
    legacy_payload["project"]["source_link_status"] = RelinkOutcome.MISSING.value

    with pytest.raises(ProjectSerializationError, match=r"root\.project.*complete project"):
        project_from_dict(legacy_payload)


def test_current_v1_complete_project_requires_analyzed_pages_during_loading() -> None:
    current_payload = project_to_dict(_complete_project())
    current_payload["project"]["page_analyses"] = []
    current_payload["project"]["chapters"] = []

    with pytest.raises(
        ProjectSerializationError,
        match=r"root\.project.*at least one analyzed page",
    ):
        project_from_dict(current_payload)


def test_v0_zero_page_completion_migrates_to_incomplete_recovery_draft() -> None:
    migrated_payload = serialization.PROJECT_MIGRATIONS[0](
        copy.deepcopy(V0_ZERO_PAGE_COMPLETE_FIXTURE)
    )
    project = project_from_dict(copy.deepcopy(V0_ZERO_PAGE_COMPLETE_FIXTURE))

    assert migrated_payload["schema_version"] == 1
    assert migrated_payload["project"]["analysis_complete"] is False
    assert project.analysis_complete is False
    assert project.page_count == 0
    assert project.can_export is False


def test_migrated_zero_page_draft_has_deterministic_canonical_round_trip() -> None:
    project = project_from_dict(copy.deepcopy(V0_ZERO_PAGE_COMPLETE_FIXTURE))
    canonical = canonical_project_json(project)
    reloaded = project_from_json(canonical)

    assert reloaded == project
    assert reloaded.analysis_complete is False
    assert canonical_project_json(reloaded) == canonical
    assert project_to_dict(reloaded)["project"]["analysis_complete"] is False


def test_malformed_json_inputs_use_path_bearing_serialization_errors() -> None:
    malformed_inputs = [
        (None, "root"),
        (123, "root"),
        ('{"schema_version": 1, "schema_version": 1, "project": {}}', "root"),
        ('{"schema_version": 1, "project": NaN}', "root"),
    ]

    for payload, expected_path in malformed_inputs:
        with pytest.raises(ProjectSerializationError) as error:
            project_from_json(payload)
        assert expected_path in str(error.value)


def test_required_fields_and_unknown_keys_are_rejected_recursively() -> None:
    missing_field = project_to_dict(_complete_project())
    del missing_field["project"]["metadata"]["language"]
    with pytest.raises(ProjectSerializationError, match=r"root\.project\.metadata\.language"):
        project_from_dict(missing_field)

    unknown_field = project_to_dict(_complete_project())
    unknown_field["project"]["page_analyses"][0]["content_blocks"][0]["unexpected"] = True
    with pytest.raises(ProjectSerializationError, match=r"root\.project\.page_analyses\[0\]"):
        project_from_dict(unknown_field)


def test_invalid_enum_geometry_and_constructor_errors_are_wrapped_with_paths() -> None:
    invalid_enum = project_to_dict(_complete_project())
    invalid_enum["project"]["source_link_status"] = "not-a-relink-outcome"
    with pytest.raises(ProjectSerializationError, match=r"root\.project\.source_link_status"):
        project_from_dict(invalid_enum)

    invalid_geometry = project_to_dict(_complete_project())
    invalid_geometry["project"]["page_analyses"][0]["content_blocks"][0]["bounds"]["right"] = 0.0
    with pytest.raises(
        ProjectSerializationError,
        match=r"root\.project\.page_analyses\[0\]\.content_blocks\[0\]\.bounds",
    ):
        project_from_dict(invalid_geometry)

    invalid_constructor = project_to_dict(_complete_project())
    invalid_constructor["project"]["chapters"][0]["end_page_index"] = 1
    with pytest.raises(ProjectSerializationError, match=r"root\.project"):
        project_from_dict(invalid_constructor)


def test_old_and_future_schema_versions_are_rejected() -> None:
    too_old = copy.deepcopy(V0_FIXTURE)
    too_old["schema_version"] = -1
    with pytest.raises(ProjectSerializationError, match=r"root\.schema_version"):
        project_from_dict(too_old)

    too_new = copy.deepcopy(V0_FIXTURE)
    too_new["schema_version"] = serialization.CURRENT_PROJECT_SCHEMA_VERSION + 1
    with pytest.raises(ProjectSerializationError, match=r"root\.schema_version"):
        project_from_dict(too_new)


def test_migrations_must_advance_exactly_one_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(serialization, "CURRENT_PROJECT_SCHEMA_VERSION", 2)
    monkeypatch.setitem(
        serialization.PROJECT_MIGRATIONS,
        0,
        lambda payload: {**payload, "schema_version": 2},
    )

    with pytest.raises(ProjectSerializationError, match="exactly one version"):
        project_from_dict(copy.deepcopy(V0_FIXTURE))


def test_migration_output_above_current_version_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        serialization.PROJECT_MIGRATIONS,
        0,
        lambda payload: {**payload, "schema_version": 2},
    )

    with pytest.raises(ProjectSerializationError, match="unsupported future"):
        project_from_dict(copy.deepcopy(V0_FIXTURE))


def test_migration_cycles_and_gaps_are_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(serialization, "CURRENT_PROJECT_SCHEMA_VERSION", 2)
    monkeypatch.setitem(
        serialization.PROJECT_MIGRATIONS,
        0,
        lambda payload: {**payload, "schema_version": 1},
    )
    monkeypatch.setitem(
        serialization.PROJECT_MIGRATIONS,
        1,
        lambda payload: {**payload, "schema_version": 0},
    )

    with pytest.raises(ProjectSerializationError, match="migration cycle"):
        project_from_dict(copy.deepcopy(V0_FIXTURE))

    monkeypatch.setitem(
        serialization.PROJECT_MIGRATIONS,
        0,
        lambda payload: {**payload, "schema_version": 1},
    )
    monkeypatch.delitem(serialization.PROJECT_MIGRATIONS, 1)

    with pytest.raises(ProjectSerializationError, match="No migration is registered"):
        project_from_dict(copy.deepcopy(V0_FIXTURE))
