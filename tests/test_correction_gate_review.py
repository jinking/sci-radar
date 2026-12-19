import copy
import os
from pathlib import Path
import tempfile
import unittest

from knowledge.changeset.manager import _build_staged_updates, _assert_store_baseline
from knowledge.validation.evidence_integrity import verify_correction_evidence, check_source_identity, check_fix03_transaction_scope
from test_fix03_neo_pending_v2 import candidate

BASE = Path(__file__).resolve().parents[1]

class CorrectionGateReviewTests(unittest.TestCase):
    def test_neo_rejects_unproven_effective_date(self):
        cs = candidate()
        cs["operations"][1]["payload"]["effective_at"] = "2099-01-01"
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaisesRegex(ValueError, "FIX03_PRECONDITION"):
                _build_staged_updates(str(BASE), cs, t, True)

    def test_correction_rejects_extra_operation(self):
        cs = candidate()
        cs["affected_study_ids"] = ["STD-NCT05920174"]
        cs["operations"].append({"model":"Evidence", "operation":"insert",
                                 "target_id":"EVID-EXTRA", "payload":{"evidence_id":"EVID-EXTRA"}})
        with self.assertRaisesRegex(ValueError, "CORRECTION_SCOPE"):
            verify_correction_evidence(str(BASE), cs)

    def test_scope_accepts_only_expected_targets(self):
        cs = candidate()
        cs["affected_study_ids"] = ["STD-NCT05920174"]
        check_fix03_transaction_scope(cs)
        cs["operations"][1]["target_id"] = "FACT-OTHER"
        with self.assertRaisesRegex(ValueError, "CORRECTION_SCOPE"):
            check_fix03_transaction_scope(cs)

    def test_scope_rejects_extra_operation_fields(self):
        cs = candidate()
        cs["affected_study_ids"] = ["STD-NCT05920174"]
        cs["operations"][0]["extra"] = True
        with self.assertRaisesRegex(ValueError, "CORRECTION_SCOPE"):
            check_fix03_transaction_scope(cs)

    def test_medrxiv_identity(self):
        url = "https://api.biorxiv.org/details/medrxiv/10.1101/2024.09.05.24313041"
        check_source_identity(url, b'{"collection":[{"doi":"10.1101/2024.09.05.24313041","version":"1"}]}')
        with self.assertRaisesRegex(ValueError, "EVIDENCE_SOURCE_IDENTITY"):
            check_source_identity(url, b'{"collection":[{"doi":"10.1101/other","version":"1"}]}')

    def test_store_tamper_rejected(self):
        with tempfile.TemporaryDirectory() as t:
            store = Path(t) / "store"
            (store / "facts").mkdir(parents=True)
            (store / "facts/F.yaml").write_text("value: 2\n")
            manifest = {"manifest_id":"MAN-A", "store_digest":"0"*64}
            with self.assertRaisesRegex(ValueError, "STORE_BASELINE_MISMATCH"):
                _assert_store_baseline(t, {"base_manifest_id":"MAN-A"}, manifest)

    def test_revision_requires_original_evidence(self):
        import shutil, yaml
        cs = candidate()
        with tempfile.TemporaryDirectory() as t:
            base = Path(t) / "base"
            shutil.copytree(BASE / "store", base / "store")
            shutil.copytree(BASE / "config", base / "config")
            f = base / "store/facts/FACT-NEO-EXP-PLANNED.yaml"
            obj = yaml.safe_load(f.read_text())
            obj["fact_evidences"] = []
            f.write_text(yaml.safe_dump(obj))
            cs["operations"][1]["payload"]["effective_at"] = "Pending"
            with self.assertRaisesRegex(ValueError, "FIX03_PRECONDITION"):
                _build_staged_updates(str(base), cs, str(Path(t)/"stage"), True)

    def test_scope_rejects_unapproved_evidence_metadata(self):
        cs = candidate()
        cs["affected_study_ids"] = ["STD-NCT05920174"]
        cs["operations"][0]["payload"]["extra"] = "unapproved"
        with self.assertRaisesRegex(ValueError, "CORRECTION_SCOPE"):
            check_fix03_transaction_scope(cs)

    def test_intelligence_renders_native_operation(self):
        from knowledge.compiler.intelligence_compiler import _operation_label
        text = _operation_label({"operation":"revise", "model":"Fact", "target_id":"FACT-TEST"})
        self.assertEqual(text, "`revise` `Fact` `FACT-TEST`")
        self.assertNotIn("None", _operation_label({}))
