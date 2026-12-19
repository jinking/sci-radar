import hashlib
import tempfile
import unittest
import shutil
from pathlib import Path
from knowledge.store.manifest_manager import compute_store_counts, compute_store_digest
from knowledge.changeset.manager import _build_staged_updates
from knowledge.evaluation.diff_engine import evaluate_operations_risk

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests/fixtures/r01_store"

class TestStoreGrowth(unittest.TestCase):
    def test_fixed_fixture(self):
        self.assertEqual(compute_store_counts(str(FIX))["Study"], 1)
        self.assertEqual(compute_store_counts(str(FIX))["Entity"], 0)
        raw = (FIX / "studies/STD-FIXTURE-01.yaml").read_bytes()
        expected = hashlib.sha256(b"studies/STD-FIXTURE-01.yaml" + raw).hexdigest()
        self.assertEqual(compute_store_digest(str(FIX)), expected)

    def test_growth_changes_counts_and_digest(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "store"
            shutil.copytree(FIX, root)
            before = compute_store_digest(str(root))
            (root / "studies/STD-FIXTURE-02.yaml").write_text("study_id: STD-FIXTURE-02\n")
            self.assertEqual(compute_store_counts(str(root))["Study"], 2)
            self.assertNotEqual(compute_store_digest(str(root)), before)

class TestCorrectionGuard(unittest.TestCase):
    def test_reject_unscoped_identity_quarantine(self):
        op = {"model":"Study","operation":"quarantine_identity","target_id":"STD-NCT07147296",
              "payload":{"identity_status":"tentative"},"evidence_ids":[]}
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(ValueError,"FIX02_SCOPE"):
                _build_staged_updates(str(ROOT), {"run_id":"RUN-OTHER","operations":[op]}, td)
        self.assertIn("study_identity_quarantine:STD-NCT07147296",evaluate_operations_risk([op]))

    def test_reject_unscoped_plan_retirement(self):
        op = {"model":"Fact","operation":"revise","target_id":"FACT-NEO-CONF-PLANNED",
              "payload":{"revision_mode":"retire_unproven_plan"}}
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(ValueError,"FIX03_SCOPE"):
                _build_staged_updates(str(ROOT), {"run_id":"RUN-OTHER","operations":[op]}, td)
        self.assertIn("fact_revise:FACT-NEO-CONF-PLANNED",evaluate_operations_risk([op]))

    def test_reject_wrong_run_and_missing_evidence(self):
        op = {"model":"Study","operation":"correct_mouse_42740831","target_id":"STD-42740831","evidence_ids":[]}
        with tempfile.TemporaryDirectory() as td:
            for run, error in [("RUN-OTHER", "FIX01_SCOPE"), ("RUN-FIX01-PROPOSAL","FIX01_EVIDENCE")]:
                with self.assertRaisesRegex(ValueError, error):
                    _build_staged_updates(str(ROOT), {"run_id":run,"operations":[op]}, td)
        self.assertIn("study_species_and_type_correction:STD-42740831",evaluate_operations_risk([op]))

if __name__ == "__main__":
    unittest.main()

class TestSciClassification(unittest.TestCase):
    def test_sci_scope_and_stage_exclusion(self):
        from knowledge.compiler.snapshot_compiler import _is_sci_study, classify_entity_research_stage
        studies = {
            "SCI": {"identity_status":"confirmed","study_type":"clinical_trial","condition":"traumatic_sci","title":"pilot"},
            "OTHER": {"identity_status":"confirmed","study_type":"clinical_trial","condition":"non_sci_or_mixed","title":"Phase 3"},
            "UNKNOWN": {"identity_status":"confirmed","study_type":"clinical_trial","condition":"unknown","title":"Phase 3"},
        }
        self.assertTrue(_is_sci_study(studies["SCI"]))
        self.assertFalse(_is_sci_study(studies["OTHER"]))
        self.assertFalse(_is_sci_study(studies["UNKNOWN"]))
        ctx = {"entity_to_studies":{"E":list(studies)},
               "entity_to_relations":{"E":[{"from_ref":"E","to_ref":sid,"attribution_status":"verified", "relation_type":"participates_in_study", "entity_role":"临床试验参与中心"} for sid in studies]}, "entity_to_cases":{},
               "entity_to_events":{},"studies":studies}
        stages = classify_entity_research_stage("E",ctx,{"isolated_preclinical":[]})
        self.assertEqual(stages["early_studies"], ["SCI"])
        self.assertEqual(stages["registered_studies"], [])

    def test_excluded_study_changes_signature(self):
        from knowledge.compiler.snapshot_compiler import _compute_state_signature
        a = _compute_state_signature("E","M",{},[],[])
        b = _compute_state_signature("E","M",{},[],[],["OTHER"])
        self.assertNotEqual(a,b)
