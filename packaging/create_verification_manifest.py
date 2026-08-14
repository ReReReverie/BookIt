"""Create delivery evidence for a portable build and source snapshot."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import sys
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path


TRACKED_DISTRIBUTIONS = (
    "pdf-to-epub-converter",
    "Pillow",
    "PySide6",
    "PySide6_Essentials",
    "PySide6_Addons",
    "shiboken6",
    "pdfplumber",
    "pdfminer.six",
    "pypdfium2",
    "pypdf",
    "cryptography",
    "cffi",
    "pycparser",
    "charset-normalizer",
    "PyInstaller",
    "pyinstaller-hooks-contrib",
    "altgraph",
    "pywin32-ctypes",
    "packaging",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file_record(path: Path, relative_to: Path) -> dict[str, object]:
    return {
        "name": path.relative_to(relative_to).as_posix(),
        "size_bytes": path.stat().st_size,
        "sha256": _sha256(path),
    }


def _dependency_versions() -> dict[str, str | None]:
    versions: dict[str, str | None] = {}
    for distribution_name in TRACKED_DISTRIBUTIONS:
        try:
            versions[distribution_name] = metadata.version(distribution_name)
        except metadata.PackageNotFoundError:
            versions[distribution_name] = None
    return versions


def _load_json(path: Path | None) -> object:
    if path is None:
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def create_manifest(
    output_root: Path,
    portable_directory: Path,
    source_snapshot: Path | None,
    smoke_result: Path | None,
    test_results: Path | None,
) -> dict[str, object]:
    """Collect hashes and test evidence without recording machine paths."""

    output_root = output_root.resolve()
    portable_directory = portable_directory.resolve()
    if not portable_directory.is_dir():
        raise FileNotFoundError(f"Portable directory does not exist: {portable_directory}")
    portable_files = [
        _file_record(path, portable_directory)
        for path in sorted(portable_directory.rglob("*"))
        if path.is_file()
    ]
    deliverables: list[dict[str, object]] = [
        {
            "name": portable_directory.name,
            "type": "portable-one-folder-directory",
            "size_bytes": sum(int(item["size_bytes"]) for item in portable_files),
            "files": portable_files,
        }
    ]
    if source_snapshot is not None and source_snapshot.is_file():
        deliverables.append(
            {"type": "source-snapshot-zip", **_file_record(source_snapshot, output_root)}
        )
    portable_zip = portable_directory.with_suffix(".zip")
    if portable_zip.is_file():
        deliverables.append(
            {"type": "portable-one-folder-zip", **_file_record(portable_zip, output_root)}
        )

    return {
        "format": 1,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "application": {
            "name": "pdf-to-epub-converter",
            "version": metadata.version("pdf-to-epub-converter"),
            "python": sys.version,
            "platform": platform.platform(),
            "architecture": platform.machine(),
        },
        "dependencies": _dependency_versions(),
        "deliverables": deliverables,
        "tests": {
            "packaged_smoke_test": _load_json(smoke_result),
            "source_and_static_checks": _load_json(test_results),
        },
        "known_limitations": [
            "The release is a Windows x64 one-folder build produced on the resolved Python environment.",
            "The converter does not perform OCR; scanned pages remain image-based.",
            "The smoke test uses Qt offscreen mode and an opt-in timer hook to exit cleanly.",
            "No source PDF, generated EPUB, Poppler executable, or Poppler library is included.",
            "The selected Qt for Python community license terms and exact bundled texts are under licenses/.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--portable-directory", type=Path, required=True)
    parser.add_argument("--source-snapshot", type=Path)
    parser.add_argument("--smoke-result", type=Path)
    parser.add_argument("--test-results", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    manifest = create_manifest(
        arguments.output_root,
        arguments.portable_directory,
        arguments.source_snapshot,
        arguments.smoke_result,
        arguments.test_results,
    )
    output = arguments.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"created {output.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
