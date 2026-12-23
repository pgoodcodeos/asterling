"""Build a self-contained Windows x64 ZIP using the current Python environment."""

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.release_support import release_version, reserve_output

APP = "ASterling Finance"
CHECKSUM = "SHA256SUMS-windows.txt"


def archive_name(version):
    return f"ASterling-Finance-{version}-windows-x86_64.zip"


def runtime_directory():
    # Use the redistributable runtime, not DLLs from the build machine's System32.
    vs = Path(os.environ["ProgramFiles"]) / "Microsoft Visual Studio/2022"
    candidates = vs.glob("*/VC/Redist/MSVC/*/x64/Microsoft.VC143.CRT")
    for folder in [Path(sys.base_prefix), *sorted(candidates, reverse=True)]:
        if (folder / "msvcp140.dll").is_file():
            return folder

    raise FileNotFoundError("Install the Visual Studio 2022 x64 C++ redistributable build files.")


def version_resource(version):
    numbers = (*map(int, version.split(".")), 0)
    if max(numbers) > 65535:
        raise ValueError("Windows version components must fit in 16 bits.")

    return f"""VSVersionInfo(
    ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, OS=0x40004, fileType=1),
    kids=[StringFileInfo([StringTable('040904B0', [
        StringStruct('FileDescription', '{APP}'),
        StringStruct('FileVersion', '{version}'),
        StringStruct('OriginalFilename', '{APP}.exe'),
        StringStruct('ProductName', '{APP}'),
        StringStruct('ProductVersion', '{version}')
    ])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])]
)
"""


def freeze(work, version):
    resource = work / "version.txt"
    resource.write_text(version_resource(version), encoding="utf-8")
    icon = ROOT / "assets/asterling.png"

    # Override PyInstaller's hook for the unrelated third-party "workflow" package.
    (work / "hook-workflow.py").touch()
    command = [sys.executable, "-m", "PyInstaller", "--clean", "--onedir", "--windowed", "--noupx",
        "--additional-hooks-dir", str(work), "--name", APP, "--icon", str(icon), "--version-file", str(resource),
        "--specpath", str(work), "--distpath", str(work / "dist"), "--workpath", str(work / "build"),
        "--paths", str(ROOT / "core"), "--add-data", f"{icon}:assets", "--collect-data", "asterling_finance",
        "--exclude-module", "tkinter", "--hidden-import", "matplotlib.backends.backend_agg",
        "--hidden-import", "matplotlib.backends.backend_pdf", "--recursive-copy-metadata", "matplotlib",
        "--copy-metadata", "wxPython"]
    for runtime in runtime_directory().glob("msvcp140*.dll"):
        command.extend(["--add-binary", f"{runtime}:."])

    subprocess.run([*command, str(ROOT / "windows/app.py")], cwd=work, check=True)
    bundle = work / "dist" / APP
    shutil.copyfile(ROOT / "LICENSE", bundle / "LICENSE.txt")
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", bundle / "Python-LICENSE.txt")
    return bundle


def publish(source, destination):
    # Inherit the output directory's Windows permissions instead of the private build directory's ACL.
    with NamedTemporaryFile(dir=destination.parent, delete=False) as staged:
        path = Path(staged.name)

    try:
        shutil.copyfile(source, path)
        path.rename(destination)
    finally:
        path.unlink(missing_ok=True)


def build(output, tag=None):
    version = release_version(ROOT, tag)
    if sysconfig.get_platform() != "win-amd64" or sys.version_info[:2] != (3, 12):
        raise RuntimeError("Build with 64-bit x86 Python 3.12 on Windows.")

    archive = output / archive_name(version)
    checksum = output / CHECKSUM
    with reserve_output(output, (archive, checksum)), TemporaryDirectory(dir=output) as directory:
        work = Path(directory).resolve()
        bundle = freeze(work, version)
        package = Path(shutil.make_archive(str(work / archive.stem), "zip", bundle.parent, bundle.name))
        with package.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()

        sums = work / CHECKSUM
        sums.write_text(f"{digest}  {archive.name}\n", encoding="ascii", newline="\n")
        publish(package, archive)
        publish(sums, checksum)

    print(archive)
    print(checksum)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist/windows")
    parser.add_argument("--tag")
    args = parser.parse_args()
    build(args.output, args.tag)
