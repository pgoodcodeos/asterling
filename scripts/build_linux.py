"""Build a native Debian package, installable source archive, and checksums.

Requires Linux, Python 3.12+, setuptools, wheel, and dpkg-deb. Builds run in
temporary directories and never install anything into the host system.
"""

import argparse
import gzip
import hashlib
import os
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.release_support import extract_source, release_version, reserve_output

BUILD_DISTRIBUTIONS = """
import sys
from setuptools import build_meta
build_meta.build_sdist(sys.argv[1])
"""
BUILD_WHEEL = """
import sys
from setuptools import build_meta
build_meta.build_wheel(sys.argv[1])
"""
MAINTAINER = "ASterling Finance contributors <104527169+oscoder47@users.noreply.github.com>"
REQUIRED_DATA = ("schema.sql", "ledger_totals.sql", "asset_transactions.sql", "tracked_assets.sql", "asset_events.sql", "documents.sql", "billing.sql", "parties.sql", "manual.md")


def stage_deb(root: Path, wheel: Path, destination: Path, version: str) -> None:
    library = destination / "usr/share/asterling-finance"
    library.mkdir(parents=True)
    with zipfile.ZipFile(wheel) as package:
        for item in package.infolist():
            path = PurePosixPath(item.filename)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError(f"Unsafe wheel member: {item.filename}")

            if path.parts[0] not in {"asterling_finance", "asterling_gtk"} or item.is_dir():
                continue

            target = library.joinpath(*path.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(package.read(item))
            target.chmod(0o644)

    for name in REQUIRED_DATA:
        if not (library / "asterling_finance" / name).is_file():
            raise ValueError(f"The wheel is missing required application data: {name}")

    if not (library / "asterling_gtk/app.py").is_file():
        raise ValueError("The wheel is missing the GTK application.")

    files = {"linux/packaging/asterling-finance": "usr/bin/asterling-finance",
        "linux/packaging/org.asterling.Finance.desktop": "usr/share/applications/org.asterling.Finance.desktop",
        "assets/asterling.png": "usr/share/icons/hicolor/128x128/apps/org.asterling.Finance.png",
        "linux/packaging/copyright": "usr/share/doc/asterling-finance/copyright",
        "linux/packaging/asterling-finance.rtupdate": "usr/share/python3/runtime.d/asterling-finance.rtupdate"}
    for source, name in files.items():
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / source, target)
        target.chmod(0o755 if name.startswith("usr/bin/") or name.endswith(".rtupdate") else 0o644)

    date = (
        datetime.fromtimestamp(int(os.environ["SOURCE_DATE_EPOCH"]), timezone.utc)
        if "SOURCE_DATE_EPOCH" in os.environ
        else datetime.now(timezone.utc)
    )
    changelog = (
        f"asterling-finance ({version}) unstable; urgency=medium\n\n"
        "  * Package the GTK desktop ledger with native system dependencies.\n\n"
        f" -- {MAINTAINER}  {format_datetime(date)}\n"
    )
    (destination / "usr/share/doc/asterling-finance/changelog.gz").write_bytes(
        gzip.compress(changelog.encode("utf-8"), mtime=0)
    )
    manual = destination / "usr/share/man/man1/asterling-finance.1.gz"
    manual.parent.mkdir(parents=True)
    manual.write_bytes(
        gzip.compress(
            (root / "linux/packaging/asterling-finance.1")
            .read_text(encoding="utf-8")
            .replace("@VERSION@", version)
            .encode("utf-8"),
            mtime=0,
        )
    )
    for path in (manual, destination / "usr/share/doc/asterling-finance/changelog.gz"):
        path.chmod(0o644)

    payload = sorted(path for path in (destination / "usr").rglob("*") if path.is_file())
    installed_size = (sum(path.stat().st_size for path in payload) + 1023) // 1024
    control = destination / "DEBIAN"
    control.mkdir()
    for name in ("postinst", "prerm"):
        shutil.copyfile(root / "linux/packaging" / name, control / name)
        (control / name).chmod(0o755)

    (control / "control").write_text(
        f"Package: asterling-finance\nVersion: {version}\nArchitecture: all\n"
        f"Maintainer: {MAINTAINER}\nSection: utils\nPriority: optional\nInstalled-Size: {installed_size}\n"
        "Depends: python3 (>= 3.10), python3-gi, gir1.2-gtk-4.0 (>= 4.8), "
        "python3-matplotlib (>= 3.6), python3-matplotlib (<< 4)\n"
        "Description: Local finance and small-business bookkeeping\n"
        " Track accounts, import statements, reconcile transactions, and export reports.\n"
        " Books and attachments stay in a local SQLite database.\n",
        encoding="utf-8",
    )
    sums = []
    for path in payload:
        digest = hashlib.md5(path.read_bytes(), usedforsecurity=False).hexdigest()
        sums.append(f"{digest}  {path.relative_to(destination).as_posix()}\n")

    (control / "md5sums").write_text("".join(sums), encoding="utf-8")
    for name in ("control", "md5sums"):
        (control / name).chmod(0o644)

    # TemporaryDirectory is private; package directories must be traversable after installation.
    for directory in destination.rglob("*"):
        if directory.is_dir():
            directory.chmod(0o755)

    destination.chmod(0o755)


