"""Windows release invariants that can also run on non-Windows workers."""

import hashlib
import sys
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.build_windows import APP, CHECKSUM, ROOT, archive_name, build, version_resource
from scripts.release_support import reserve_output
from scripts.smoke_windows_release import extract_package


class WindowsBuildTests(unittest.TestCase):
    def test_output_reservation_preserves_previous_artifacts(self):
        with TemporaryDirectory() as directory:
            output = Path(directory)
            previous = output / CHECKSUM
            previous.write_bytes(b"previous")
            with self.assertRaises(FileExistsError), reserve_output(output, [previous]):
                self.fail("Existing output must not be overwritten.")

            self.assertEqual(previous.read_bytes(), b"previous")
            self.assertEqual(list(output.iterdir()), [previous])

    @unittest.skipIf(sys.version_info < (3, 11), "Release metadata requires tomllib")
    def test_incorrect_release_tag_fails_before_writing(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "dist"
            with self.assertRaisesRegex(ValueError, "tag"):
                build(output, "v0.0.0-mismatch")

            self.assertFalse(output.exists())

    def test_executable_version_resource(self):
        resource = version_resource("1.23.4")
        self.assertIn("filevers=(1, 23, 4, 0)", resource)
        self.assertIn("prodvers=(1, 23, 4, 0)", resource)
        with self.assertRaises(ValueError):
            version_resource("1.0.65536")


@unittest.skipIf(sys.version_info < (3, 11), "Package checks require hashlib.file_digest")
class WindowsArchiveTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.destination = self.root / "extracted"
        self.archive = self.root / archive_name("1.2.3")

    def package(self, extra=None, omit=None):
        files = [f"{APP}.exe", "LICENSE.txt", "Python-LICENSE.txt", "_internal/assets/asterling.png",
            "_internal/python312.dll", "_internal/msvcp140.dll", "_internal/asterling_finance/manual.md"]
        sql = (ROOT / "core/asterling_finance").glob("*.sql")
        files.extend(f"_internal/asterling_finance/{path.name}" for path in sql)
        with zipfile.ZipFile(self.archive, "w") as package:
            for name in files:
                if name != omit:
                    package.writestr(f"{APP}/{name}", b"test")

            if extra:
                package.writestr(extra, b"test")

        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        (self.root / CHECKSUM).write_text(f"{digest}  {self.archive.name}\n", encoding="ascii")

    def test_extracts_verified_package(self):
        self.package()
        executable = extract_package(self.root, self.destination, "1.2.3")
        self.assertEqual(executable, self.destination / APP / f"{APP}.exe")
        self.assertTrue(executable.is_file())

    def test_altered_zip_fails_before_extraction(self):
        self.package()
        self.archive.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "checksum"):
            extract_package(self.root, self.destination, "1.2.3")

        self.assertFalse(self.destination.exists())

    def test_unsafe_members_fail_before_extraction(self):
        for name in ("../outside", f"{APP}/../outside", f"{APP}\\..\\outside", "C:/outside", "another.exe"):
            with self.subTest(name=name):
                self.package(extra=name)
                with self.assertRaisesRegex(ValueError, "archive member"):
                    extract_package(self.root, self.destination, "1.2.3")

                self.assertFalse(self.destination.exists())

    def test_missing_runtime_or_application_data_fails_verification(self):
        for name in ("_internal/msvcp140.dll", "_internal/asterling_finance/schema.sql",
                "_internal/asterling_finance/manual.md", "_internal/assets/asterling.png"):
            with self.subTest(name=name), TemporaryDirectory() as directory:
                self.package(omit=name)
                with self.assertRaisesRegex(ValueError, "Missing"):
                    extract_package(self.root, Path(directory), "1.2.3")
