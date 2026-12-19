import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("projection_query", Path(__file__).resolve().parents[1] / "tools/projection_query.py")
q = importlib.util.module_from_spec(spec)
spec.loader.exec_module(q)


class ProjectionQueryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "facts").mkdir()
        self.fact = self.root / "facts/F.json"
        self.fact.write_text(json.dumps({"fact_id": "F", "value_access": "withheld"}))
        self.manifest = self.root / "manifest.yaml"
        self.manifest.write_text(json.dumps({"authority": "read_only_safe_projection",
                                             "file_hashes": {"facts/F.json": q.digest(self.fact.read_bytes())}}))
        self.hash = q.digest(self.manifest.read_bytes())

    def test_query_and_hidden(self):
        root, _ = q.load_manifest(self.root, self.hash)
        self.assertEqual(q.query(root, "F", hidden=True)[0]["id"], "F")
        self.assertNotIn("value", q.query(root, hidden=True)[0])

    def test_tampering_rejected(self):
        self.fact.write_text("{}")
        with self.assertRaises(ValueError):
            q.load_manifest(self.root, self.hash)

    def test_wrong_manifest_rejected(self):
        with self.assertRaises(ValueError):
            q.load_manifest(self.root, "0" * 64)
