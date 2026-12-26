"""Package the verified Windows release for Microsoft Store submission with the Windows SDK."""

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from string import Template
from tempfile import TemporaryDirectory
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.build_windows import APP, publish
from scripts.release_support import release_version, reserve_output
from scripts.smoke_windows_release import check_bundle, exercise, extract_package, test_downloads

IDENTITY_KEYS = ("MSIX_NAME", "MSIX_PUBLISHER", "MSIX_PUBLISHER_DISPLAY_NAME", "MSIX_DISPLAY_NAME")
PREVIEW_IDENTITY = ("ASterling.Finance.Preview", "CN=ASterling Preview", "ASterling Preview", f"{APP} Preview")
LOGOS = {"StoreLogo": 50, "Square44x44Logo": 44, "Square150x150Logo": 150}


def store_identity(env):
    missing = [key for key in IDENTITY_KEYS if not env.get(key, "").strip()]
    if missing:
        raise ValueError(f"Missing Partner Center values for {', '.join(missing)}. For a test build use --preview.")

    return tuple(env[key] for key in IDENTITY_KEYS)


def store_version(version):
    # Offset every major version so 0.x builds are valid and 1.x upgrades remain monotonic.
    major, minor, patch = map(int, version.split("."))
    if major >= 65535 or max(minor, patch) > 65535:
        raise ValueError("Version exceeds Microsoft Store limits.")

    return f"{major + 1}.{minor}.{patch}.0"


def manifest(version, identity):
    name, publisher, publisher_display, display = PREVIEW_IDENTITY if identity is None else identity
    if identity is not None and (name.strip().casefold() == PREVIEW_IDENTITY[0].casefold()
            or publisher.strip().casefold() == PREVIEW_IDENTITY[1].casefold()):
        raise ValueError("A Store submission cannot use the preview package name or publisher.")

    if not re.fullmatch(r"[A-Za-z0-9.-]{3,50}", name) or not re.fullmatch(r"CN=.+", publisher):
        raise ValueError("Provide a valid Partner Center package name and publisher distinguished name.")

    if not publisher_display.strip() or not display.strip():
        raise ValueError("Provide both publisher and app display names.")

    template = Template((ROOT / "windows/AppxManifest.xml").read_text(encoding="utf-8"))
    return template.substitute(name=name, publisher=escape(publisher, {'"': "&quot;"}), version=store_version(version),
        publisher_display=escape(publisher_display), display=escape(display, {'"': "&quot;"}))


def makeappx():
    if tool := shutil.which("MakeAppx.exe"):
        return Path(tool)

    sdk = Path(os.environ["ProgramFiles(x86)"]) / "Windows Kits/10/bin"
    tools = sdk.glob("10.0.*/x64/makeappx.exe")
    try:
        return max(tools, key=lambda path: tuple(map(int, path.parents[1].name.split("."))))
    except ValueError:
        raise FileNotFoundError("Install the Windows 10/11 SDK or add x64 MakeAppx.exe to PATH.") from None


def build(source, output, identity=None, *, check_downloads=False):
    from PIL import Image

    version = release_version(ROOT)
    xml = manifest(version, identity)
    tool = makeappx()
    channel = "preview" if identity is None else "store"
    target = output / f"ASterling-Finance-{version}-windows-x64-{channel}.msix"
    with reserve_output(output, [target]), TemporaryDirectory(dir=output) as directory:
        work = Path(directory).resolve()
        layout = work / "layout"
        executable = extract_package(source, layout, version)
        (layout / "AppxManifest.xml").write_text(xml, encoding="utf-8")
        assets = layout / "Assets"
        assets.mkdir()
        with Image.open(layout / APP / "_internal/assets/asterling.png") as icon:
            for name, size in LOGOS.items():
                icon.resize((size, size), Image.Resampling.LANCZOS).save(assets / f"{name}.png")

        package = work / target.name
        subprocess.run([tool, "pack", "/d", layout, "/p", package, "/o"], check=True)

        # Package the pristine layout before running the portable app from it.
        if check_downloads:
            test_downloads(source, version, executable, work)

        unpacked = work / "unpacked"
        subprocess.run([tool, "unpack", "/p", package, "/d", unpacked, "/o"], check=True)
        exercise(check_bundle(unpacked / APP), work / "MSIX test")
        publish(package, target)

    print(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Directory containing the Windows installer, ZIP and checksums.")
    parser.add_argument("--output", type=Path, default=ROOT / "dist/msix")
    parser.add_argument("--preview", action="store_true", help="Use a test identity unsuitable for Store submission.")
    parser.add_argument("--check-downloads", action="store_true", help="Smoke-test the portable app and installer too.")
    args = parser.parse_args()
    try:
        identity = None if args.preview else store_identity(os.environ)
    except ValueError as error:
        parser.error(str(error))

    build(args.source, args.output, identity, check_downloads=args.check_downloads)
