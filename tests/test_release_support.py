"""Shared release version, output reservation, and archive checks."""

import io
import sys
import tarfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.release_support import extract_source, release_version, reserve_output

ROOT = Path(__file__).resolve().parents[1]


class ReleaseOutputTests(unittest.TestCase):
    @unittest.skipIf(sys.platform == "win32", "Creating symlinks may require extra privileges")
    def test_existing_dangling_symlink_blocks_build(self):
        with TemporaryDirectory() as directory:
            output = Path(directory)
            image = output / "release.dmg"
            missing = output / "missing.dmg"
            image.symlink_to(missing)
            with self.assertRaises(FileExistsError), reserve_output(output, (image,)):
                self.fail("The output path is already occupied.")

            self.assertEqual(image.readlink(), missing)

    def test_only_one_build_can_reserve_output(self):
        with TemporaryDirectory() as directory:
            output = Path(directory)
            image = output / "release.dmg"
            with reserve_output(output, (image,)):
                with self.assertRaisesRegex(ValueError, "Another build"), reserve_output(output, (image,)):
                    self.fail("The first build already holds the output directory.")

            with reserve_output(output, (image,)):
                self.assertFalse(image.exists())


@unittest.skipIf(sys.version_info < (3, 11), "Release version checks require tomllib")
class ReleaseVersionTests(unittest.TestCase):
    def test_release_tag_matches_both_version_sources(self):
        version = release_version(ROOT)
        self.assertEqual(release_version(ROOT, f"v{version}"), version)
        with self.assertRaisesRegex(ValueError, "tag"):
            release_version(ROOT, "v99.0.0")

    def test_mismatched_or_nonstable_versions_are_rejected(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "core/asterling_finance").mkdir(parents=True)
            module = root / "core/asterling_finance/__init__.py"
            (root / "pyproject.toml").write_text('[project]\nversion = "1.2.3"\n')
            module.write_text('__version__ = "1.2.4"\n')
            with self.assertRaisesRegex(ValueError, "does not match"):
                release_version(root)

            (root / "pyproject.toml").write_text('[project]\nversion = "1.2.3rc1"\n')
            module.write_text('__version__ = "1.2.3rc1"\n')
            with self.assertRaisesRegex(ValueError, "stable"):
                release_version(root)


class SourceArchiveTests(unittest.TestCase):
    def test_source_extraction_rejects_escaping_paths_and_links(self):
        for name, kind in [("../outside", tarfile.REGTYPE), ("/outside", tarfile.REGTYPE),
            ("project/link", tarfile.SYMTYPE), ("project/link", tarfile.LNKTYPE)]:
            with self.subTest(name=name, kind=kind), TemporaryDirectory() as directory:
                work = Path(directory)
                archive = work / "source.tar.gz"
                with tarfile.open(archive, "w:gz") as package:
                    member = tarfile.TarInfo(name)
                    member.type = kind
                    member.linkname = "../../outside" if kind != tarfile.REGTYPE else ""
                    package.addfile(member, io.BytesIO())

                with self.assertRaisesRegex(ValueError, "Unsafe"):
                    extract_source(archive, work / "unpacked")

                self.assertFalse((work / "outside").exists())
