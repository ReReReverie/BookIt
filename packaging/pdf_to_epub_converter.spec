"""One-folder PyInstaller build for the live PDF-to-EPUB application.

The spec deliberately resolves project paths from ``SPECPATH`` only while
building.  PySide6 is collected through the custom hooks in
``packaging/pyinstaller_hooks``.  Those hooks retain PyInstaller's dependency
analysis for the three Qt modules used by the application while filtering the
Qt plugin and translation payload before it reaches the analysis graph.
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_dynamic_libs

project_root = Path(SPECPATH).resolve().parent
source_root = project_root / "src"
entry_point = source_root / "pdf_to_epub_converter" / "app.py"
application_icon_png = source_root / "pdf_to_epub_converter" / "assets" / "app_icon.png"
executable_icon = Path(SPECPATH).resolve() / "app_icon.ico"
launcher = Path(SPECPATH).resolve() / "launcher.py"
bundle_root = Path(SPECPATH).resolve() / "bundle"
license_root = Path(SPECPATH).resolve() / "licenses"
runtime_hook = Path(SPECPATH).resolve() / "runtime_hooks" / "smoke_exit.py"
hooks_root = Path(SPECPATH).resolve() / "pyinstaller_hooks"

if not entry_point.is_file():
    raise FileNotFoundError(f"The live application entry point is missing: {entry_point}")
if not application_icon_png.is_file():
    raise FileNotFoundError(f"The application icon is missing: {application_icon_png}")
if not executable_icon.is_file():
    raise FileNotFoundError(f"The Windows executable icon is missing: {executable_icon}")
if not launcher.is_file():
    raise FileNotFoundError(f"The package-context launcher is missing: {launcher}")
if not runtime_hook.is_file():
    raise FileNotFoundError(f"The packaging runtime hook is missing: {runtime_hook}")
if not hooks_root.is_dir():
    raise FileNotFoundError(f"The selective PySide6 hook directory is missing: {hooks_root}")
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

datas.append((str(application_icon_png), "pdf_to_epub_converter/assets"))

PYSIDE6_DISTRIBUTION = "PySide6"
SELECTIVE_QT_MODULES = (
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
)
SELECTIVE_QT_PLUGINS = (
    "platforms/qwindows.dll",
    "platforms/qoffscreen.dll",
    # Qt 6.11 uses qmodernwindowsstyle; older Qt releases use the Vista name.
    "styles/qwindowsvistastyle.dll",
    "styles/qmodernwindowsstyle.dll",
    "imageformats/qgif.dll",
    "imageformats/qico.dll",
    "imageformats/qjpeg.dll",
)

# The application does not use these optional Qt families.  The custom hooks
# also filter hook-derived PySide6 Qt imports, while this list prevents a
# future static import from silently widening the bundle.
OPTIONAL_QT_EXCLUDES = (
    "PySide6.QtAxContainer",
    "PySide6.QtBluetooth",
    "PySide6.QtConcurrent",
    "PySide6.QtDBus",
    "PySide6.QtHttpServer",
    "PySide6.QtLocation",
    "PySide6.QtNetwork",
    "PySide6.QtNetworkAuth",
    "PySide6.QtNfc",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtPositioning",
    "PySide6.QtPrintSupport",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtSensors",
    "PySide6.QtSerialBus",
    "PySide6.QtSerialPort",
    "PySide6.QtSql",
    "PySide6.QtStateMachine",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
    "PySide6.QtTest",
    "PySide6.QtTextToSpeech",
    "PySide6.QtWebSockets",
    "PySide6.QtXml",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebChannel",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuick3D",
    "PySide6.QtQuickControls2",
    "PySide6.QtQuickWidgets",
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DExtras",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DRender",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtGraphs",
    "PySide6.QtGraphsWidgets",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtSpatialAudio",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtDesigner",
    "PySide6.QtUiTools",
    "PySide6.QtHelp",
)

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
# Do not collect PySide6 as a package.  Its custom module hooks invoke
# ``add_qt6_dependencies`` and retain only the audited plugin slots above;
# the two Windows style names are compatibility alternatives for one slot.
# The top-level PySide6 hook still contributes Shiboken and Qt graphics/ICU
# prerequisites; these are distinct from the optional Qt module payload.
_append_unique_names(hidden_imports, list(SELECTIVE_QT_MODULES))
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
    hookspath=[str(hooks_root)],
    hooksconfig={},
    runtime_hooks=[str(runtime_hook)],
    excludes=["tkinter", *OPTIONAL_QT_EXCLUDES],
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
    icon=str(executable_icon),
)
portable_directory = COLLECT(
    executable,
    analysis.binaries,
    analysis.datas,
    analysis.zipfiles,
    name="PDF_to_EPUB_Converter",
)
