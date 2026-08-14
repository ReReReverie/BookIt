"""Package-context launcher for the PyInstaller executable.

PyInstaller executes a script file as ``__main__``. Calling the live module
through this small owned launcher preserves ``pdf_to_epub_converter`` as a
package so its relative imports behave exactly as they do from source.
"""

from __future__ import annotations

from pdf_to_epub_converter.app import main


if __name__ == "__main__":
    raise SystemExit(main())
