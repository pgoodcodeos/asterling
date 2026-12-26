"""Verify and run the installed and portable Windows releases without the development environment."""

import argparse
import os
import subprocess
import sys
import zipfile
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.build_windows import APP, CHECKSUM, archive_name, installer_name, package_checksums
from scripts.release_support import release_version


def extract_package(output, destination, version):
    installer = output / installer_name(version)
    archive = output / archive_name(version)
    if (output / CHECKSUM).read_text(encoding="ascii") != package_checksums(installer, archive):
        raise ValueError("Incorrect Windows package checksum or filename")

    with zipfile.ZipFile(archive) as package:
        for member in package.namelist():
            path = PureWindowsPath(member)
            if path.anchor or ".." in path.parts or not path.parts or path.parts[0] != APP or ":" in member:
                raise ValueError(f"Unexpected Windows archive member: {member}")

        package.extractall(destination)

    return check_bundle(destination / APP)


def check_bundle(app):
    executable = app / f"{APP}.exe"
    data = app / "_internal"
    core = data / "asterling_finance"
    sql = (ROOT / "core/asterling_finance").glob("*.sql")
    for path in (executable, app / "LICENSE.txt", app / "Python-LICENSE.txt", data / "assets/asterling.png",
            data / "python312.dll", data / "msvcp140.dll", core / "manual.md", *(core / file.name for file in sql)):
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Missing or empty release file: {path.relative_to(app)}")

    return executable


def exercise(executable, work):
    work.mkdir()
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


def installed_version():
    import winreg

    key = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\ASterling.Finance_is1"
    try:
        entry = winreg.OpenKey(winreg.HKEY_CURRENT_USER, key)
    except FileNotFoundError:
        return None

    with entry:
        return winreg.QueryValueEx(entry, "DisplayVersion")[0]


def check_installer(installer, work, version):
    programs = subprocess.check_output(["powershell.exe", "-NoProfile", "-Command",
        "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); [Environment]::GetFolderPath('Programs')"],
        encoding="utf-8").strip()
    if not Path(programs).is_absolute():
        raise RuntimeError("Cannot locate the current user's Start menu.")

    shortcut = Path(programs) / f"{APP}.lnk"
    if installed_version() is not None or shortcut.exists():
        raise RuntimeError("Use a Windows test account without an existing ASterling Finance installation.")

    app = work / "Installed app"
    uninstaller = app / "unins000.exe"
    silent = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]
    try:
        subprocess.run([installer, *silent, f"/DIR={app}"], check=True, timeout=180)
        if installed_version() != version or not shortcut.is_file():
            raise RuntimeError("Missing Start menu shortcut or incorrect installed version.")

        if not uninstaller.is_file():
            raise RuntimeError("Setup did not create an uninstaller.")

        exercise(check_bundle(app), work / "installed test")
    finally:
        if uninstaller.is_file():
            subprocess.run([uninstaller, *silent], check=True, timeout=120)

    leftovers = (shortcut, app / f"{APP}.exe", app / "_internal")
    if installed_version() is not None or any(path.exists() for path in leftovers):
        raise RuntimeError("Windows uninstall did not remove the application.")


def test_downloads(output, version, executable, work):
    exercise(executable, work / "portable test")
    check_installer(output / installer_name(version), work, version)


def smoke(output):
    if sys.platform != "win32":
        raise RuntimeError("Run this check on Windows.")

    version = release_version(ROOT)
    with TemporaryDirectory(prefix="ASterling test ") as directory:
        work = Path(directory)
        executable = extract_package(output, work / "extracted", version)
        test_downloads(output, version, executable, work)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    smoke(parser.parse_args().output)
