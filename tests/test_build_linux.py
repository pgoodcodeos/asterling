"""Release checks cover the artifacts users install, including the rebuilt source."""

import hashlib
import importlib.util
import os
import shutil
import subprocess
import sys
import tarfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.build_linux import ROOT, build
from scripts.release_support import extract_source, release_version


@unittest.skipUnless(
    sys.platform == "linux"
    and sys.version_info >= (3, 12)
    and shutil.which("dpkg-deb")
    and importlib.util.find_spec("wheel")
    and importlib.util.find_spec("setuptools"),
    "Linux release build tools are required",
)
class LinuxPackageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = TemporaryDirectory(prefix="asterling-package-test-")
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.output = Path(cls.temporary.name)
        result = subprocess.run([sys.executable, str(ROOT / "scripts/build_linux.py"), "--output", str(cls.output)],
            text=True, capture_output=True, timeout=120)
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)

        cls.version = release_version(ROOT)
        (cls.deb,) = cls.output.glob("*.deb")
        (cls.source,) = cls.output.glob("*-source.tar.gz")

    def test_debian_metadata_payload_and_permissions(self):
        metadata = subprocess.check_output(["dpkg-deb", "--field", str(self.deb)], text=True)
        for field in ("Package: asterling-finance", f"Version: {self.version}", "Architecture: all", "python3-gi",
            "gir1.2-gtk-4.0 (>= 4.8)", "python3-matplotlib (>= 3.6)", "python3-matplotlib (<< 4)"):
            self.assertIn(field, metadata)

        with TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["dpkg-deb", "--raw-extract", str(self.deb), str(root)], check=True)
            self.assertEqual((root / "usr/bin/asterling-finance").stat().st_mode & 0o777, 0o755)
            self.assertTrue((root / "usr/share/man/man1/asterling-finance.1.gz").is_file())
            self.assertTrue((root / "usr/share/doc/asterling-finance/changelog.gz").is_file())
            self.assertEqual((root / "usr/share/asterling-finance/asterling_gtk/asterling.png").read_bytes(),
                (ROOT / "assets/asterling.png").read_bytes())
            for name in ("DEBIAN/postinst", "DEBIAN/prerm", "usr/share/python3/runtime.d/asterling-finance.rtupdate"):
                self.assertEqual((root / name).stat().st_mode & 0o777, 0o755)

            desktop = root / "usr/share/applications/org.asterling.Finance.desktop"
            if shutil.which("desktop-file-validate"):
                subprocess.run(["desktop-file-validate", str(desktop)], check=True)

            for path in root.rglob("*"):
                if path.is_dir():
                    self.assertEqual(path.stat().st_mode & 0o777, 0o755)

                self.assertNotIn("__pycache__", path.parts)

            project = extract_source(self.source, root / "source")
            for source, package in (("core", "asterling_finance"), ("linux", "asterling_gtk")):
                for path in (project / source / package).rglob("*"):
                    if path.is_file():
                        installed = root / "usr/share/asterling-finance" / path.relative_to(project / source)
                        self.assertEqual(installed.read_bytes(), path.read_bytes())

            for line in (root / "DEBIAN/md5sums").read_text().splitlines():
                digest, name = line.split("  ", 1)
                self.assertEqual(hashlib.md5((root / name).read_bytes(), usedforsecurity=False).hexdigest(), digest)

    def test_source_archive_is_complete_and_checksums_match(self):
        with TemporaryDirectory() as directory:
            project = extract_source(self.source, Path(directory))
            for name in ("scripts/install-linux.sh", "scripts/install_linux_desktop.py", "scripts/build_linux.py",
                "scripts/release_support.py", "scripts/linux_release_checks.py", "scripts/build_msix.py",
                "windows/AppxManifest.xml", "windows/installer.iss", "windows/app.py", "linux/packaging/asterling-finance",
                "linux/packaging/org.asterling.Finance.desktop", "linux/packaging/copyright",
                "linux/packaging/asterling-finance.1", "linux/packaging/postinst", "linux/packaging/prerm",
                "linux/packaging/asterling-finance.rtupdate", "assets/asterling.png",
                "assets/asterling-macos-ledger.png", "core/asterling_finance/schema.sql", "MANIFEST.in"):
                self.assertTrue((project / name).is_file(), name)

            self.assertTrue(os.access(project / "scripts/install-linux.sh", os.X_OK))
            self.assertFalse((project / "assets/asterling-linux-ledger.png").exists())

        for line in (self.output / "SHA256SUMS-linux.txt").read_text().splitlines():
            digest, name = line.split("  ", 1)
            self.assertEqual(hashlib.sha256((self.output / name).read_bytes()).hexdigest(), digest)

    def test_existing_release_is_preserved(self):
        contents = {path.name: path.read_bytes() for path in self.output.iterdir()}
        with self.assertRaises(FileExistsError):
            build(self.output)

        self.assertEqual({path.name: path.read_bytes() for path in self.output.iterdir()}, contents)

    def test_output_inside_source_does_not_copy_the_build_into_itself(self):
        with TemporaryDirectory() as directory:
            project = extract_source(self.source, Path(directory))
            output = project / "linux/releases"
            result = subprocess.run([sys.executable, str(project / "scripts/build_linux.py"), "--output", str(output)],
                text=True, capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(len(list(output.iterdir())), 3)
            (archive,) = output.glob("*-source.tar.gz")
            with tarfile.open(archive) as package:
                self.assertFalse(any(".asterling-linux-" in member.name for member in package))

    @unittest.skipUnless(shutil.which("py3compile") and shutil.which("py3clean"), "Debian Python helpers are required")
    def test_package_bytecode_is_created_refreshed_and_removed(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["dpkg-deb", "--raw-extract", str(self.deb), str(root)], check=True)
            library = root / "usr/share/asterling-finance"
            shim = root / "test-bin"
            shim.mkdir()
            for tool in ("py3compile", "py3clean"):
                # Redirect only the filesystem root so real Debian helpers can
                # exercise the packaged scripts without a system installation.
                command = shim / tool
                command.write_text(
                    "#!/usr/bin/python3\nimport os, subprocess, sys\n"
                    "assert sys.argv[1:] == ['-p', 'asterling-finance', '/usr/share/asterling-finance']\n"
                    f"subprocess.run(['/usr/bin/{tool}', os.environ['ASTERLING_TEST_LIBRARY']], check=True)\n"
                )
                command.chmod(0o755)

            env = dict(os.environ, PATH=str(shim) + os.pathsep + os.environ["PATH"], ASTERLING_TEST_LIBRARY=str(library)
            )

            def run(name, action):
                subprocess.run(["sh", str(root / name), action], env=env, check=True, timeout=30)

            run("DEBIAN/postinst", "configure")
            self.assertTrue(list(library.rglob("*.pyc")))
            obsolete = library / "asterling_gtk/__pycache__/app.cpython-310.pyc"
            obsolete.write_bytes(b"old runtime cache")
            run("usr/share/python3/runtime.d/asterling-finance.rtupdate", "pre-rtupdate")
            self.assertTrue(obsolete.exists())
            run("usr/share/python3/runtime.d/asterling-finance.rtupdate", "rtupdate")
            self.assertFalse(obsolete.exists())
            self.assertTrue(list(library.rglob("*.pyc")))
            for action in ("upgrade", "remove"):
                run("DEBIAN/prerm", action)
                self.assertFalse(list(library.rglob("__pycache__")))
                self.assertTrue((library / "asterling_gtk/app.py").is_file())
                if action == "upgrade":
                    run("DEBIAN/postinst", "configure")
                    self.assertTrue(list(library.rglob("*.pyc")))

    @unittest.skipUnless(importlib.util.find_spec("matplotlib"), "Matplotlib is required")
    def test_packaged_reports_and_workflows_without_checkout_imports(self):
        subprocess.run(["/usr/bin/python3", str(ROOT / "scripts/smoke_linux_release.py"), str(self.deb), "--no-gui"],
            check=True, timeout=90)
