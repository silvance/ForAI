"""Run the PDF importer's tests with the interpreter of a virtual environment.

On Windows that interpreter is a launcher that starts the real one, so the importer's
reading process is then started, stopped and ended through a launcher - which is how an
installed workbench runs it, and not how the test job itself does (it uses the machine's
Python). The environment is given the packages of the interpreter that runs this, by a
path file; nothing is downloaded. Run from ``backend/``.
"""

from __future__ import annotations

import os
import site
import subprocess
import sys
import tempfile
import venv
from pathlib import Path


def main() -> int:
    home = Path(os.environ.get("RUNNER_TEMP") or tempfile.mkdtemp()) / "launcher-check"
    venv.create(home, with_pip=False, clear=True)
    python = home / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    packages = subprocess.run(  # noqa: S603 - the interpreter just made, and fixed words
        [str(python), "-c", "import site; print(site.getsitepackages()[-1])"],
        capture_output=True, text=True, check=True).stdout.strip()
    (Path(packages) / "of-the-test-job.pth").write_text(
        "".join(f"{folder}\n" for folder in site.getsitepackages()), encoding="utf-8")
    said = subprocess.run(  # noqa: S603
        [str(python), "-c", "import sys; print(sys.executable); print(sys._base_executable)"],
        capture_output=True, text=True, check=True).stdout.splitlines()
    print("interpreter of the environment:", said[0])
    print("interpreter it starts:         ", said[1])
    return subprocess.call([str(python), "-m", "pytest",  # noqa: S603
                            "tests/test_importers_pdf.py", "-v",
                            "-p", "no:cacheprovider", "-o", "faulthandler_timeout=180"])


if __name__ == "__main__":
    raise SystemExit(main())
