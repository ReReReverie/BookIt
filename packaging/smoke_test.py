"""Launch a portable build in an isolated Windows-like application-data root."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

EXPECTED_DIRECTORIES = (
    Path("PDFToEPUBConverter") / "projects",
    Path("PDFToEPUBConverter") / "cache",
    Path("PDFToEPUBConverter") / "temp",
)
FORBIDDEN_STARTUP_MESSAGES = (
    "dll load failed",
    "could not find the qt platform plugin",
    "no qt platform plugin",
    "modulenotfounderror",
    "pypdfium2 could not be imported",
    "pdfium could not be imported",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _text_output(value: object) -> str:
    """Normalize subprocess output from both completed and timed-out runs."""

    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return "" if value is None else str(value)


def run_smoke_test(
    executable: Path,
    working_directory: Path,
    local_app_data: Path,
    timeout_seconds: float,
) -> dict[str, object]:
    """Run the executable once and return machine-readable evidence."""

    executable = executable.resolve()
    working_directory = working_directory.resolve()
    local_app_data = local_app_data.resolve()
    if not executable.is_file():
        raise FileNotFoundError(f"Portable executable does not exist: {executable}")
    if not working_directory.is_dir():
        raise FileNotFoundError(f"Smoke-test working directory does not exist: {working_directory}")
    if local_app_data.exists() and any(local_app_data.iterdir()):
        raise RuntimeError(f"Smoke-test LOCALAPPDATA must start empty: {local_app_data}")
    local_app_data.mkdir(parents=True, exist_ok=True)

    environment = os.environ.copy()
    environment["LOCALAPPDATA"] = str(local_app_data)
    environment["QT_QPA_PLATFORM"] = "offscreen"
    environment["PDF_TO_EPUB_CONVERTER_SMOKE_TEST"] = "1"
    environment["PDF_TO_EPUB_CONVERTER_SMOKE_TIMEOUT_MS"] = "1800"
    # A packaged executable must not fall back to a developer Python path.
    environment.pop("PYTHONHOME", None)
    environment.pop("PYTHONPATH", None)

    started_at = time.monotonic()
    timed_out = False
    try:
        completed = subprocess.run(
            [str(executable)],
            cwd=working_directory,
            env=environment,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        timed_out = True
        stdout = _text_output(error.stdout)
        stderr = _text_output(error.stderr)
        return_code = None
    else:
        stdout = _text_output(completed.stdout)
        stderr = _text_output(completed.stderr)
        return_code = completed.returncode

    combined_output = f"{stdout}\n{stderr}".casefold()
    expected_paths = [local_app_data / relative_path for relative_path in EXPECTED_DIRECTORIES]
    missing_directories = [str(path) for path in expected_paths if not path.is_dir()]
    startup_errors = [
        message for message in FORBIDDEN_STARTUP_MESSAGES if message in combined_output
    ]
    passed = not timed_out and return_code == 0 and not missing_directories and not startup_errors
    return {
        "passed": passed,
        "executable": executable.name,
        "executable_sha256": _sha256(executable),
        "return_code": return_code,
        "timed_out": timed_out,
        "duration_seconds": round(time.monotonic() - started_at, 3),
        "local_app_data": "<smoke-test-localappdata>",
        "created_directories": [str(path.relative_to(local_app_data)) for path in expected_paths if path.is_dir()],
        "missing_directories": missing_directories,
        "startup_error_patterns": startup_errors,
        "stdout": stdout[-4000:],
        "stderr": stderr[-4000:],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", type=Path, required=True)
    parser.add_argument("--working-directory", type=Path, required=True)
    parser.add_argument("--local-app-data", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--timeout-seconds", type=float, default=12.0)
    arguments = parser.parse_args()
    result_path = arguments.result.resolve()
    try:
        result = run_smoke_test(
            arguments.executable,
            arguments.working_directory,
            arguments.local_app_data,
            arguments.timeout_seconds,
        )
    except Exception as error:  # noqa: BLE001 - emit machine-readable smoke evidence
        result = {"passed": False, "error": str(error)}
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get("passed") is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
