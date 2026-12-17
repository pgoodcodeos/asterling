"""Verify installed Linux artifacts with GTK, imports, splits, reconciliation, backups, and reports."""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.release_support import extract_source, release_version

CHECK_SCRIPT = ROOT / "scripts/linux_release_checks.py"


def smoke(artifact: Path, *, gui=True) -> None:
    artifact = artifact.resolve(strict=True)
    with TemporaryDirectory(prefix="asterling-linux-smoke-") as directory:
        work = Path(directory)
        env = {key: value for key,
            value in os.environ.items() if key not in {"PYTHONPATH", "PYTHONHOME", "ASTERLING_PYTHON", "ASTERLING_CORE"}
        }
        env.update(XDG_DATA_HOME=str(work / "user data 100%"), XDG_CONFIG_HOME=str(work / "config"),
            XDG_CACHE_HOME=str(work / "cache"), MPLCONFIGDIR=str(work / "matplotlib"), MPLBACKEND="Agg",
            GSK_RENDERER="cairo")
        if artifact.suffix == ".deb":
            prefix = work / "installed/usr"
            subprocess.run(["dpkg-deb", "--extract", str(artifact), str(prefix.parent)], check=True)
            version = subprocess.check_output(["dpkg-deb", "--field", str(artifact), "Version"], text=True).strip()
            executable = prefix / "bin/asterling-finance"
            python = Path("/usr/bin/python3")
            library = prefix / "share/asterling-finance"
            desktop = prefix / "share/applications/org.asterling.Finance.desktop"
            icon = prefix / "share/icons/hicolor/128x128/apps/org.asterling.Finance.png"
        elif artifact.name.endswith(".tar.gz"):
            project = extract_source(artifact, work / "source")
            version = release_version(project)
            subprocess.run(["bash", str(project / "scripts/install-linux.sh")], cwd=work, env=env, check=True,
                timeout=180)
            application = Path(env["XDG_DATA_HOME"]) / "asterling-finance/venv"
            executable = application / "bin/asterling-finance"
            python = application / "bin/python"
            library = Path(
                subprocess.check_output(
                    [str(python), "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], cwd=work,
                    env=env, text=True, timeout=20).strip()
            )
            desktop = Path(env["XDG_DATA_HOME"]) / "applications/org.asterling.Finance.desktop"
            icon = Path(env["XDG_DATA_HOME"]) / "icons/hicolor/128x128/apps/org.asterling.Finance.png"
        else:
            raise ValueError("Choose a .deb or source .tar.gz artifact.")

        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise RuntimeError("The installed application launcher is missing or not executable.")

        if not desktop.is_file() or not icon.is_file():
            raise RuntimeError("Desktop integration is incomplete.")

        if shutil.which("desktop-file-validate"):
            subprocess.run(["desktop-file-validate", str(desktop)], check=True)

        if gui:
            subprocess.run([str(executable), "--smoke-test", str(work / "gui.db")], cwd=work, env=env, check=True,
                timeout=45)
            if not (work / "gui.db").is_file():
                raise RuntimeError("The application did not create its smoke-test database.")

        subprocess.run([str(python), "-I", str(CHECK_SCRIPT), str(library), str(work), version], cwd=work, env=env,
            check=True, timeout=60)

    print(
        f"Verified {artifact.name}: desktop integration, ledger writes, PDF export, charts, "
        "statement import and duplicates, account splits, reconciliation, backup/restore with receipts, "
        "noncash assets and valuations, tracked asset lifecycle and rollforward, personal journal, "
        "equity registers, splits and reclassifications"
        + (", GTK startup." if gui else ".")
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path, help="Debian package or installable source archive")
    parser.add_argument("--no-gui", action="store_true",
        help="Skip GTK startup; test desktop metadata and bookkeeping workflows")
    options = parser.parse_args()
    smoke(options.artifact, gui=not options.no_gui)
