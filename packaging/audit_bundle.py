"""Audit the extracted Windows one-folder bundle.

The audit intentionally operates on the copied directory rather than the ZIP
archive.  It checks the selective PySide6 contract and reports only relative
POSIX paths so that the resulting diagnostic is reproducible across machines.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path, PurePosixPath
from typing import Final

MIB_BYTES: Final = 1024 * 1024
PREFERRED_MIN_MIB: Final = 350.0
PREFERRED_MAX_MIB: Final = 380.0
AUDIT_FORMAT: Final = 1

ALLOWED_PLUGIN_PATHS: Final = frozenset(
    {
        "platforms/qwindows.dll",
        "platforms/qoffscreen.dll",
        "styles/qwindowsvistastyle.dll",
        "styles/qmodernwindowsstyle.dll",
        "imageformats/qgif.dll",
        "imageformats/qico.dll",
        "imageformats/qjpeg.dll",
    }
)
ALLOWED_QT_PYTHON_MODULES: Final = frozenset(
    {"qtcore.pyd", "qtgui.pyd", "qtwidgets.pyd"}
)
ALLOWED_QT_LIBRARIES: Final = frozenset(
    {"qt6core.dll", "qt6gui.dll", "qt6widgets.dll"}
)
VC_RUNTIME_DLL_NAMES: Final = frozenset(
    {
        "concrt140.dll",
        "msvcp140.dll",
        "msvcp140_1.dll",
        "msvcp140_2.dll",
        "msvcp140_codecvt_ids.dll",
        "vcamp140.dll",
        "vccorlib140.dll",
        "vcomp140.dll",
        "vcruntime140.dll",
        "vcruntime140_1.dll",
    }
)

REQUIRED_FILES: Final = (
    ("pyside6_qtcore", "qtcore.pyd"),
    ("pyside6_qtgui", "qtgui.pyd"),
    ("pyside6_qtwidgets", "qtwidgets.pyd"),
    ("qt6_core", "qt6core.dll"),
    ("qt6_gui", "qt6gui.dll"),
    ("qt6_widgets", "qt6widgets.dll"),
    ("plugin_platforms_qwindows", "platforms/qwindows.dll"),
    ("plugin_platforms_qoffscreen", "platforms/qoffscreen.dll"),
    ("plugin_imageformats_qgif", "imageformats/qgif.dll"),
    ("plugin_imageformats_qico", "imageformats/qico.dll"),
    ("plugin_imageformats_qjpeg", "imageformats/qjpeg.dll"),
)
REQUIRED_PLUGIN_ALTERNATIVES: Final = (
    (
        "plugin_styles_compatible",
        (
            "styles/qwindowsvistastyle.dll",
            "styles/qmodernwindowsstyle.dll",
        ),
    ),
)

_FAMILY_MARKERS: Final = (
    ("prohibited_webengine_or_webchannel", ("webengine", "webchannel")),
    ("prohibited_qml_or_quick", ("qtqml", "qtquick", "qml", "quick")),
    ("prohibited_qt3d", ("qt3d", "quick3d")),
    (
        "prohibited_charts_graphs_datavisualization",
        ("qtcharts", "qtgraphs", "qtdatavisualization"),
    ),
    ("prohibited_multimedia_or_spatialaudio", ("qtmultimedia", "qtspatialaudio")),
    ("prohibited_qtpdf", ("qtpdf",)),
    ("prohibited_designer_or_uitools", ("qtdesigner", "qtuitools")),
    ("prohibited_help", ("qthelp",)),
)
_WEBENGINE_HELPER_NAMES: Final = frozenset(
    {
        "icudtl.dat",
        "natives_blob.bin",
        "snapshot_blob.bin",
        "v8_context_snapshot.bin",
        "qtwebengine_resources.pak",
        "qtwebengine_resources_100p.pak",
        "qtwebengine_resources_200p.pak",
        "qtwebengine_devtools_resources.pak",
    }
)
_EXECUTABLE_STEMS: Final = frozenset({"assistant", "designer"})


def _normal_parts(value: str | Path) -> tuple[str, ...]:
    """Return case-folded POSIX components for a relative path."""

    normalized = str(value).replace("\\", "/")
    return tuple(
        part.casefold()
        for part in PurePosixPath(normalized).parts
        if part not in {"", "."}
    )


def _is_license_path(parts: Sequence[str]) -> bool:
    """Return whether a path is beneath a directory named ``licenses``."""

    return "licenses" in parts


def _pyside6_index(parts: Sequence[str]) -> int | None:
    for index, part in enumerate(parts):
        if part == "pyside6":
            return index
    return None


def _plugin_key(parts: Sequence[str]) -> str | None:
    """Return ``category/file`` for a direct file beneath a Qt plugin folder."""

    root_index = _pyside6_index(parts)
    if root_index is None:
        return None
    for plugin_index in range(root_index + 1, len(parts)):
        if parts[plugin_index] != "plugins":
            continue
        if plugin_index + 3 != len(parts):
            return None
        return f"{parts[plugin_index + 1]}/{parts[plugin_index + 2]}"
    return None


def _plugin_directory_present(parts: Sequence[str]) -> bool:
    root_index = _pyside6_index(parts)
    return root_index is not None and "plugins" in parts[root_index + 1 :]


def _matches_required(parts: Sequence[str], expected: str) -> bool:
    if _is_license_path(parts):
        return False
    if "/" in expected:
        return _plugin_key(parts) == expected
    return _pyside6_index(parts) is not None and bool(parts) and parts[-1] == expected


def _scan_files(bundle: Path) -> tuple[list[tuple[str, int]], list[str]]:
    """Return sorted relative files and stable scan error identifiers."""

    files: list[tuple[str, int]] = []
    errors: list[str] = []
    try:
        candidates = sorted(
            bundle.rglob("*"),
            key=lambda candidate: candidate.relative_to(bundle).as_posix().casefold(),
        )
    except OSError:
        return [], ["bundle_scan_failed"]

    for candidate in candidates:
        try:
            if not candidate.is_file():
                continue
            relative_path = candidate.relative_to(bundle).as_posix()
            files.append((relative_path, candidate.stat().st_size))
        except (OSError, ValueError):
            errors.append("unreadable_bundle_file")
    return files, sorted(set(errors))


def _pyside_size(files: Iterable[tuple[str, int]]) -> int:
    total = 0
    for relative_path, size in files:
        parts = _normal_parts(relative_path)
        if _is_license_path(parts):
            continue
        if _pyside6_index(parts) is not None:
            total += size
    return total


def _vc_runtime_matches(files: Iterable[tuple[str, int]]) -> dict[str, list[str]]:
    """Return runtime DLL locations, excluding license documentation."""

    matches = {name: [] for name in sorted(VC_RUNTIME_DLL_NAMES)}
    for relative_path, _size in files:
        parts = _normal_parts(relative_path)
        if _is_license_path(parts) or not parts:
            continue
        file_name = parts[-1]
        if file_name in VC_RUNTIME_DLL_NAMES:
            matches[file_name].append(relative_path)
    for paths in matches.values():
        paths.sort(key=str.casefold)
    return matches


def _required_matches(
    files: Iterable[tuple[str, int]],
) -> tuple[dict[str, list[str]], list[str]]:
    matches = {identifier: [] for identifier, _expected in REQUIRED_FILES}
    matches.update(
        {identifier: [] for identifier, _alternatives in REQUIRED_PLUGIN_ALTERNATIVES}
    )
    for relative_path, _size in files:
        parts = _normal_parts(relative_path)
        for identifier, expected in REQUIRED_FILES:
            if _matches_required(parts, expected):
                matches[identifier].append(relative_path)
        for identifier, alternatives in REQUIRED_PLUGIN_ALTERNATIVES:
            if any(_matches_required(parts, expected) for expected in alternatives):
                matches[identifier].append(relative_path)

    for paths in matches.values():
        paths[:] = sorted(set(paths), key=str.casefold)
    missing = [identifier for identifier, _expected in REQUIRED_FILES if not matches[identifier]]
    missing.extend(
        identifier
        for identifier, _alternatives in REQUIRED_PLUGIN_ALTERNATIVES
        if not matches[identifier]
    )
    return matches, missing


def _prohibited_matches(files: Iterable[tuple[str, int]]) -> list[dict[str, str]]:
    """Return stable rule/path records for every prohibited payload match."""

    records: set[tuple[str, str]] = set()
    files = list(files)
    for relative_path, _size in files:
        parts = _normal_parts(relative_path)
        if _is_license_path(parts):
            continue

        plugin_key = _plugin_key(parts)
        if _plugin_directory_present(parts) and plugin_key not in ALLOWED_PLUGIN_PATHS:
            records.add(("unexpected_qt_plugin", relative_path))

        file_name = parts[-1] if parts else ""
        if file_name.startswith("icu") and file_name.endswith(".dll"):
            records.add(("prohibited_external_icu", relative_path))
        pyside6_path = _pyside6_index(parts) is not None
        if pyside6_path and (
            file_name.startswith("qt")
            and file_name.endswith(".pyd")
            and file_name not in ALLOWED_QT_PYTHON_MODULES
        ):
            records.add(("unexpected_qt_python_module", relative_path))
        if pyside6_path and (
            file_name.startswith("qt6")
            and file_name.endswith(".dll")
            and file_name not in ALLOWED_QT_LIBRARIES
        ):
            records.add(("unexpected_qt_library", relative_path))

        path_text = "/".join(parts)
        if "qml" in parts or "quick" in parts:
            records.add(("prohibited_qml_or_quick_tree", relative_path))
        if "translations" in parts:
            records.add(("prohibited_qt_translation_tree", relative_path))

        for rule, markers in _FAMILY_MARKERS:
            if any(marker in path_text for marker in markers):
                records.add((rule, relative_path))

        if (
            file_name in _WEBENGINE_HELPER_NAMES
            or ("locales" in parts and "webengine" in path_text)
            or ("resources" in parts and "webengine" in path_text)
        ):
            records.add(("prohibited_webengine_payload", relative_path))

        stem = PurePosixPath(file_name).stem.casefold()
        if stem in _EXECUTABLE_STEMS and file_name.endswith(".exe"):
            records.add(("prohibited_designer_or_assistant_executable", relative_path))

    for file_name, matches in _vc_runtime_matches(files).items():
        if len(matches) > 1:
            records.update(("duplicate_vc_runtime", path) for path in matches)
        for relative_path in matches:
            if _normal_parts(relative_path) != ("_internal", file_name):
                records.add(("noncanonical_vc_runtime", relative_path))

    return [
        {"rule": rule, "path": relative_path}
        for rule, relative_path in sorted(records, key=lambda item: (item[0], item[1].casefold()))
    ]


def _safe_bundle_name(bundle: Path) -> str:
    name = bundle.name
    return name if name else "bundle"


def _max_size_bytes(max_size_mib: float) -> int:
    """Convert a finite MiB ceiling without overflowing on large floats."""

    if not math.isfinite(max_size_mib) or max_size_mib <= 0:
        return 0
    whole_mib = math.floor(max_size_mib)
    fractional_mib = max_size_mib - whole_mib
    return whole_mib * MIB_BYTES + math.floor(fractional_mib * MIB_BYTES)


def audit_bundle(bundle: Path, max_size_mib: float) -> dict[str, object]:
    """Audit ``bundle`` and return a deterministic JSON-compatible report."""

    bundle = Path(bundle)
    error_ids: list[str] = []
    if not math.isfinite(max_size_mib) or max_size_mib <= 0:
        error_ids.append("invalid_max_size_mib")

    if not bundle.exists():
        error_ids.append("bundle_not_found")
        files: list[tuple[str, int]] = []
        scan_errors: list[str] = []
    elif not bundle.is_dir():
        error_ids.append("bundle_not_directory")
        files = []
        scan_errors = []
    else:
        files, scan_errors = _scan_files(bundle)
        error_ids.extend(scan_errors)

    total_size_bytes = sum(size for _path, size in files)
    pyside6_size_bytes = _pyside_size(files)
    total_size_mib = total_size_bytes / MIB_BYTES
    pyside6_size_mib = pyside6_size_bytes / MIB_BYTES
    max_size_bytes = _max_size_bytes(max_size_mib)
    within_limit = total_size_bytes <= max_size_bytes
    if not within_limit:
        error_ids.append("size_exceeded")

    required_matches, missing_requirements = _required_matches(files)
    if missing_requirements:
        error_ids.append("missing_required_file")

    prohibited_rule_matches = _prohibited_matches(files)
    if prohibited_rule_matches:
        error_ids.extend(match["rule"] for match in prohibited_rule_matches)

    error_ids = sorted(set(error_ids))
    passed = not error_ids
    preferred_range = PREFERRED_MIN_MIB <= total_size_mib <= PREFERRED_MAX_MIB
    report: dict[str, object] = {
        "format": AUDIT_FORMAT,
        "schema": "selective-pyside6-bundle-audit/v1",
        "passed": passed,
        "bundle": _safe_bundle_name(bundle),
        "bundle_name": _safe_bundle_name(bundle),
        "total_size_bytes": total_size_bytes,
        "total_size_mib": round(total_size_mib, 6),
        "pyside6_size_bytes": pyside6_size_bytes,
        "pyside6_size_mib": round(pyside6_size_mib, 6),
        "max_size_bytes": max_size_bytes,
        "max_size_mib": max_size_mib,
        "size": {
            "total_bytes": total_size_bytes,
            "total_mib": round(total_size_mib, 6),
            "pyside6_bytes": pyside6_size_bytes,
            "pyside6_mib": round(pyside6_size_mib, 6),
        },
        "configured_ceiling": {
            "max_size_mib": max_size_mib,
            "max_size_bytes": max_size_bytes,
            "within_limit": within_limit,
            "exceeded": not within_limit,
            "exact_limit_passes": True,
        },
        "threshold_status": {
            "preferred_min_mib": PREFERRED_MIN_MIB,
            "preferred_max_mib": PREFERRED_MAX_MIB,
            "within_preferred_range": preferred_range,
            "preferred_range_is_informational": True,
        },
        "required_files": {
            "matches": required_matches,
            "missing": missing_requirements,
        },
        "required_file_matches": required_matches,
        "vc_runtime_matches": _vc_runtime_matches(files),
        "missing_requirements": missing_requirements,
        "prohibited_rule_matches": prohibited_rule_matches,
        "prohibited": prohibited_rule_matches,
        "error_ids": error_ids,
        "errors": error_ids,
    }
    return report


def _positive_finite_mib(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a finite positive number") from error
    if not math.isfinite(parsed) or parsed <= 0:
        raise argparse.ArgumentTypeError("must be a finite positive number")
    return parsed


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True, type=Path, help="extracted one-folder bundle directory")
    parser.add_argument("--result", required=True, type=Path, help="JSON report destination")
    parser.add_argument(
        "--max-size-mib",
        required=True,
        type=_positive_finite_mib,
        help="hard extracted-bundle ceiling in MiB",
    )
    return parser.parse_args(argv)


def _write_report(path: Path, report: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parse_args(argv)
    report = audit_bundle(arguments.bundle, arguments.max_size_mib)
    try:
        _write_report(arguments.result, report)
    except OSError as error:
        print(f"Could not write audit result: {error}", file=sys.stderr)
        return 1
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
