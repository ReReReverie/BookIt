# Third-party notices and license inventory

This file is an inventory and a release checklist. It does not replace the
license texts that must accompany a portable distribution. Copy the exact
license/notice files from the final resolved wheels and bundled native
components; do not reconstruct or shorten them from this table.

## Scope

The runtime dependencies declared in `pyproject.toml` are Pillow, PySide6,
pdfplumber, pypdf, and pypdfium2. PyInstaller is a development/build
dependency, but its bootloader is part of a PyInstaller executable and its
license must therefore be handled for the portable build. `pdfminer.six` and
`charset-normalizer` are transitive dependencies of the PDF text path.
`pdfminer.six` also resolves `cryptography`; in the inspected environment that
continues through `cffi` to `pycparser`.

The final license set depends on the exact wheels, PySide6/Qt package split,
Python runtime, PyInstaller hooks, PDFium binary, and platform. Dependency
versions are not locked in the current project, so the version column below is
not a release manifest.

The portable build is a selective PySide6 Core/Gui/Widgets bundle. Its three
functional Qt plugin categories contain six files: the two platform plugins,
one compatible Windows style, and the three image-format plugins. The seven
allowed filenames across version variants are `platforms/qwindows.dll`,
`platforms/qoffscreen.dll`, `styles/qwindowsvistastyle.dll` for older
PySide6 releases, `styles/qmodernwindowsstyle.dll` for PySide6 6.11+, and
`imageformats/qgif.dll`, `qico.dll`, and `qjpeg.dll`. The audit requires
one available compatible style and rejects other Qt module families,
translations, QML/Quick, WebEngine, and unallowlisted plugins. License files
remain included and count toward the hard 400 MiB extracted-bundle ceiling,
even when a license path resembles a prohibited artifact name.

## Inspection snapshot

The following was observed in the available Python 3.14.6 environment on
2026-08-14:

| Distribution | Observed version | Local status / metadata |
| --- | ---: | --- |
| `pdfplumber` | `0.11.10` | `dist-info/licenses/LICENSE.txt`; MIT text |
| `pdfminer.six` | `20260107` | `dist-info/licenses/LICENSE`; MIT-style permission text |
| `pypdfium2` | `5.13.0` | `LICENSES/Apache-2.0.txt`, `LICENSES/BSD-3-Clause.txt`, `LICENSES/CC-BY-4.0.txt`, and Windows `BUILD_LICENSES/` files |
| `pypdf` | `6.15.0` | `dist-info/licenses/LICENSE`; BSD-3-Clause metadata |
| `Pillow` | `12.2.0` | `dist-info/licenses/LICENSE`; `MIT-CMU` license expression |
| `PySide6` | not installed | Community Qt for Python licensing is LGPLv3/GPLv3; commercial Qt packages have separate terms |
| `PySide6-Essentials` | not installed | Installed with PySide6 for essential Qt modules; inspect final wheel |
| `PySide6-Addons` | not installed | Installed with PySide6 for additional Qt modules; inspect final wheel |
| `shiboken6` | not installed | PySide6 binding support package; inspect final wheel |
| `PyInstaller` | not installed | Build dependency; official source identifies GPL-2.0-or-later with a bootloader exception |
| `pyinstaller-hooks-contrib` | not installed | Build-time hooks; inspect the final package because standard hooks and runtime hooks have different headers |
| `altgraph` | not installed | PyInstaller transitive; copy final package license file |
| `pywin32-ctypes` | not installed | Windows PyInstaller transitive; copy final package license file |
| `packaging` | `26.0` | PyInstaller transitive in the build environment; local metadata ships Apache and BSD license files |
| `charset-normalizer` | `3.4.7` | pdfminer.six transitive; MIT license file |
| `cryptography` | `50.0.0` | pdfminer.six transitive; metadata license expression `Apache-2.0 OR BSD-3-Clause`; `dist-info/licenses/LICENSE`, `LICENSE.APACHE`, and `LICENSE.BSD` |
| `cffi` | `2.0.0` | cryptography transitive on CPython; metadata license expression `MIT`; `dist-info/licenses/LICENSE` |
| `pycparser` | `3.0` | cffi transitive on CPython; metadata license expression `BSD-3-Clause`; `dist-info/licenses/LICENSE` |

The observed versions are evidence about one environment only. They must not
be copied into a release notice unless the build uses the same resolved
versions.

## Attribution and source links

