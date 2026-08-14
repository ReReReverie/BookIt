"""Collect exact license and notice files from the resolved build environment.

The output is intentionally distribution-specific and preserves each wheel's
relative path. This avoids replacing license text with a hand-written SPDX
label and retains pypdfium2's nested PDFium BUILD_LICENSES directory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from dataclasses import asdict, dataclass
from importlib import metadata
from pathlib import Path
from typing import Iterable


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DESTINATION = PROJECT_ROOT / "packaging" / "licenses"

REQUIRED_DISTRIBUTIONS = (
    "PySide6",
    "PySide6_Essentials",
    "PySide6_Addons",
    "shiboken6",
    "pdfplumber",
    "pdfminer.six",
    "pypdfium2",
    "pypdf",
    "Pillow",
    "charset-normalizer",
    "cryptography",
    "cffi",
    "pycparser",
    "PyInstaller",
    "pyinstaller-hooks-contrib",
    "altgraph",
    "pywin32-ctypes",
    "packaging",
)

OPTIONAL_DISTRIBUTIONS = ("pypdfium2_raw",)
LICENSE_MARKERS = ("license", "copying", "notice", "copyright")


@dataclass(frozen=True, slots=True)
class CollectedFile:
    """Release evidence for one copied license or notice file."""

    path: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class DistributionRecord:
    """Version and files copied for one installed distribution."""

    name: str
    version: str
    files: tuple[CollectedFile, ...]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _contains_license_marker(relative_path: Path) -> bool:
    return any(
        marker in part.casefold().replace("-", "_")
        for part in relative_path.parts
        for marker in LICENSE_MARKERS
    )


def _metadata_license_files(distribution: metadata.Distribution) -> set[str]:
    """Return metadata-declared license filenames for wheels with no markers."""

    declared_files = distribution.metadata.get_all("License-File") or []
    return {Path(value).as_posix().casefold() for value in declared_files}


def _iter_license_files(distribution: metadata.Distribution) -> Iterable[tuple[Path, Path]]:
    """Yield source and distribution-relative paths selected by metadata markers."""

    declared_files = _metadata_license_files(distribution)
    seen: set[str] = set()
    for package_file in distribution.files or ():
        relative_path = Path(str(package_file))
        normalized_path = relative_path.as_posix().casefold()
        if normalized_path in seen:
            continue
        if not _contains_license_marker(relative_path) and not any(
            normalized_path == declared or normalized_path.endswith(f"/{declared}")
            for declared in declared_files
        ):
            continue
        source = Path(distribution.locate_file(package_file))
        if not source.is_file():
            continue
        seen.add(normalized_path)
        yield source, relative_path


def _copy_distribution_licenses(
    distribution: metadata.Distribution,
    destination: Path,
) -> DistributionRecord:
    distribution_name = distribution.metadata.get("Name") or "unknown-distribution"
    distribution_destination = destination / distribution_name
    copied_files: list[CollectedFile] = []
    for source, relative_path in _iter_license_files(distribution):
        target = distribution_destination / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied_files.append(
            CollectedFile(
                path=(Path(distribution_name) / relative_path).as_posix(),
                size=target.stat().st_size,
                sha256=_sha256(target),
            )
        )
    copied_files.sort(key=lambda item: item.path.casefold())
    return DistributionRecord(
        name=distribution_name,
        version=distribution.version,
        files=tuple(copied_files),
    )


def collect_licenses(destination: Path, *, allow_missing_optional: bool = True) -> list[DistributionRecord]:
    """Collect license files and write a deterministic manifest."""

    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    records: list[DistributionRecord] = []
    missing_required: list[str] = []
    for name in REQUIRED_DISTRIBUTIONS + OPTIONAL_DISTRIBUTIONS:
        try:
            distribution = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            if name in REQUIRED_DISTRIBUTIONS or not allow_missing_optional:
                missing_required.append(name)
            else:
                print(f"optional distribution not installed: {name}")
            continue
        record = _copy_distribution_licenses(distribution, destination)
        if not record.files:
            raise RuntimeError(
                f"No license or notice files were found for {record.name} {record.version}"
            )
        print(f"collected {len(record.files)} files for {record.name} {record.version}")
        records.append(record)

    if missing_required:
        raise RuntimeError(
            "Required distributions are missing from the build environment: "
            + ", ".join(missing_required)
        )

    records.sort(key=lambda item: item.name.casefold())
    manifest = {
        "format": 1,
        "python": sys.version,
        "distributions": [asdict(record) for record in records],
    }
    (destination / "LICENSE_MANIFEST.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return records


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--destination",
        type=Path,
        default=DEFAULT_DESTINATION,
        help="directory that will contain the distribution-specific license bundle",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="remove the destination before collecting; only allowed below this project",
    )
    parser.add_argument(
        "--allow-missing-optional",
        action="store_true",
        default=True,
        help="keep optional pypdfium2_raw absent when the wheel is bundled in pypdfium2",
    )
    return parser.parse_args()


def main() -> int:
    arguments = _parse_args()
    destination = arguments.destination.resolve()
    if not destination.is_relative_to(PROJECT_ROOT):
        raise SystemExit("--destination must be inside the project")
    if arguments.clean and destination.exists():
        shutil.rmtree(destination)
    collect_licenses(destination, allow_missing_optional=arguments.allow_missing_optional)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
