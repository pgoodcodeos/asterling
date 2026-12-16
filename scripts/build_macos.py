"""Build a SwiftUI application bundle with the shared Python worker."""

import argparse
import os
import platform
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.release_support import reserve_output

CORE = ROOT / "core"
CORE_PACKAGE = CORE / "asterling_finance"
BUNDLE_ID = "com.asterling.finance"


def plist(version):
    return {
        "CFBundleExecutable": "ASterling",
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleName": "ASterling Finance",
        "CFBundleDisplayName": "ASterling Finance",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": version,
        "CFBundleVersion": version,
        "CFBundleIconFile": "AppIcon",
        "NSHumanReadableCopyright": "Copyright © 2026 oscoder47",
        "LSMinimumSystemVersion": "15.0",
        "NSHighResolutionCapable": True,
        "CFBundleDocumentTypes": [
            {"CFBundleTypeName": "ASterling Database", "CFBundleTypeRole": "Editor",
                "CFBundleTypeExtensions": ["db", "sqlite", "sqlite3"], "LSHandlerRank": "Alternate"},
            {"CFBundleTypeName": "Financial Statement", "CFBundleTypeRole": "Viewer",
                "CFBundleTypeExtensions": ["qfx", "ofx", "qbo", "csv"], "LSHandlerRank": "Alternate"},
        ],
    }


def build(output: Path, identity: str, dmg: bool, *, unsigned_dmg: bool = False) -> None:
    from asterling_finance import __version__

    architecture = platform.machine()
    bundle = output / "ASterling Finance.app"
    image = output / f"ASterling-Finance-{__version__}-{architecture}.dmg"
    destinations = (bundle, image) if dmg else (bundle,)
    with reserve_output(output, destinations), TemporaryDirectory(prefix=".asterling-build-", dir=output) as temp:
        work = Path(temp)
        staged = work / bundle.name
        contents = staged / "Contents"
        resources = contents / "Resources"
        binaries = contents / "MacOS"
        resources.mkdir(parents=True)
        binaries.mkdir()
        swift = ["swift", "build", "--package-path", str(ROOT / "macos"), "-c", "release"]
        subprocess.run(swift, check=True)
        products = subprocess.check_output([*swift, "--show-bin-path"], text=True).strip()
        shutil.copy2(Path(products) / "ASterling", binaries)
        shutil.copy2(ROOT / "assets/AppIcon.icns", resources)
        shutil.copy2(ROOT / "LICENSE", resources)

        with (contents / "Info.plist").open("wb") as file:
            plistlib.dump(plist(__version__), file)

        worker = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--windowed", "--noupx",
            "--name", "asterling-core", "--paths", str(CORE), "--distpath", str(work / "dist"),
            "--osx-bundle-identifier", "com.asterling.finance.core", "--workpath", str(work / "worker"), "--specpath",
            str(work), "--add-data", f"{CORE_PACKAGE / 'schema.sql'}:asterling_finance", "--add-data",
            f"{CORE_PACKAGE / 'ledger_totals.sql'}:asterling_finance", "--add-data",
            f"{CORE_PACKAGE / 'documents.sql'}:asterling_finance", "--add-data",
            f"{CORE_PACKAGE / 'billing.sql'}:asterling_finance", "--add-data",
            f"{CORE_PACKAGE / 'parties.sql'}:asterling_finance", "--add-data",
            f"{CORE_PACKAGE / 'asset_transactions.sql'}:asterling_finance", "--add-data",
            f"{CORE_PACKAGE / 'tracked_assets.sql'}:asterling_finance", "--add-data",
            f"{CORE_PACKAGE / 'asset_events.sql'}:asterling_finance", "--add-data",
            f"{CORE_PACKAGE / 'manual.md'}:asterling_finance", "--exclude-module", "PySide6", "--exclude-module",
            "PySide2", "--exclude-module", "PyQt6", "--exclude-module", "PyQt5", "--exclude-module", "tkinter",
            "--hidden-import", "matplotlib.backends.backend_agg", "--hidden-import", "matplotlib.backends.backend_pdf",
            "--recursive-copy-metadata", "matplotlib"]
        if identity != "-":
            worker.extend(["--codesign-identity", identity])

        worker.append(str(ROOT / "macos/worker.py"))
        subprocess.run(worker, check=True,
            env={**os.environ, "PYINSTALLER_CONFIG_DIR": str(work / "cache"), "MPLBACKEND": "Agg"})

        helpers = contents / "Helpers"
        helpers.mkdir()
        helper = helpers / "asterling-core.app"
        (work / "dist/asterling-core.app").rename(helper)
        for executable in (binaries / "ASterling", helper / "Contents/MacOS/asterling-core"):
            subprocess.run(["lipo", str(executable), "-verify_arch", architecture], check=True)

        sign = ["codesign", "--force", "--sign", identity]
        timestamp = "--timestamp=none" if identity == "-" else "--timestamp"
        app_sign = [*sign, timestamp]
        if identity != "-":
            app_sign.extend(["--options", "runtime"])

        subprocess.run([*app_sign, str(staged)], check=True)
        subprocess.run(["codesign", "--verify", "--deep", "--strict", str(staged)], check=True)
        if dmg:
            staging = work / "disk-image"
            staging.mkdir()
            subprocess.run(["ditto", str(staged), str(staging / bundle.name)], check=True)
            (staging / "Applications").symlink_to("/Applications")
            staged_image = work / image.name
            subprocess.run(
                ["hdiutil", "create", "-volname", "ASterling Finance", "-fs", "HFS+", "-format", "UDZO", "-srcfolder",
                    str(staging), str(staged_image)],
                check=True,
            )
            if not unsigned_dmg:
                subprocess.run([*sign, timestamp, "--identifier", f"{BUNDLE_ID}.dmg", str(staged_image)], check=True)
                subprocess.run(["codesign", "--verify", "--strict", str(staged_image)], check=True)

            subprocess.run(["hdiutil", "verify", str(staged_image)], check=True)

        staged.rename(bundle)
        if dmg:
            try:
                # A hard link publishes the verified image without replacing an existing file.
                os.link(staged_image, image)
            except BaseException:
                bundle.rename(staged)
                raise

    print(image if dmg else bundle)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument("--identity", default="-", help="Signing identity (default: ad hoc)")
    parser.add_argument("--dmg", action="store_true", help="Also create a drag-to-Applications disk image")
    parser.add_argument("--unsigned-dmg", action="store_true", help="Leave the disk image unsigned (requires --dmg)")
    args = parser.parse_args()
    if args.unsigned_dmg and not args.dmg:
        parser.error("--unsigned-dmg requires --dmg")

    build(args.output.expanduser().resolve(), args.identity, args.dmg, unsigned_dmg=args.unsigned_dmg)


if __name__ == "__main__":
    if sys.platform != "darwin":
        raise SystemExit("The SwiftUI bundle must be built on macOS.")

    sys.path.insert(0, str(CORE))
    main()
