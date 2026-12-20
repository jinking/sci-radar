"""Ensure browsable files exactly match the pinned read-only projection archive."""
import hashlib
import json
from pathlib import Path
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
VIEW = ROOT / "views/distributable-v4"
BROWSE = VIEW / "browse/knowledge"
ARCHIVE_SHA256 = "d07c1d31c86e1a2d474e1855652b0f1322e07679f984d5d47c9fff0d8e6a63ca"
MANIFEST_SHA256 = "925fcf1c62cefe95f937548a3b964dabe525d73e6d014bdd15d75bfd622d0028"


class BrowsableProjectionTests(unittest.TestCase):
    def test_archive_and_manifest_are_pinned(self):
        self.assertEqual(hashlib.sha256((VIEW / "knowledge.zip").read_bytes()).hexdigest(), ARCHIVE_SHA256)
        self.assertEqual(hashlib.sha256((BROWSE / "manifest.yaml").read_bytes()).hexdigest(), MANIFEST_SHA256)

    def test_exact_inventory_and_content(self):
        manifest = json.loads((BROWSE / "manifest.yaml").read_bytes())
        expected = manifest["file_hashes"]
        paths = list(BROWSE.rglob("*"))
        self.assertFalse(any(p.is_symlink() for p in paths))
        actual = {p.relative_to(BROWSE).as_posix() for p in paths if p.is_file()}
        self.assertEqual(actual, set(expected) | {"manifest.yaml"})
        with zipfile.ZipFile(VIEW / "knowledge.zip") as archive:
            self.assertEqual(set(archive.namelist()), {"knowledge/" + p for p in actual})
            for name in actual:
                raw = (BROWSE / name).read_bytes()
                self.assertEqual(raw, archive.read("knowledge/" + name), name)
                if name != "manifest.yaml":
                    self.assertEqual(hashlib.sha256(raw).hexdigest(), expected[name], name)


if __name__ == "__main__":
    unittest.main()