| Component | Role in this project | License/notice handling | Project/source |
| --- | --- | --- | --- |
| PySide6, PySide6-Essentials, PySide6-Addons, shiboken6 | Qt desktop UI and Python bindings | Qt for Python community distribution is documented as LGPLv3/GPLv3; commercial distributions have separate terms. Copy the license files and Qt third-party notices shipped by the exact final wheels. | [Qt for Python](https://doc.qt.io/qtforpython-6/), [Qt for Python licensing](https://doc.qt.io/qtforpython-6/licenses.html) |
| pdfplumber | Positioned PDF text/image extraction | MIT. Copy the final distribution's `LICENSE*`/notice files. | [pdfplumber](https://github.com/jsvine/pdfplumber) |
| pdfminer.six | Transitive PDF text parser used by pdfplumber | MIT-style license text in the inspected wheel. Copy the final distribution's license file. | [pdfminer.six](https://github.com/pdfminer/pdfminer.six) |
| pypdfium2 | Python binding and PDF rendering integration | The project documents Apache-2.0/BSD-3-Clause for pypdfium2, CC-BY-4.0 for its documentation/examples, and separate PDFium/dependency notices. Copy all applicable files from the final wheel. | [pypdfium2](https://github.com/pypdfium2-team/pypdfium2) |
| PDFium and `pdfium-binaries` | Native PDF renderer shipped/used by pypdfium2 | The exact PDFium BSD-style notice and every dependency notice bundled with the selected binary are required. | [PDFium](https://pdfium.googlesource.com/pdfium/), [pypdfium2 licensing guidance](https://github.com/pypdfium2-team/pypdfium2#licensing) |
| pypdf | PDF summary, metadata, and page-count reader | BSD-3-Clause. Copy the final distribution's license file. | [pypdf](https://github.com/py-pdf/pypdf) |
| Pillow | PNG encoding, image crops, and thumbnails | `MIT-CMU` is the inspected package license expression. Copy the final distribution's complete license file and notices. | [Pillow](https://github.com/python-pillow/Pillow) |
| cryptography | Cryptographic primitives pulled in by pdfminer.six | The inspected metadata says `Apache-2.0 OR BSD-3-Clause`. Copy all three final `LICENSE*` files and inspect the final wheel for native-component notices. | [cryptography](https://github.com/pyca/cryptography) |
| cffi | CPython foreign-function interface pulled in by cryptography | The inspected metadata says `MIT`. Copy the exact final distribution license file. | [CFFI](https://github.com/python-cffi/cffi) |
| pycparser | C parser pulled in by cffi on CPython | The inspected metadata says `BSD-3-Clause`. Copy the exact final distribution license file. | [pycparser](https://github.com/eliben/pycparser) |
| PyInstaller | Windows executable packaging | GPL-2.0-or-later with the PyInstaller bootloader exception, as identified by the official source. Copy the exact `COPYING`/license files from the final build environment and account for the bootloader in the distribution notice. | [PyInstaller](https://github.com/pyinstaller/pyinstaller) |

## Significant transitive components

### Qt for Python

The `pyside6` wheel is a dependency wrapper. A final installation normally
includes `PySide6`, `PySide6-Essentials`, `PySide6-Addons`, and `shiboken6`.
Both Essentials and Addons contain Qt binaries. Inventory all four
distributions and the Qt license/notice files associated with the binaries;
copying only `PySide6.dist-info` is insufficient.

If a commercial Qt package is selected, replace the community-license
assumptions in this file with the applicable commercial notices and confirm
that the distribution terms permit the intended portable release.

### PDFium dependencies

The inspected Windows `pypdfium2 5.13.0` wheel includes a
`dist-info/licenses/data/windows_x64/BUILD_LICENSES/` directory containing
license files for the PDFium binary and dependencies. The observed names were:

```text
abseil.txt
agg23.txt
fast_float.txt
freetype.txt
icu.txt
lcms.txt
libjpeg_turbo.ijg
libjpeg_turbo.md
libopenjpeg.txt
libpng.txt
libtiff.txt
llvm-libc.txt
pdfium-binaries.txt
pdfium.txt
simdutf.txt
zlib.txt
```

This list is a snapshot, not a promise about another platform or wheel. The
packaging agent must copy every file under the final wheel's matching
`BUILD_LICENSES` directory, including files added or renamed by a later
release. The final native PDFium binary and its source/build provenance must
be recorded with the release artifact.

### PyInstaller build dependencies

The build environment may include `altgraph`, `packaging`, `pywin32-ctypes`,
and `pyinstaller-hooks-contrib`. They are not runtime requirements of the
source package, but their code or hooks may be present in the build process or
executable. Include each final distribution's license/notice files if its
code, hooks, or generated executable content is shipped. In particular,
`pyinstaller-hooks-contrib` uses GPL notices for standard hooks and Apache
notices for runtime hooks; use the exact files in the installed version.

### Cryptography dependency chain

The inspected dependency metadata resolves `pdfminer.six` to
`cryptography 50.0.0`, then cryptography to `cffi 2.0.0` on CPython, and cffi
to `pycparser 3.0`. These versions are observations, not release pins. For the
final build, copy the exact installed files rather than substituting SPDX
labels:

```text
cryptography-<final-version>.dist-info\licenses\LICENSE
cryptography-<final-version>.dist-info\licenses\LICENSE.APACHE
cryptography-<final-version>.dist-info\licenses\LICENSE.BSD
cffi-<final-version>.dist-info\licenses\LICENSE
pycparser-<final-version>.dist-info\licenses\LICENSE
```

Wheel layouts may change. Enumerate the final wheel metadata and copy every
license, notice, and copyright file it identifies. Also inspect any native
libraries actually collected from the final cryptography/cffi wheels and add
their upstream notices when those notices are not already covered by the wheel.

If the build includes the Python runtime or Visual C++ runtime files, add their
official notices to the release inventory as well. They are not resolved by
the Python package table above.

## Required portable-distribution procedure

The checked-in Windows packaging process performs license collection in the
same resolved environment used for the one-folder build. The build script
creates or reuses `packaging/.venv`, installs the packaging extras, records
resolved dependency evidence, and runs `packaging/collect_licenses.py`.
The PyInstaller spec then adds the generated `packaging/licenses` tree to the
portable bundle below `licenses/`.

1. The build script records the resolved graph and versions in
   `packaging/.work`:

   ```powershell
   python -m pip inspect > packaging\.work\pip-inspect.json
   python -m pip list --format=freeze > packaging\.work\requirements-resolved.txt
   ```

2. Enumerate every shipped distribution, including PySide6 split packages,
   pypdfium2, PDFium, cryptography, cffi, pycparser, PyInstaller, and its final
   transitive packages. For each distribution, inspect
   `importlib.metadata.distribution(name).files` and copy every file whose path
   or package data identifies a license, COPYING, NOTICE, or copyright text
   into a distribution-specific subdirectory such as
   `licenses\<distribution-name>\`.

   The checked-in `collect_licenses.py` performs this metadata-driven copy,
   also honors metadata-declared license files, records SHA-256 digests, and
   fails when required distributions or license files are missing. Review its
   generated `packaging/licenses/LICENSE_MANIFEST.json`; the helper below is
   only a manual cross-check and does not replace the Qt/PDFium review:

   ```powershell
   @'
   from importlib import metadata
   from pathlib import Path
   from shutil import copy2

   names = (
       "PySide6", "PySide6-Essentials", "PySide6-Addons", "shiboken6",
       "pdfplumber", "pdfminer.six", "pypdfium2", "pypdf", "Pillow",
       "charset-normalizer", "cryptography", "cffi", "pycparser",
       "PyInstaller", "pyinstaller-hooks-contrib", "altgraph",
       "pywin32-ctypes", "packaging",
   )
   destination = Path("build/licenses")
   destination.mkdir(parents=True, exist_ok=True)
   markers = ("license", "copying", "notice", "copyright")

   for name in names:
       try:
           distribution = metadata.distribution(name)
       except metadata.PackageNotFoundError:
           print(f"not installed: {name}")
           continue
       distribution_root = destination / (distribution.metadata["Name"] or name)
       for file in distribution.files or ():
           relative = Path(str(file))
           if not any(marker in part.casefold() for part in relative.parts):
               continue
           source = Path(distribution.locate_file(file))
           if not source.is_file():
               continue
           target = distribution_root / relative
           target.parent.mkdir(parents=True, exist_ok=True)
           copy2(source, target)
           print(target)
   '@ | python -
   ```

3. Preserve exact file bytes and relative provenance. Do not replace a file
   with a URL or a short SPDX label. Include the Qt/PySide6 license appendix
   and all final `pypdfium2` `BUILD_LICENSES` files, even when they are outside
   a top-level `.dist-info/licenses` directory. Require the exact final
   cryptography, cffi, and pycparser license files listed above as a release
   gate; the observed identifiers alone are insufficient.

4. Confirm that the generated `licenses\` directory and
   `LICENSE_MANIFEST.json` are present in the portable bundle. The checked-in
   spec adds them below `licenses/`; the file names and versions in the release
   appendix must match the actual bundle, not merely the lower bounds in
   `pyproject.toml`.

5. Before release, compare the bundle against
   `packaging/.work/pip-inspect.json` and
   `packaging/.work/requirements-resolved.txt`, then run the bundle audit
   with a 400 MiB ceiling and the isolated Windows smoke test. The audit report
   and smoke report are retained as release diagnostics; the ZIP is created
   only after the audit succeeds.

## Current unresolved release items

- Dependency versions are resolved at build time rather than locked in the
  repository; `requirements-resolved.txt` and `LICENSE_MANIFEST.json` from
  the same build are authoritative for a release.
- The inspection table above is a historical environment snapshot, not a
  release manifest. The build must use the exact files and versions recorded by
  the generated manifest, including the PySide6 split wheels and PyInstaller.
- The selected PDFium wheel may add or rename native-component notices between
  releases. Review every generated `BUILD_LICENSES` file and include any
  Python or Visual C++ runtime notices when those runtimes are bundled.
