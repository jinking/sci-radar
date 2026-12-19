import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from knowledge.validation.evidence_integrity import check_source_identity, verify_correction_evidence
from knowledge.changeset.manager import _build_staged_updates

FIXTURE = os.environ.get("SCI_RADAR_FIX03_FIXTURE")
BASE = os.environ.get("SCI_RADAR_FIX03_BASE")


class BsiIdentityTests(unittest.TestCase):
    def test_who_matching_identity(self):
        check_source_identity("https://trialsearch.who.int/Trial2.aspx?TrialID=ChiCTR2500095359",
                              b"<p>Main ID: ChiCTR2500095359</p>")

    def test_who_wrong_identity(self):
        with self.assertRaisesRegex(ValueError, "EVIDENCE_SOURCE_IDENTITY"):
            check_source_identity("https://trialsearch.who.int/Trial2.aspx?TrialID=ChiCTR2500095359",
                                  b"<p>Main ID: ChiCTR2500099999</p>")

    def test_who_missing_identity(self):
        with self.assertRaisesRegex(ValueError, "EVIDENCE_SOURCE_IDENTITY"):
            check_source_identity("https://trialsearch.who.int/Trial2.aspx?TrialID=ChiCTR2500095359",
                                  b"<p>Unavailable</p>")


@unittest.skipUnless(FIXTURE, "independent evidence bundle fixture required")
class BsiEvidenceTests(unittest.TestCase):
    def setUp(self):
        import shutil
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        fixture = Path(FIXTURE)
        shutil.copytree(fixture / "snapshots", self.base / "snapshots")
        (self.base / "evidence-bundle").mkdir()
        shutil.copy2(fixture / "manifest.json", self.base / "evidence-bundle/manifest.json")
        data = (self.base / "evidence-bundle/manifest.json").read_bytes()
        pin = hashlib.sha256(data).hexdigest()
        self.env = patch.dict(os.environ, {"SCI_RADAR_EVIDENCE_BUNDLE_SHA256": pin})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.ev = json.loads(data)["entries"]["EVID-FIX03-CHICTR"]
        self.cs = {"raw_ref": {"raw_id": self.ev["raw_id"], "raw_version_id": self.ev["raw_version_id"],
                               "content_sha256": self.ev["source_sha256"]},
                   "operations": [
                       {"model": "Evidence", "operation": "insert", "target_id": self.ev["evidence_id"],
                        "payload": dict(self.ev)},
                       {"model": "Fact", "operation": "revise", "target_id": "FACT-BSI-POC-PLANNED",
                        "payload": {"revision_mode": "correct_bsi_registered_plan_v2",
                                    "evidence_id": self.ev["evidence_id"], "value": 3}}]}

    def test_valid_snapshot(self):
        verify_correction_evidence(str(self.base), self.cs)

    def test_snapshot_tampering(self):
        (self.base / self.ev["source_snapshot_path"]).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "EVIDENCE_HASH_MISMATCH"):
            verify_correction_evidence(str(self.base), self.cs)

    def test_wrong_value(self):
        self.cs["operations"][1]["payload"]["value"] = 4
        with self.assertRaisesRegex(ValueError, "FIX03_SOURCE_SCOPE"):
            verify_correction_evidence(str(self.base), self.cs)

    def test_wrong_pin(self):
        with patch.dict(os.environ, {"SCI_RADAR_EVIDENCE_BUNDLE_SHA256": "0" * 64}):
            with self.assertRaisesRegex(ValueError, "EVIDENCE_BUNDLE_HASH"):
                verify_correction_evidence(str(self.base), self.cs)

    def test_wrong_raw_reference(self):
        self.cs["raw_ref"]["raw_id"] = "RAW-OTHER"
        with self.assertRaisesRegex(ValueError, "EVIDENCE_RAW_REF_MISMATCH"):
            verify_correction_evidence(str(self.base), self.cs)

    def test_changed_anchor(self):
        self.cs["operations"][0]["payload"]["source_url"] = "https://example.org/"
        with self.assertRaisesRegex(ValueError, "EVIDENCE_ANCHOR_MISMATCH"):
            verify_correction_evidence(str(self.base), self.cs)


@unittest.skipUnless(FIXTURE and BASE, "baseline and evidence fixture required")
class BsiScopeTests(unittest.TestCase):
    def test_wrong_run_rejected(self):
        import json
        anchor = json.loads((Path(FIXTURE) / "manifest.json").read_bytes())["entries"]["EVID-FIX03-CHICTR"]
        ops = [{"model": "Evidence", "operation": "insert", "target_id": anchor["evidence_id"],
                "payload": dict(anchor, source_type="registry_mirror")},
               {"model": "Fact", "operation": "revise", "target_id": "FACT-BSI-POC-PLANNED",
                "payload": dict(revision_mode="correct_bsi_registered_plan_v2", expected_revision=1,
                                value=3, value_state="numeric_or_text", evidence_id=anchor["evidence_id"],
                                effective_at="2025-01-13")}]
        with tempfile.TemporaryDirectory() as staging:
            with self.assertRaisesRegex(ValueError, "FIX03_BSI_PRECONDITION"):
                _build_staged_updates(BASE, {"run_id": "RUN-OTHER", "operations": ops[1:]}, staging)
