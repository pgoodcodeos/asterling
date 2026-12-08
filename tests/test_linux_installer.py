"""Exercise generated desktop commands through the desktop's real parser."""

import json
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.install_linux_desktop import install_desktop

try:
    from gi.repository import Gio
except ImportError:
    Gio = None

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sys.platform == "linux" and Gio is not None, "Linux and GIO are required to test desktop launchers"
)
class LinuxDesktopInstallerTests(unittest.TestCase):
    def test_desktop_launcher_preserves_special_paths_and_file_arguments(self):
        for name in ("with spaces", '100% "quoted" $money `literal` \\ unicode-é', "line\nbreak"):
            with self.subTest(name=name), TemporaryDirectory(prefix="asterling-desktop-") as directory:
                root = Path(directory)
                application = root / name
                executable = application / "venv/bin/asterling-finance"
                executable.parent.mkdir(parents=True)
                result = root / "launched.json"
                executable.write_text(
                    "#!/usr/bin/python3\nimport json, sys\nfrom pathlib import Path\n"
                    f"result = Path({str(result)!r})\n"
                    "temporary = result.with_suffix('.tmp')\n"
                    "temporary.write_text(json.dumps(sys.argv[1:]))\n"
                    "temporary.replace(result)\n",
                    encoding="utf-8",
                )
                executable.chmod(0o755)
                desktop = install_desktop(application, root, ROOT / "linux/packaging/org.asterling.Finance.desktop")
                if shutil.which("desktop-file-validate"):
                    subprocess.run(["desktop-file-validate", str(desktop)], check=True)

                info = Gio.DesktopAppInfo.new_from_filename(str(desktop))
                files = [root / "statement 100%.csv", root / 'other "account".ofx']
                for path in files:
                    path.touch()

                self.assertTrue(info.launch([Gio.File.new_for_path(str(path)) for path in files], None))
                deadline = time.monotonic() + 5
                while not result.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)

                self.assertTrue(result.exists(), "The desktop entry did not run its executable")
                arguments = json.loads(result.read_text())
                self.assertEqual(arguments, [str(path) for path in files])
