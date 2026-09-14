"""Focused checks for the Windows packaging contract."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PACKAGING_ROOT = PROJECT_ROOT / "packaging"
RELEASE_WORKFLOW = PROJECT_ROOT / ".github" / "workflows" / "windows-release.yml"
AUDIT_SCRIPT = PACKAGING_ROOT / "audit_bundle.py"
COMMON_REQUIRED_PATHS = (
    "_internal/PySide6/QtCore.pyd",
    "_internal/PySide6/QtGui.pyd",
    "_internal/PySide6/QtWidgets.pyd",
    "_internal/PySide6/Qt6Core.dll",
    "_internal/PySide6/Qt6Gui.dll",
    "_internal/PySide6/Qt6Widgets.dll",
    "_internal/PySide6/plugins/platforms/qwindows.dll",
    "_internal/PySide6/plugins/platforms/qoffscreen.dll",
    "_internal/PySide6/plugins/imageformats/qgif.dll",
    "_internal/PySide6/plugins/imageformats/qico.dll",
    "_internal/PySide6/plugins/imageformats/qjpeg.dll",
)
STYLE_PLUGIN_PATHS = (
    "_internal/PySide6/plugins/styles/qwindowsvistastyle.dll",
    "_internal/PySide6/plugins/styles/qmodernwindowsstyle.dll",
)
VALID_REQUIRED_PATHS = (*COMMON_REQUIRED_PATHS, STYLE_PLUGIN_PATHS[0])


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _make_bundle(tmp_path: Path, paths: tuple[str, ...] = VALID_REQUIRED_PATHS) -> Path:
    bundle = tmp_path / "bundle"
    for relative_path in paths:
        target = bundle / Path(relative_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
    return bundle


def _run_audit(
    bundle: Path,
    result: Path,
    max_mib: str = "400",
) -> tuple[subprocess.CompletedProcess[str], dict[str, object], str]:
    completed = subprocess.run(
        [
            sys.executable,
            str(AUDIT_SCRIPT),
            "--bundle",
            str(bundle),
            "--result",
            str(result),
            "--max-size-mib",
            max_mib,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    result_text = result.read_text(encoding="utf-8")
    return completed, json.loads(result_text), result_text


def test_supported_python_range_and_packaging_dependencies() -> None:
    with (PROJECT_ROOT / "pyproject.toml").open("rb") as source:
        project = tomllib.load(source)

    assert project["project"]["requires-python"] == ">=3.12,<3.15"
    optional_dependencies = project["project"]["optional-dependencies"]
    assert any(requirement.lower().startswith("reportlab") for requirement in optional_dependencies["dev"])
    assert any(requirement.lower().startswith("pyinstaller") for requirement in optional_dependencies["packaging"])
    assert any(requirement.lower().startswith("build") for requirement in optional_dependencies["packaging"])


def test_spec_targets_live_entry_and_portable_collection() -> None:
    spec = _read(PACKAGING_ROOT / "pdf_to_epub_converter.spec")

    assert "source_root / \"pdf_to_epub_converter\" / \"app.py\"" in spec
    assert (PROJECT_ROOT / "src/pdf_to_epub_converter/assets/app_icon.png").is_file()
    assert (PACKAGING_ROOT / "app_icon.ico").is_file()
    assert 'icon=str(executable_icon)' in spec
    assert '"pdf_to_epub_converter/assets"' in spec
    assert "package-context launcher" in spec or "launcher" in spec
    assert "COLLECT(" in spec
    assert "console=False" in spec
    assert "runtime_hooks" in spec
    for package_name in ("PySide6", "pypdfium2", "PIL", "pdfplumber", "pdfminer", "pypdf", "cryptography", "cffi"):
        assert f'"{package_name}"' in spec
    assert "Poppler" not in spec

    assert 'collect_data_files("PySide6")' not in spec
    assert 'collect_dynamic_libs("PySide6")' not in spec
    assert 'hookspath=[str(hooks_root)]' in spec
    hooks_root = PACKAGING_ROOT / "pyinstaller_hooks"
    assert (hooks_root / "hook-PySide6.QtCore.py").is_file()
    assert (hooks_root / "hook-PySide6.QtGui.py").is_file()
    assert (hooks_root / "hook-PySide6.QtWidgets.py").is_file()
    selective_hook = _read(hooks_root / "_selective_qt_hook.py")
    assert "styles/qwindowsvistastyle.dll" in selective_hook
    assert "styles/qmodernwindowsstyle.dll" in selective_hook
    for qt_module in ("PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets"):
        assert f'"{qt_module}"' in spec
    for plugin in (
        "platforms/qwindows.dll",
        "platforms/qoffscreen.dll",
        "styles/qwindowsvistastyle.dll",
        "styles/qmodernwindowsstyle.dll",
        "imageformats/qgif.dll",
        "imageformats/qico.dll",
        "imageformats/qjpeg.dll",
    ):
        assert plugin in spec
    for excluded_family in ("QtWebEngineCore", "QtQml", "QtMultimedia", "QtPdf", "QtDesigner", "QtHelp"):
        assert excluded_family in spec


def test_spec_pins_one_pyside6_vc_runtime_family() -> None:
    spec = _read(PACKAGING_ROOT / "pdf_to_epub_converter.spec")

    assert "VC_RUNTIME_DLL_NAMES" in spec
    assert "_pin_pyside6_vc_runtime_family" in spec
    assert "_is_external_icu_entry" in spec
    assert "icuuc.dll" in spec
    assert "analysis.binaries[:]" in spec
    assert "analysis.datas[:]" in spec


def test_entrypoint_composes_the_queue_facade() -> None:
    """The packaged entry must launch the batch workspace, not the old wizard."""

    app_source = _read(PROJECT_ROOT / "src" / "pdf_to_epub_converter" / "app.py")

    assert "QueueApplicationFacade" in app_source
    assert "QueueDependencies" in app_source
    assert "from .application.facade import" not in app_source
    assert "clear_persisted_projects(repository)" in app_source
    assert "MainWindowController(queue_facade)" in app_source


def test_packaging_files_do_not_embed_this_workspace_path() -> None:
    workspace_path = str(PROJECT_ROOT).casefold()
    owned_files = [
        *PACKAGING_ROOT.rglob("*.py"),
        *PACKAGING_ROOT.rglob("*.ps1"),
        PACKAGING_ROOT / "pdf_to_epub_converter.spec",
        PROJECT_ROOT / "pyproject.toml",
    ]
    for path in owned_files:
        if not path.is_file() or any(
            part in {".venv", ".work", "dist"} for part in path.parts
        ):
            continue
        assert workspace_path not in _read(path).casefold(), path


def test_windows_build_audits_before_zip_creation() -> None:
    build_script = _read(PACKAGING_ROOT / "build_windows.ps1")
    audit_position = build_script.index("audit_bundle.py")
    zip_position = build_script.index("Compress-Archive")
    assert audit_position < zip_position
    assert "packaged_bundle_audit.json" in build_script
    assert "bundleAuditExitCode" in build_script


def test_release_workflow_uses_current_windows_runner() -> None:
    workflow = _read(RELEASE_WORKFLOW)

    assert "runs-on: windows-2025" in workflow
    assert "runs-on: windows-2022" not in workflow
    assert 'python-version: "3.14"' in workflow


def test_release_workflow_triggers_main_push_and_optional_dispatch() -> None:
    workflow = _read(RELEASE_WORKFLOW)
    event_block = workflow.split("\npermissions:", 1)[0]

    assert re.search(r"(?m)^  push:\s*$", event_block)
    assert re.search(r"(?ms)^  push:\s*\n\s+branches:\s*\n\s+- main\s*$", event_block)
    assert "tags:" not in event_block
    assert "  workflow_dispatch:" in event_block

    dispatch_block = event_block.split("  workflow_dispatch:", 1)[1]
    release_tag_block = dispatch_block.split("      release_tag:", 1)[1].split(
        "      release_title:",
        1,
    )[0]
    release_title_block = dispatch_block.split("      release_title:", 1)[1].split(
        "      prerelease:",
        1,
    )[0]
    prerelease_block = dispatch_block.split("      prerelease:", 1)[1]

    assert "required: false" in release_tag_block
    assert 'default: ""' in release_tag_block
    assert "Optional stable semantic version or tag" in release_tag_block
    assert "required: false" in release_title_block
    assert 'default: ""' in release_title_block
    assert "required: false" in prerelease_block
    assert "type: boolean" in prerelease_block


def test_release_workflow_calculates_next_stable_version_from_remote_tags() -> None:
    workflow = _read(RELEASE_WORKFLOW)

    assert "group: windows-release" in workflow
    assert "cancel-in-progress: false" in workflow
    assert (
        "RELEASE_TAG_INPUT: ${{ github.event_name == "
        "'workflow_dispatch' && inputs.release_tag || '' }}"
    ) in workflow
    assert (
        "RELEASE_TITLE_INPUT: ${{ github.event_name == "
        "'workflow_dispatch' && inputs.release_title || '' }}"
    ) in workflow
    assert (
        "RELEASE_PRERELEASE_INPUT: ${{ github.event_name == "
        "'workflow_dispatch' && inputs.prerelease || 'false' }}"
    ) in workflow
    assert "git fetch --tags --force origin" in workflow
    assert "git ls-remote --tags --refs origin" in workflow
    assert "$stableTagPattern = '^v(?<major>" in workflow
    assert "Sort-Object -Property Major, Minor, Patch -Descending" in workflow
    assert "($highestStable.Patch + 1)" in workflow
    assert 'tomllib.load(open("pyproject.toml", "rb"))["project"]["version"]' in workflow
    assert "release_tag must be a stable semantic version" in workflow


def test_release_workflow_publishes_checked_out_asset_after_build() -> None:
    workflow = _read(RELEASE_WORKFLOW)

    assert "contents: write" in workflow
    assert "$remoteTagNames -contains $normalizedTag" in workflow
    assert 'git show-ref --verify --quiet "refs/tags/$normalizedTag"' in workflow
    assert "git tag $normalizedTag" not in workflow
    assert "git push origin" not in workflow
    assert ".\\packaging\\build_windows.ps1" in workflow
    assert "-ForceOutput" in workflow
    assert 'PDF_to_EPUB_Converter_{0}_Windows_x64.zip" -f $env:RELEASE_VERSION' in workflow
    assert "packaged_bundle_audit.json" in workflow
    assert "packaged_smoke_test.json" in workflow
    assert "if: steps.package.outcome == 'success'" in workflow
    assert "SOURCE_SHA: ${{ steps.validate.outputs.source_sha }}" in workflow
    assert '"--target"' in workflow
    assert '"--verify-tag"' not in workflow


def test_audit_accepts_selective_bundle_and_is_deterministic(tmp_path: Path) -> None:
    first_bundle = _make_bundle(tmp_path / "first")
    second_bundle = _make_bundle(tmp_path / "second")
    first_completed, first_report, first_text = _run_audit(
        first_bundle,
        tmp_path / "first-result.json",
    )
    second_completed, second_report, second_text = _run_audit(
        second_bundle,
        tmp_path / "second-result.json",
    )

    assert first_completed.returncode == 0
    assert second_completed.returncode == 0
    assert first_report == second_report
    assert first_text == second_text
    assert first_report["passed"] is True
    assert first_report["missing_requirements"] == []
    assert first_report["prohibited_rule_matches"] == []
    assert str(PROJECT_ROOT).casefold() not in first_text.casefold()


@pytest.mark.parametrize("style_path", STYLE_PLUGIN_PATHS)
def test_audit_accepts_either_compatible_windows_style(
    tmp_path: Path,
    style_path: str,
) -> None:
    bundle = _make_bundle(tmp_path / Path(style_path).stem, (*COMMON_REQUIRED_PATHS, style_path))
    completed, report, _text = _run_audit(
        bundle,
        tmp_path / f"{Path(style_path).stem}-result.json",
    )

    assert completed.returncode == 0
    assert report["required_file_matches"]["plugin_styles_compatible"]
    assert report["missing_requirements"] == []


def test_audit_enforces_required_plugins(tmp_path: Path) -> None:
    missing_plugin = tuple(
        path for path in VALID_REQUIRED_PATHS if not path.endswith("imageformats/qjpeg.dll")
    )
    bundle = _make_bundle(tmp_path / "missing", missing_plugin)
    completed, report, _text = _run_audit(
        bundle,
        tmp_path / "missing-result.json",
    )
    assert completed.returncode == 1
    assert "plugin_imageformats_qjpeg" in report["missing_requirements"]

    missing_style_bundle = _make_bundle(tmp_path / "missing-style", COMMON_REQUIRED_PATHS)
    completed, report, _text = _run_audit(
        missing_style_bundle,
        tmp_path / "missing-style-result.json",
    )
    assert completed.returncode == 1
    assert report["missing_requirements"] == ["plugin_styles_compatible"]


def test_audit_rejects_duplicate_or_nested_vc_runtime(tmp_path: Path) -> None:
    bundle = _make_bundle(tmp_path)
    for relative_path in (
        "_internal/VCRUNTIME140.dll",
        "_internal/PySide6/VCRUNTIME140.dll",
    ):
        runtime = bundle / relative_path
        runtime.parent.mkdir(parents=True, exist_ok=True)
        runtime.write_bytes(b"runtime")

    completed, report, _text = _run_audit(bundle, tmp_path / "runtime-result.json")

    assert completed.returncode == 1
    rules = {match["rule"] for match in report["prohibited_rule_matches"]}
    assert {"duplicate_vc_runtime", "noncanonical_vc_runtime"} <= rules


def test_audit_accepts_canonical_vc_runtime(tmp_path: Path) -> None:
    bundle = _make_bundle(tmp_path)
    runtime = bundle / "_internal/VCRUNTIME140.dll"
    runtime.parent.mkdir(parents=True, exist_ok=True)
    runtime.write_bytes(b"runtime")

    completed, report, _text = _run_audit(bundle, tmp_path / "runtime-result.json")

    assert completed.returncode == 0
    assert report["vc_runtime_matches"]["vcruntime140.dll"] == [
        "_internal/VCRUNTIME140.dll"
    ]


@pytest.mark.parametrize(
    ("case_name", "relative_path"),
    (
        ("webengine", "_internal/PySide6/QtWebEngineCore.pyd"),
        ("qml", "_internal/PySide6/qml/Main.qml"),
        ("family", "_internal/PySide6/QtMultimedia.pyd"),
        ("translations", "_internal/PySide6/translations/qtbase.qm"),
        ("plugin", "_internal/PySide6/plugins/platforms/qminimal.dll"),
        ("external_icu", "_internal/icuuc.dll"),
    ),
)
def test_audit_rejects_prohibited_payloads(
    tmp_path: Path,
    case_name: str,
    relative_path: str,
) -> None:
    bundle = _make_bundle(tmp_path / case_name)
    prohibited_file = bundle / relative_path
    prohibited_file.parent.mkdir(parents=True, exist_ok=True)
    prohibited_file.touch()
    completed, report, _text = _run_audit(
        bundle,
        tmp_path / f"{case_name}-result.json",
    )
    assert completed.returncode == 1
    assert report["prohibited_rule_matches"]


def test_audit_ignores_prohibited_names_under_licenses(tmp_path: Path) -> None:
    bundle = _make_bundle(tmp_path)
    for relative_path in (
        "licenses/QtWebEngineCore.dll",
        "licenses/plugins/platforms/qminimal.dll",
        "licenses/translations/qtbase.qm",
    ):
        license_file = bundle / relative_path
        license_file.parent.mkdir(parents=True, exist_ok=True)
        license_file.write_bytes(b"license")
    completed, report, _text = _run_audit(
        bundle,
        tmp_path / "licenses-result.json",
    )

    assert completed.returncode == 0
    assert report["passed"] is True
    assert report["prohibited_rule_matches"] == []
    assert report["total_size_bytes"] == 3 * len(b"license")


def test_audit_small_ceiling_and_root_spoof_failures(tmp_path: Path) -> None:
    bundle = _make_bundle(tmp_path / "ceiling")
    filler = bundle / "payload.bin"
    filler.write_bytes(b"payload")
    completed, report, _text = _run_audit(
        bundle,
        tmp_path / "ceiling-result.json",
        max_mib="0.000001",
    )
    assert completed.returncode == 1
    assert report["passed"] is False
    assert "size_exceeded" in report["error_ids"]

    spoofed_paths = tuple(
        path.removeprefix("_internal/PySide6/") for path in VALID_REQUIRED_PATHS
    )
    spoofed_bundle = _make_bundle(tmp_path / "spoofed", spoofed_paths)
    completed, report, _text = _run_audit(
        spoofed_bundle,
        tmp_path / "spoofed-result.json",
    )
    assert completed.returncode == 1
    assert "missing_required_file" in report["error_ids"]
    assert len(report["missing_requirements"]) == 12


def test_smoke_hook_is_opt_in() -> None:
    smoke_hook = _read(PACKAGING_ROOT / "runtime_hooks" / "smoke_exit.py")
    assert "PDF_TO_EPUB_CONVERTER_SMOKE_TEST" in smoke_hook
    assert "if os.environ.get(_SMOKE_ENV) != \"1\"" in smoke_hook
    assert "builtins.__import__" in smoke_hook
    assert 'sys.modules.get("PySide6.QtCore")' in smoke_hook
    assert "Do not import PySide6 here" in smoke_hook
    assert "QGuiApplication.platformName" in smoke_hook
    assert "QImage.fromData" in smoke_hook
    assert "QStyleFactory.keys" in smoke_hook
    assert "WindowsVista" in smoke_hook
    assert "QTimer.singleShot" in smoke_hook
    assert "application.quit" in smoke_hook
    assert "_WRAPPED_MARKER" in smoke_hook


def test_license_manifest_is_self_describing_when_collected() -> None:
    manifest_path = PACKAGING_ROOT / "licenses" / "LICENSE_MANIFEST.json"
    if not manifest_path.is_file():
        return
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["format"] == 1
    assert manifest["distributions"]
    for distribution in manifest["distributions"]:
        assert distribution["name"]
        assert distribution["version"]
        assert distribution["files"]
        for file_record in distribution["files"]:
            assert re.fullmatch(r"[0-9a-f]{64}", file_record["sha256"])
            assert file_record["size"] >= 0


def test_source_snapshot_script_rejects_book_artifacts() -> None:
    script = _read(PACKAGING_ROOT / "create_source_snapshot.py")
    assert '".pdf", ".epub"' in script
