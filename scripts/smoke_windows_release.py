"""Verify and run an extracted Windows release without the development environment."""

import argparse
import hashlib
import os
import subprocess
import sys
import zipfile
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.build_windows import APP, CHECKSUM, archive_name
from scripts.release_support import release_version


def extract_package(output, destination, version):
    archive = output / archive_name(version)
    with archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()

    if (output / CHECKSUM).read_text(encoding="ascii") != f"{digest}  {archive.name}\n":
        raise ValueError(f"Incorrect checksum or filename for {archive.name}")

    with zipfile.ZipFile(archive) as package:
        for member in package.namelist():
            path = PureWindowsPath(member)
            if path.anchor or ".." in path.parts or not path.parts or path.parts[0] != APP or ":" in member:
                raise ValueError(f"Unexpected Windows archive member: {member}")

        package.extractall(destination)

    app = destination / APP
    executable = app / f"{APP}.exe"
    data = app / "_internal"
    core = data / "asterling_finance"
    sql = (ROOT / "core/asterling_finance").glob("*.sql")
    for path in (executable, app / "LICENSE.txt", app / "Python-LICENSE.txt", data / "assets/asterling.png",
            data / "python312.dll", data / "msvcp140.dll", core / "manual.md", *(core / file.name for file in sql)):
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Missing or empty release file: {path.relative_to(app)}")

    return executable


def smoke(output):
    if sys.platform != "win32":
        raise RuntimeError("Run this check on Windows.")

    with TemporaryDirectory(prefix="ASterling test ") as directory:
        work = Path(directory)
        executable = extract_package(output, work / "extracted", release_version(ROOT))
        book = work / "Sample book.db"
        log = book.with_name(book.name + ".smoke.log")
        env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTHON", "VIRTUAL_ENV"))}
        system = Path(env["SYSTEMROOT"])
        env.update(PATH=os.pathsep.join(map(str, (system / "System32", system))), USERPROFILE=str(work),
            MPLCONFIGDIR=str(work / "matplotlib"), ASTERLING_LOG_DIR=str(work / "logs"))
        try:
            subprocess.run([str(executable), "--smoke-test", str(book)], cwd=work, env=env, timeout=120, check=True)
        finally:
            if log.is_file():
                print(log.read_text(encoding="utf-8"))

        if not book.is_file() or not log.is_file():
            raise RuntimeError("The packaged application did not complete its smoke test.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    smoke(parser.parse_args().output)
