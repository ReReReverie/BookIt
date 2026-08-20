"""Shared filtering for the three PySide6 module hooks used by the build.

PyInstaller's ``add_qt6_dependencies`` performs the version- and platform-
specific discovery that the application needs.  Its normal result includes
all plugins associated with a module and, for QtCore, all translations.  This
helper applies the release bundle policy to those results while they are still
hook outputs, before the analysis graph recursively processes them.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import PurePosixPath

from PyInstaller.utils.hooks.qt import add_qt6_dependencies

ALLOWED_QT_MODULES = frozenset(
    {
        "pyside6.qtcore",
        "pyside6.qtgui",
        "pyside6.qtwidgets",
    }
)
ALLOWED_PLUGIN_PATHS = frozenset(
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
_PY_SIDE_ROOT = "pyside6"
_PLUGIN_DIRECTORY = "plugins"
_TRANSLATIONS_DIRECTORY = "translations"


def _parts(value: str) -> tuple[str, ...]:
    """Return case-folded POSIX path components for a PyInstaller TOC path."""

    return tuple(
        part.casefold()
        for part in PurePosixPath(value.replace("\\", "/")).parts
        if part not in {"", "."}
    )


def _plugin_relative_path(source: str, destination: str) -> str | None:
    """Return ``category/file`` for PySide6 plugin entries, if applicable."""

    source_name = PurePosixPath(source.replace("\\", "/")).name.casefold()
    for candidate_index, candidate in enumerate((destination, source)):
        candidate_parts = _parts(candidate)
        try:
            root_index = candidate_parts.index(_PY_SIDE_ROOT)
            plugin_index = candidate_parts.index(_PLUGIN_DIRECTORY, root_index + 1)
        except ValueError:
            continue

        relative_parts = candidate_parts[plugin_index + 1 :]
        if relative_parts and candidate_index == 1 and relative_parts[-1] == source_name:
            return "/".join(relative_parts)
        if relative_parts:
            return "/".join((*relative_parts, source_name))
    return None


def _is_pyside_path(destination: str) -> bool:
    return _PY_SIDE_ROOT in _parts(destination)


def _filter_plugin_binaries(
    binaries: Iterable[tuple[str, str]],
) -> list[tuple[str, str]]:
    filtered: list[tuple[str, str]] = []
    for source, destination in binaries:
        plugin_path = _plugin_relative_path(source, destination)
        if plugin_path is not None and plugin_path not in ALLOWED_PLUGIN_PATHS:
            continue
        filtered.append((source, destination))
    return filtered


def _filter_qt_module_binaries(
    binaries: Iterable[tuple[str, str]],
) -> list[tuple[str, str]]:
    """Drop optional PySide6 extension/DLL entries from hook output.

    The Qt hooks can discover additional modules through link-time dependency
    analysis.  Their hidden imports are filtered below, but filtering the TOC
    entries as well protects the bundle when a future PyInstaller release
    starts emitting one of those modules directly from a hook.
    """

    filtered: list[tuple[str, str]] = []
    allowed_dlls = {"qt6core.dll", "qt6gui.dll", "qt6widgets.dll"}
    allowed_extensions = {"qtcore.pyd", "qtgui.pyd", "qtwidgets.pyd"}
    for source, destination in binaries:
        if not (_is_pyside_path(source) or _is_pyside_path(destination)):
            filtered.append((source, destination))
            continue

        source_name = PurePosixPath(source.replace("\\", "/")).name.casefold()
        if source_name.startswith("qt6") and source_name.endswith(".dll"):
            if source_name not in allowed_dlls:
                continue
        elif source_name.startswith("qt") and source_name.endswith(".pyd") and source_name not in allowed_extensions:
            continue
        filtered.append((source, destination))
    return filtered


def _filter_hidden_imports(hiddenimports: Iterable[str]) -> list[str]:
    filtered: list[str] = []
    for module_name in hiddenimports:
        normalized = module_name.casefold()
        if normalized.startswith("pyside6.qt") and normalized not in ALLOWED_QT_MODULES:
            continue
        filtered.append(module_name)
    return filtered


def _filter_translation_data(datas: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    filtered: list[tuple[str, str]] = []
    for source, destination in datas:
        if _TRANSLATIONS_DIRECTORY in _parts(destination):
            continue
        if _TRANSLATIONS_DIRECTORY in _parts(source):
            continue
        filtered.append((source, destination))
    return filtered


def filter_results(
    hiddenimports: Iterable[str],
    binaries: Iterable[tuple[str, str]],
    datas: Iterable[tuple[str, str]],
) -> tuple[list[str], list[tuple[str, str]], list[tuple[str, str]]]:
    """Apply the policy to one ``add_qt6_dependencies`` result."""

    binaries = _filter_plugin_binaries(binaries)
    binaries = _filter_qt_module_binaries(binaries)
    hiddenimports = _filter_hidden_imports(hiddenimports)
    datas = _filter_translation_data(datas)
    return (
        sorted(set(hiddenimports), key=str.casefold),
        sorted(set(binaries), key=lambda item: (item[1].casefold(), item[0].casefold())),
        sorted(set(datas), key=lambda item: (item[1].casefold(), item[0].casefold())),
    )


def collect(hook_file: str) -> tuple[list[str], list[tuple[str, str]], list[tuple[str, str]]]:
    """Collect one Qt module using PyInstaller's helper, then apply policy."""

    return filter_results(*add_qt6_dependencies(hook_file))