def build(output: Path, *, root: Path = ROOT, tag: str | None = None) -> list[Path]:
    version = release_version(root, tag)
    names = (f"asterling-finance_{version}_all.deb", f"ASterling-Finance-{version}-source.tar.gz",
        "SHA256SUMS-linux.txt")
    targets = [output / name for name in names]
    with reserve_output(output, targets), TemporaryDirectory(prefix=".asterling-linux-", dir=output) as directory:
        work = Path(directory)
        snapshot = work / "source"
        snapshot.mkdir()
        for name in ("pyproject.toml", "MANIFEST.in", "README.md", "CONTRIBUTING.md", "LICENSE", "core", "linux",
            "scripts", "tests", "windows", "assets/asterling.png", "assets/asterling-macos-ledger.png"):
            source = root / name
            if source.is_dir():
                shutil.copytree(
                    source,
                    snapshot / name,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "*.egg-info", ".DS_Store", work.name
                    ),
                )
            else:
                (snapshot / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, snapshot / name)

        packages = work / "packages"
        packages.mkdir()
        subprocess.run([sys.executable, "-c", BUILD_DISTRIBUTIONS, str(packages)], cwd=snapshot, check=True)
        (source_archive,) = packages.glob("*.tar.gz")
        unpacked = extract_source(source_archive, work / "unpacked")

        # Build the wheel from the archive, proving it is a complete build input.
        subprocess.run([sys.executable, "-c", BUILD_WHEEL, str(packages)], cwd=unpacked, check=True)
        (wheel,) = packages.glob("*.whl")
        if wheel.name != f"asterling_finance-{version}-py3-none-any.whl":
            raise ValueError(f"Unexpected wheel filename: {wheel.name}")

        deb_root = work / "deb-root"
        stage_deb(unpacked, wheel, deb_root, version)
        deb = work / names[0]
        subprocess.run(["dpkg-deb", "--build", "--root-owner-group", "-Zxz", str(deb_root), str(deb)], check=True)
        staged = [deb, source_archive]
        checksums = work / names[2]
        checksums.write_text(
            "".join(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {name}\n" for path, name in zip(staged, names)),
            encoding="utf-8")
        published = []
        try:
            for source, target in zip([*staged, checksums], targets):
                os.link(source, target)
                published.append(target)
        except BaseException:
            for path in published:
                path.unlink()

            raise

    for path in targets:
        print(path)

    return targets


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist/linux")
    parser.add_argument("--tag", help="Require the Git tag to match both package and application versions")
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("The Debian package must be built on Linux.")

    build(args.output.expanduser().resolve(), tag=args.tag)


if __name__ == "__main__":
    main()
