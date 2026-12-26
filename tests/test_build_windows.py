"""Windows release invariants that can also run on non-Windows workers."""

import hashlib
import sys
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.build_msix import LOGOS, PREVIEW_IDENTITY, manifest, store_identity, store_version
from scripts.build_windows import (APP, CHECKSUM, ROOT, archive_name, build, installer_name, publish_release,
    version_resource)
from scripts.release_support import reserve_output
from scripts.smoke_windows_release import extract_package


class StorePackageTests(unittest.TestCase):
    def test_store_configuration_reports_only_missing_values(self):
        env = {"MSIX_NAME": "Example.App", "MSIX_PUBLISHER": "CN=Example", "MSIX_DISPLAY_NAME": " "}
        with self.assertRaisesRegex(ValueError, "for MSIX_PUBLISHER_DISPLAY_NAME, MSIX_DISPLAY_NAME"):
            store_identity(env)

        env.update(MSIX_PUBLISHER_DISPLAY_NAME="Example", MSIX_DISPLAY_NAME=APP)
        self.assertEqual(store_identity(env), ("Example.App", "CN=Example", "Example", APP))

    def test_version_is_ordered_and_reserves_revision_for_store(self):
        self.assertEqual(store_version("0.4.1"), "1.4.1.0")
        self.assertEqual(store_version("1.0.0"), "2.0.0.0")
        self.assertEqual(store_version("65534.65535.65535"), "65535.65535.65535.0")
        for version in ("65535.0.0", "1.65536.0", "1.0.65536"):
            with self.assertRaises(ValueError):
                store_version(version)

    def test_store_manifest_uses_partner_identity_and_desktop_entry_point(self):
        identity = ("12345.Example", "CN=Example", "Example & Co", 'Finance "Test"')
        root = ET.fromstring(manifest("0.4.1", identity))
        self.assertEqual(root.find("{*}Identity").attrib, {"Name": identity[0], "Publisher": identity[1],
            "ProcessorArchitecture": "x64", "Version": "1.4.1.0"})
        self.assertEqual(root.findtext(".//{*}PublisherDisplayName"), identity[2])
        self.assertEqual(root.findtext(".//{*}DisplayName"), identity[3])
        app = root.find(".//{*}Application")
        self.assertEqual(app.get("Executable"), f"{APP}\\{APP}.exe")
        self.assertEqual(app.get("EntryPoint"), "Windows.FullTrustApplication")
        self.assertEqual(root.find(".//{*}Capability").get("Name"), "runFullTrust")
        visual = app.find("{*}VisualElements")
        self.assertEqual(visual.get("DisplayName"), identity[3])
        logos = {root.findtext(".//{*}Logo"), visual.get("Square44x44Logo"), visual.get("Square150x150Logo")}
        self.assertEqual(logos, {f"Assets\\{name}.png" for name in LOGOS})

    def test_store_build_rejects_preview_package_or_publisher(self):
        root = ET.fromstring(manifest("0.4.1", None))
        name, publisher, _, _ = PREVIEW_IDENTITY
        self.assertEqual(root.find("{*}Identity").get("Name"), name)
        for identity in ((name.lower(), "CN=Example", "Example", APP), ("Example", publisher, "Example", APP)):
            with self.assertRaisesRegex(ValueError, "preview"):
                manifest("0.4.1", identity)

    def test_incomplete_or_invalid_store_identity_fails(self):
        for name, publisher, company in (("", "CN=Test", "Test"), ("Invalid Name", "CN=Test", "Test"),
                ("Test", "Test", "Test"), ("Test", "CN=Test", "")):
            with self.assertRaises(ValueError):
                manifest("1.0.0", (name, publisher, company, APP))


class WindowsBuildTests(unittest.TestCase):
    def test_publish_failure_removes_only_new_artifacts_and_allows_retry(self):
        with TemporaryDirectory() as directory:
            work = Path(directory)
            output = work / "dist"
            targets = (output / installer_name("1.2.3"), output / archive_name("1.2.3"), output / CHECKSUM)
            (work / targets[0].name).write_bytes(b"installer")
            output.mkdir()
            previous = output / "previous.zip"
            previous.write_bytes(b"previous")
            with self.assertRaises(FileNotFoundError), reserve_output(output, targets):
                publish_release(work, targets)

            self.assertEqual(list(output.iterdir()), [previous])
            self.assertEqual(previous.read_bytes(), b"previous")
            with reserve_output(output, targets):
                (work / targets[1].name).write_bytes(b"archive")
                (work / CHECKSUM).write_bytes(b"checksums")
                publish_release(work, targets)

            self.assertEqual([path.read_bytes() for path in targets], [b"installer", b"archive", b"checksums"])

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
        self.installer = self.root / installer_name("1.2.3")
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

        self.installer.write_bytes(b"setup")
        with (self.root / CHECKSUM).open("w", encoding="ascii") as sums:
            for path in (self.installer, self.archive):
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                sums.write(f"{digest}  {path.name}\n")

    def test_altered_installer_fails_before_extraction(self):
        self.package()
        self.installer.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "checksum"):
            extract_package(self.root, self.destination, "1.2.3")

        self.assertFalse(self.destination.exists())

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
