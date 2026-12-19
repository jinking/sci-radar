"""Check the distributed projection as data without accessing private evidence."""
import hashlib
import json
from pathlib import Path
import unittest
import zipfile

ARCHIVE = Path(__file__).resolve().parents[1] / "views/distributable-v4/knowledge.zip"


class ProjectionReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = zipfile.ZipFile(ARCHIVE)
        cls.addClassCleanup(cls.archive.close)
        cls.manifest = json.loads(cls.archive.read("knowledge/manifest.yaml"))

    def test_inventory_hashes(self):
        expected = self.manifest["file_hashes"]
        self.assertEqual(len(self.archive.namelist()), len(expected) + 1)
        for path, digest in expected.items():
            self.assertEqual(hashlib.sha256(self.archive.read("knowledge/" + path)).hexdigest(), digest)

    def test_review_values_match_facts(self):
        reviews = json.loads(self.archive.read("knowledge/indexes/value_review.json"))
        self.assertEqual(len(reviews), len({r["fact_id"] for r in reviews}))
        for row in reviews:
            fact = json.loads(self.archive.read("knowledge/facts/" + row["fact_id"] + ".json"))
            self.assertEqual(fact["value"], row["value"])
            study = (fact.get("publication_context") or {}).get("study_ref") or fact["subject_ref"]
            self.assertEqual(study, row["study_id"])
            self.assertEqual(fact["source_attribution"]["source_sha256"], row["source_sha256"])

    def test_released_count_and_file_types(self):
        facts = [n for n in self.archive.namelist() if n.startswith("knowledge/facts/") and n.endswith(".json")]
        released = sum("value" in json.loads(self.archive.read(n)) for n in facts)
        self.assertEqual(released, self.manifest["fact_values_released"])
        self.assertTrue(all(n.endswith((".json", ".md", ".yaml")) for n in self.archive.namelist()))
