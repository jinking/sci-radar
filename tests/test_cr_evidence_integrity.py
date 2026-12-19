"""Synthetic evidence only. No medical source or production write is used."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import yaml

from knowledge.validation.evidence_integrity import (
    evidence_availability, verify_correction_evidence, verify_local_evidence,
)
from knowledge.changeset.manager import validate_run, approve_run, commit_run, compute_changeset_content_hash
from knowledge.store.manifest_manager import compute_store_digest


def digest(data):
    return hashlib.sha256(data).hexdigest()


class EvidenceIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.snapshot = self.base / "snapshots/source.txt"
        self.snapshot.parent.mkdir()
        self.snapshot.write_bytes(b"synthetic source one")
        h = digest(self.snapshot.read_bytes())
        self.ev = dict(evidence_id="EVID-TEST", raw_id="RAW-TEST", raw_version_id=h,
                       source_url="https://example.test/source", source_sha256=h,
                       source_snapshot_path="snapshots/source.txt",
                       raw_availability="available", access_status="local_raw_snapshot")
        self.raw = dict(raw_id="RAW-TEST", raw_version_id=h, content_sha256=h)
        self.bundle = {"schema_version": 1, "entries": {"EVID-TEST": dict(self.ev)}, "transactions": {}}
        self.pin = self.write_bundle()
        self.env = patch.dict(os.environ, {"SCI_RADAR_EVIDENCE_BUNDLE_SHA256": self.pin})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.cs = {"run_id": "RUN-TEST", "raw_ref": self.raw, "base_manifest_id": "MAN-TEST",
                   "operations": [
                       {"model": "Evidence", "operation": "insert", "target_id": "EVID-TEST",
                        "payload": self.ev},
                       {"model": "Study", "operation": "quarantine_identity", "target_id": "STD-TEST",
                        "evidence_ids": ["EVID-TEST"]}],
                   "status": "PROPOSED", "review_required": True, "validation_errors": []}

    def write_bundle(self):
        p = self.base / "evidence-bundle/manifest.json"
        p.parent.mkdir(exist_ok=True)
        data = json.dumps(self.bundle, sort_keys=True).encode()
        p.write_bytes(data)
        return digest(data)

    def check(self):
        verify_correction_evidence(str(self.base), self.cs)

    def test_valid(self):
        self.check()

    def test_missing_file(self):
        self.snapshot.unlink()
        with self.assertRaisesRegex(ValueError, "EVIDENCE_SNAPSHOT_UNAVAILABLE"):
            self.check()

    def test_modified_file(self):
        self.snapshot.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "EVIDENCE_HASH_MISMATCH"):
            self.check()

    def test_replaced_with_another_source(self):
        self.snapshot.write_bytes(b"synthetic source two")
        self.ev["source_sha256"] = digest(self.snapshot.read_bytes())
        with self.assertRaisesRegex(ValueError, "EVIDENCE_ANCHOR_MISMATCH"):
            self.check()

    def test_wrong_hash(self):
        self.ev["source_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "EVIDENCE_ANCHOR_MISMATCH"):
            self.check()

    def test_missing_hash(self):
        del self.ev["source_sha256"]
        with self.assertRaisesRegex(ValueError, "EVIDENCE_HASH_REQUIRED"):
            self.check()

    def test_self_declared_anchor_is_insufficient(self):
        with patch.dict(os.environ, {"SCI_RADAR_EVIDENCE_BUNDLE_SHA256": ""}):
            with self.assertRaisesRegex(ValueError, "EVIDENCE_ANCHOR_MISSING"):
                self.check()

    def test_wrong_source_identity(self):
        data = b'{"protocolSection":{"identificationModule":{"nctId":"NCT12345678"}}}'
        self.snapshot.write_bytes(data)
        self.ev.update(source_url="https://clinicaltrials.gov/api/v2/studies/NCT87654321",
                       source_sha256=digest(data), raw_version_id=digest(data))
        self.raw.update(raw_version_id=digest(data), content_sha256=digest(data))
        self.bundle["entries"]["EVID-TEST"] = dict(self.ev)
        with patch.dict(os.environ, {"SCI_RADAR_EVIDENCE_BUNDLE_SHA256": self.write_bundle()}):
            with self.assertRaisesRegex(ValueError, "EVIDENCE_SOURCE_IDENTITY"):
                self.check()

    def test_path_traversal(self):
        self.ev["source_snapshot_path"] = "snapshots/../source.txt"
        self.bundle["entries"]["EVID-TEST"] = dict(self.ev)
        with patch.dict(os.environ, {"SCI_RADAR_EVIDENCE_BUNDLE_SHA256": self.write_bundle()}):
            with self.assertRaisesRegex(ValueError, "EVIDENCE_PATH"):
                self.check()

    def test_symlink_escape(self):
        outside = self.base / "outside"
        outside.write_bytes(self.snapshot.read_bytes())
        self.snapshot.unlink()
        self.snapshot.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "EVIDENCE_SNAPSHOT_UNAVAILABLE"):
            self.check()

    def test_raw_identity_mismatch(self):
        self.raw["raw_id"] = "RAW-OTHER"
        with self.assertRaisesRegex(ValueError, "EVIDENCE_RAW_REF_MISMATCH"):
            self.check()

    def test_bundle_tamper(self):
        (self.base / "evidence-bundle/manifest.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "EVIDENCE_BUNDLE_HASH"):
            self.check()

    def test_availability_distinctions(self):
        self.assertEqual(evidence_availability(self.ev), "local")
        self.assertEqual(evidence_availability(dict(self.ev, access_status="legacy_url_only")), "remote")
        self.assertEqual(evidence_availability(dict(self.ev, raw_availability="inaccessible")), "restricted")
        self.assertEqual(evidence_availability(dict(self.ev, raw_availability="missing")), "unavailable")

    def prepare_run(self):
        (self.base / "store").mkdir(exist_ok=True)
        (self.base / "store/manifest.yaml").write_text("manifest_id: MAN-TEST\nstore_environment: sandbox\nstore_digest: " + compute_store_digest(str(self.base / "store")) + "\n")
        run = self.base / "runs/RUN-TEST"
        run.mkdir(parents=True)
        self.cs["changeset_content_hash"] = compute_changeset_content_hash(self.cs)
        (run / "changeset.yaml").write_text(yaml.safe_dump(self.cs))
        return run

    def test_changed_after_validate_blocks_approval(self):
        self.prepare_run()
        with patch("knowledge.changeset.manager._validate_in_staging_store", return_value=[]):
            self.assertEqual(validate_run(str(self.base), "RUN-TEST")["status"], "PENDING_REVIEW")
        self.snapshot.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "EVIDENCE_HASH_MISMATCH"):
            approve_run(str(self.base), "RUN-TEST", "reviewer")

    def test_changed_after_approval_blocks_commit(self):
        run = self.prepare_run()
        with patch("knowledge.changeset.manager._validate_in_staging_store", return_value=[]):
            validate_run(str(self.base), "RUN-TEST")
        approve_run(str(self.base), "RUN-TEST", "reviewer")
        self.snapshot.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "EVIDENCE_HASH_MISMATCH"):
            commit_run(str(self.base), "RUN-TEST")
        self.assertFalse((self.base / "store/studies").exists())

    def test_validate_blocks_missing_snapshot(self):
        self.prepare_run()
        self.snapshot.unlink()
        result = validate_run(str(self.base), "RUN-TEST")
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("EVIDENCE_SNAPSHOT_UNAVAILABLE", result["validation_errors"][0])

    def test_store_change_after_validation_blocks_approval(self):
        self.prepare_run()
        with patch("knowledge.changeset.manager._validate_in_staging_store", return_value=[]):
            self.assertEqual(validate_run(str(self.base), "RUN-TEST")["status"], "PENDING_REVIEW")
        (self.base / "store/tamper.yaml").write_text("changed: true\n")
        with self.assertRaisesRegex(ValueError, "STORE_BASELINE_MISMATCH"):
            approve_run(str(self.base), "RUN-TEST", "reviewer")

    def test_store_change_after_approval_blocks_commit(self):
        self.prepare_run()
        with patch("knowledge.changeset.manager._validate_in_staging_store", return_value=[]):
            validate_run(str(self.base), "RUN-TEST")
        approve_run(str(self.base), "RUN-TEST", "reviewer")
        (self.base / "store/tamper.yaml").write_text("changed: true\n")
        with self.assertRaisesRegex(ValueError, "STORE_BASELINE_MISMATCH"):
            commit_run(str(self.base), "RUN-TEST")
