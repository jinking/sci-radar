import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("evidence_review", Path(__file__).resolve().parents[1] / "tools/evidence_review.py")
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)


class EvidenceReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "facts").mkdir()
        (self.root / "evidence").mkdir()
        (self.root / "facts/F.json").write_text(json.dumps({"fact_id": "F", "subject_ref": "S", "predicate": "count", "evidence": [{"evidence_id": "E"}]}))
        (self.root / "evidence/E.json").write_text(json.dumps({"evidence_id": "E", "source_url": "https://example.org/study"}))
        (self.root / "source").write_bytes(b"original")
        self.facts, self.groups = review.inventory(self.root)
        self.row = {key: "specified" for key in review.REQUIRED}
        self.row.update(fact_id="F", study_id="S", predicate="count", evidence_id="E", source_url="https://example.org/study",
                        source_sha256=review.digest(b"original"), snapshot_path="source",
                        verification_status="supported_scoped", license_status="reviewed",
                        redistribution_scope="structured_facts_allowed", value=3)

    def check(self, row=None, expected=None):
        data = json.dumps([row or self.row]).encode()
        path = self.root / "decisions.json"
        path.write_bytes(data)
        return review.check_decisions(path, expected or review.digest(data), self.root, self.facts, self.groups)

    def test_grouping_and_review(self):
        self.assertEqual(len(self.groups["E"]), 1)
        self.assertTrue(self.check()[0]["eligible_for_projection"])

    def test_external_hash_required(self):
        with self.assertRaises(ValueError):
            self.check(expected="0" * 64)

    def test_wrong_study_or_source_rejected(self):
        for key in ("study_id", "source_url", "evidence_id", "predicate"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check(dict(self.row, **{key: "other"}))

    def test_changed_snapshot_rejected(self):
        (self.root / "source").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.check()

    def test_traversal_rejected(self):
        with self.assertRaises(ValueError):
            self.check(dict(self.row, snapshot_path="../source"))

    def test_symlink_rejected(self):
        (self.root / "link").symlink_to(self.root / "source")
        with self.assertRaises(ValueError):
            self.check(dict(self.row, snapshot_path="link"))

    def test_unconfirmed_license_and_semantics_hold(self):
        for key in ("verification_status", "license_status", "redistribution_scope"):
            with self.subTest(key=key):
                self.assertFalse(self.check(dict(self.row, **{key: "unknown"}))[0]["eligible_for_projection"])


if __name__ == "__main__":
    unittest.main()
