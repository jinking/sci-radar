import copy
import tempfile
import unittest
from pathlib import Path
import yaml
from knowledge.changeset.manager import _build_staged_updates

BASE = Path(__file__).resolve().parents[1]
EID = "EVID-FIX03-MEDRXIV"

def candidate():
    h = "bf7a2abed5c57827bb817b0855609a4670879ce5353acab1dd1381fa1d2ada25"
    ev = dict(evidence_id=EID, raw_id="RAW-EVID-FIX03-MEDRXIV", raw_version_id=h,
        source_sha256=h, source_url="https://api.biorxiv.org/details/medrxiv/10.1101/2024.09.05.24313041",
        source_snapshot_path="snapshots/medrxiv-metadata.json", raw_availability="available",
        access_status="local_raw_snapshot", source_type="preprint", source_authority="medRxiv via bioRxiv API",
        content_evidence_type="preprint_version_metadata", source_date="2026-10-30",
        verified_at="2026-12-19", locator={"section":"version metadata"},
        excerpt="版本元数据未确认历史计划人数。", provenance_group_id="PG-FIX03-MEDRXIV")
    return {"run_id":"RUN-FIX03-NEO-EXP-PENDING-V2", "created_at":"2026-12-19T00:00:00Z",
      "operations":[{"model":"Evidence","operation":"insert","target_id":EID,"payload":ev},
       {"model":"Fact","operation":"revise","target_id":"FACT-NEO-EXP-PLANNED",
        "payload":dict(revision_mode="retire_unproven_plan_v2",expected_revision=1,
          value="Pending",value_state="Pending",evidence_id=EID,effective_at="Pending",reviewed_at="2026-12-19")}]}

class PendingV2Tests(unittest.TestCase):
    def test_created_at_does_not_change_staged_records(self):
        a=candidate();b=copy.deepcopy(a);b["created_at"]="2026-12-19T01:00:00Z"
        with tempfile.TemporaryDirectory() as t:
            p=Path(t); _build_staged_updates(str(BASE),a,str(p/"a"),True)
            _build_staged_updates(str(BASE),b,str(p/"b"),True)
            for rel in ["facts/FACT-NEO-EXP-PLANNED.yaml","studies/STD-NCT05920174.yaml","evidence/"+EID+".yaml"]:
                self.assertEqual((p/"a"/rel).read_bytes(),(p/"b"/rel).read_bytes())
            f=yaml.safe_load((p/"a/facts/FACT-NEO-EXP-PLANNED.yaml").read_bytes())
            self.assertEqual(f["value"],"Pending")
            self.assertEqual(f["revision_history"][-1]["record"]["value"],2)

    def test_wrong_review_date_rejected(self):
        a=candidate();a["operations"][1]["payload"]["reviewed_at"]="2026-12-20"
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaisesRegex(ValueError,"FIX03_PRECONDITION"):
                _build_staged_updates(str(BASE),a,t,True)

    def test_wrong_run_rejected(self):
        a=candidate();a["run_id"]="RUN-OTHER"
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaisesRegex(ValueError,"FIX03_SCOPE"):
                _build_staged_updates(str(BASE),a,t,True)

    def test_legacy_mode_requires_hashed_review_date(self):
        a=candidate();a["run_id"]="RUN-FIX03-PROPOSAL"
        pl=a["operations"][1]["payload"];pl["revision_mode"]="retire_unproven_plan";pl.pop("reviewed_at")
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaisesRegex(ValueError,"FIX03_REVIEW_DATE"):
                _build_staged_updates(str(BASE),a,t,True)

    def test_legacy_mode_uses_hashed_review_date(self):
        a=candidate();a["run_id"]="RUN-FIX03-PROPOSAL"
        a["operations"][1]["payload"]["revision_mode"]="retire_unproven_plan"
        b=copy.deepcopy(a);b["created_at"]="2026-12-19T01:00:00Z"
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);_build_staged_updates(str(BASE),a,str(p/"a"),True)
            _build_staged_updates(str(BASE),b,str(p/"b"),True)
            rel="facts/FACT-NEO-EXP-PLANNED.yaml"
            self.assertEqual((p/"a"/rel).read_bytes(),(p/"b"/rel).read_bytes())
