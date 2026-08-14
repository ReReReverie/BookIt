"""Focused checks for the Windows packaging contract."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
PACKAGING_ROOT = PROJECT_ROOT / "packaging"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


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
    assert "package-context launcher" in spec or "launcher" in spec
    assert "COLLECT(" in spec
    assert "console=False" in spec
    assert "runtime_hooks" in spec
    for package_name in ("PySide6", "pypdfium2", "PIL", "pdfplumber", "pdfminer", "pypdf", "cryptography", "cffi"):
        assert f'"{package_name}"' in spec
    assert "Poppler" not in spec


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


def test_smoke_hook_is_opt_in() -> None:
    smoke_hook = _read(PACKAGING_ROOT / "runtime_hooks" / "smoke_exit.py")
    assert "PDF_TO_EPUB_CONVERTER_SMOKE_TEST" in smoke_hook
    assert "QApplication.quit" in smoke_hook or "application.quit" in smoke_hook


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
