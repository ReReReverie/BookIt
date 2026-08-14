"""One-folder PyInstaller build for the live PDF-to-EPUB application.

The spec deliberately resolves project paths from SPECPATH only while building.
The resulting executable uses PyInstaller's bundled modules and data, not a
Codex/workspace path. ``collect_all`` is used for packages with dynamic data
or native libraries so Qt plugins, PDFium, Pillow, and cryptography are not
silently omitted by static import analysis.
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_dynamic_libs


project_root = Path(SPECPATH).resolve().parent
source_root = project_root / "src"
entry_point = source_root / "pdf_to_epub_converter" / "app.py"
launcher = Path(SPECPATH).resolve() / "launcher.py"
bundle_root = Path(SPECPATH).resolve() / "bundle"
license_root = Path(SPECPATH).resolve() / "licenses"
runtime_hook = Path(SPECPATH).resolve() / "runtime_hooks" / "smoke_exit.py"

if not entry_point.is_file():
    raise FileNotFoundError(f"The live application entry point is missing: {entry_point}")
if not launcher.is_file():
    raise FileNotFoundError(f"The package-context launcher is missing: {launcher}")
if not runtime_hook.is_file():
    raise FileNotFoundError(f"The packaging runtime hook is missing: {runtime_hook}")
if not license_root.is_dir():
    raise FileNotFoundError(
        f"The exact license bundle is missing: {license_root}. "
        "Run packaging\\collect_licenses.py in the resolved build environment."
    )


def _append_unique(target: list[tuple[str, str]], values: list[tuple[str, str]]) -> None:
    """Add PyInstaller entries once because package hooks may overlap."""

    for value in values:
        if value not in target:
            target.append(value)


def _append_unique_names(target: list[str], values: list[str]) -> None:
    """Add hidden imports once while preserving deterministic hook order."""

    for value in values:
        if value not in target:
            target.append(value)


datas: list[tuple[str, str]] = []
binaries: list[tuple[str, str]] = []
hidden_imports: list[str] = []

# These packages contain Qt plugins, PDFium/Pillow native libraries, parser
# modules, or cryptography backends that are not all visible from app.py.
collected_packages = (
    "shiboken6",
    "pypdfium2",
    "pypdfium2_raw",
    "PIL",
    "pdfplumber",
    "pdfminer",
    "pypdf",
    "cryptography",
    "cffi",
    "pycparser",
)
# The official PySide6 hooks collect the Qt plugin tree and native Qt DLLs.
# Keep only the three Qt modules imported by the live UI as hidden imports;
# collecting every optional Qt binding adds minutes without improving this
# application's runtime coverage.
_append_unique(datas, collect_data_files("PySide6", include_py_files=False))
_append_unique(binaries, collect_dynamic_libs("PySide6"))
_append_unique_names(
    hidden_imports,
    ["PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets"],
)
for package_name in collected_packages:
    try:
        package_datas, package_binaries, package_hidden_imports = collect_all(package_name)
    except Exception as error:
        raise RuntimeError(f"Could not collect required package {package_name}") from error
    _append_unique(datas, package_datas)
    _append_unique(binaries, package_binaries)
    _append_unique_names(hidden_imports, package_hidden_imports)

# collect_all normally includes these files. The explicit dynamic-library
# collection is retained because pypdfium2 has used both package-data and
# native-library layouts across releases.
for package_name in ("pypdfium2", "pypdfium2_raw", "PIL", "cryptography", "cffi"):
    try:
        _append_unique(binaries, collect_dynamic_libs(package_name))
    except Exception as error:
        raise RuntimeError(f"Could not collect native libraries for {package_name}") from error

for file_path in sorted(bundle_root.glob("*")):
    if file_path.is_file():
        datas.append((str(file_path), "."))
for file_path in sorted(license_root.rglob("*")):
    if file_path.is_file():
        destination = Path("licenses") / file_path.relative_to(license_root)
        datas.append((str(file_path), destination.parent.as_posix()))

analysis = Analysis(
    [str(launcher)],
    pathex=[str(source_root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(runtime_hook)],
    excludes=["tkinter"],
    noarchive=False,
)
pyz = PYZ(analysis.pure)
executable = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="PDF_to_EPUB_Converter",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)
portable_directory = COLLECT(
    executable,
    analysis.binaries,
    analysis.datas,
    analysis.zipfiles,
    name="PDF_to_EPUB_Converter",
)
