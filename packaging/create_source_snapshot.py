"""Create a source snapshot without transient files or input/output books."""

from __future__ import annotations

import argparse
import zipfile
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = PROJECT_ROOT.parent / "outputs" / "pdf_to_epub_converter_source.zip"
EXCLUDED_DIRECTORY_NAMES = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "build",
    "dist",
    "__pycache__",
}


def _is_excluded(path: Path) -> bool:
    relative_parts = path.relative_to(PROJECT_ROOT).parts
    return any(
        part in EXCLUDED_DIRECTORY_NAMES
        or part.startswith(".")
        or part in {".work", "packaging\\.work"}
        for part in relative_parts
    )


def create_snapshot(destination: Path) -> int:
    """Write a reproducible ZIP and return the number of files included."""

    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    included_files: list[Path] = []
    for candidate in sorted(PROJECT_ROOT.rglob("*")):
        if not candidate.is_file() or _is_excluded(candidate):
            continue
        if candidate.suffix.casefold() in {".pdf", ".epub"}:
            raise RuntimeError(f"Refusing to archive book artifact: {candidate}")
        included_files.append(candidate)

    with zipfile.ZipFile(
        destination,
        "w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=9,
    ) as archive:
        for source in included_files:
            archive.write(source, source.relative_to(PROJECT_ROOT).as_posix())
    return len(included_files)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    arguments = parser.parse_args()
    output = arguments.output.resolve()
    if output.is_relative_to(PROJECT_ROOT):
        raise SystemExit("--output must be outside the project tree")
    count = create_snapshot(output)
    print(f"created {output.name} with {count} source files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
