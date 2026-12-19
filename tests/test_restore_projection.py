import hashlib
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from restore_projection import restore


def sha(data):
    return hashlib.sha256(data).hexdigest()


class RestoreProjectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.archive = self.root / "view.zip"
        self.output = self.root / "restored"
        self.manifest = json.dumps({"authority": "read_only_safe_projection",
                                    "file_hashes": {"facts/F.json": sha(b"{}")}}).encode()

    def make_zip(self, extra=None):
        with zipfile.ZipFile(self.archive, "w") as z:
            z.writestr("knowledge/manifest.yaml", self.manifest)
            z.writestr("knowledge/facts/F.json", b"{}")
            if extra:
                z.writestr(extra, b"bad")
        return sha(self.archive.read_bytes())

    def test_restore(self):
        h = self.make_zip()
        self.assertTrue((restore(self.archive, h, sha(self.manifest), self.output) / "facts/F.json").is_file())

    def test_reject_traversal(self):
        h = self.make_zip("knowledge/../escape")
        with self.assertRaises(ValueError):
            restore(self.archive, h, sha(self.manifest), self.output)
        self.assertFalse(self.output.exists())

    def test_reject_wrong_hash_or_existing_output(self):
        h = self.make_zip()
        with self.assertRaises(ValueError):
            restore(self.archive, "0" * 64, sha(self.manifest), self.output)
        self.output.mkdir()
        with self.assertRaises(ValueError):
            restore(self.archive, h, sha(self.manifest), self.output)
