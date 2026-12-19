import json
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from standard_view import digest, load_view, render_wiki

class StandardViewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.row = {"study_id": "STD-NCT00000001", "registry_id": "NCT00000001",
                    "condition": "spinal_cord_injury",
                    "source_url": "https://clinicaltrials.gov/study/NCT00000001"}
        self.pin = self.write([self.row])

    def write(self, rows):
        data = {"studies.json": json.dumps(rows).encode(),
                "index.json": json.dumps([x["study_id"] for x in rows]).encode(),
                "wiki.md": render_wiki(rows).encode()}
        for k, v in data.items():
            (self.root / k).write_bytes(v)
        raw = json.dumps({"schema": "sci-radar-standard-view-v1", "study_count": len(rows),
                          "files": {k: digest(v) for k, v in data.items()}}).encode()
        (self.root / "manifest.json").write_bytes(raw)
        return digest(raw)

    def test_valid(self):
        self.assertEqual(load_view(self.root, self.pin)[1], [self.row])

    def test_wrong_pin(self):
        with self.assertRaises(ValueError):
            load_view(self.root, "0" * 64)

    def test_changed_file(self):
        (self.root / "wiki.md").write_text("changed")
        with self.assertRaises(ValueError):
            load_view(self.root, self.pin)

    def test_extra_field(self):
        pin = self.write([{**self.row, "patient": "unexpected"}])
        with self.assertRaises(ValueError):
            load_view(self.root, pin)

    def test_duplicate(self):
        pin = self.write([self.row, self.row])
        with self.assertRaises(ValueError):
            load_view(self.root, pin)

    def test_wrong_url(self):
        pin = self.write([{**self.row, "source_url": "https://example.org/"}])
        with self.assertRaises(ValueError):
            load_view(self.root, pin)

    def test_symlink(self):
        p = self.root / "wiki.md"
        p.unlink()
        p.symlink_to(self.root / "studies.json")
        with self.assertRaises(ValueError):
            load_view(self.root, self.pin)


class ProvenanceTests(unittest.TestCase):
    setUp = StandardViewTests.setUp
    write = StandardViewTests.write

    def write_v2(self, source_url="https://pubmed.ncbi.nlm.nih.gov/12345678/"):
        sources = [{"registry_id": self.row["registry_id"], "source_url": source_url,
                    "checked_on": "2026-12-19", "scope": "bibliographic_identifiers_and_derived_category"}]
        data = {"studies.json": json.dumps([self.row]).encode(),
                "index.json": json.dumps([self.row["study_id"]]).encode(),
                "sources.json": json.dumps(sources).encode(),
                "wiki.md": render_wiki([self.row], sources).encode()}
        for name, value in data.items():
            (self.root / name).write_bytes(value)
        raw = json.dumps({"schema": "sci-radar-standard-view-v2", "study_count": 1,
                          "files": {k: digest(v) for k, v in data.items()}}).encode()
        (self.root / "manifest.json").write_bytes(raw)
        return digest(raw)

    def test_v2_source(self):
        self.assertEqual(load_view(self.root, self.write_v2())[1], [self.row])

    def test_v2_unapproved_source(self):
        with self.assertRaises(ValueError):
            load_view(self.root, self.write_v2("https://example.org/12345678/"))

    def test_v2_tampered_source(self):
        pin = self.write_v2()
        (self.root / "sources.json").write_text("[]")
        with self.assertRaises(ValueError):
            load_view(self.root, pin)

if __name__ == "__main__":
    unittest.main()
