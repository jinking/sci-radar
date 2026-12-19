import tempfile
from pathlib import Path
import unittest
from knowledge.compiler.snapshot_compiler import classify_entity_research_stage, compile_entity_snapshot
from knowledge.compiler.study_policy import study_eligibility
from knowledge.compiler.regulatory_policy import regulatory_status, sci_marketing_decisions
from knowledge.resolver.identity_resolver import resolve_identities


def study(identity="confirmed", condition="spinal_cord_injury", phase="Phase 3"):
    return dict(study_type="clinical_trial", identity_status=identity, condition=condition,
                title="Phase III", design={"phase": phase}, external_ids=[])


def context(studies, events=(), evidence=None):
    return dict(entity_to_studies={"E": list(studies)},
                entity_to_relations={"E": [{"from_ref":"E", "to_ref":sid, "attribution_status":"verified", "relation_type":"participates_in_study", "entity_role":"临床试验参与中心"} for sid in studies]}, entity_to_cases={},
                entity_to_events={"E": list(events)}, studies=studies, cases={},
                evidence=evidence or {}, entities={"E": {"canonical_name_zh": "测试"}},
                manifest={"manifest_id": "MAN-TEST"}, facts_by_subject={},
                conflicts_by_target={})


def stage(studies, events=(), evidence=None):
    return classify_entity_research_stage("E", context(studies, events, evidence),
                                          {"isolated_preclinical": []})


class StudyPolicyTests(unittest.TestCase):
    def test_confirmed_sci(self):
        self.assertEqual(stage({"S": study()})["registered_studies"], ["S"])

    def test_tentative(self):
        result = stage({"S": study("tentative")})
        self.assertEqual(result["registered_studies"], [])
        self.assertEqual(result["pending_studies"], ["S"])

    def test_non_sci(self):
        self.assertEqual(stage({"S": study(condition="non_sci_or_mixed")})["registered_studies"], [])

    def test_missing_identity(self):
        s = study()
        del s["identity_status"]
        self.assertFalse(study_eligibility(s)["eligible"])

    def test_unknown_identity(self):
        self.assertFalse(study_eligibility(study("unknown"))["eligible"])

    def test_mixed(self):
        s = stage({"A": study(), "B": study("tentative"), "C": study(condition="non_sci_or_mixed")})
        self.assertEqual(s["registered_studies"], ["A"])
        self.assertEqual(s["pending_studies"], ["B"])
        self.assertEqual(s["excluded_studies"], ["C"])

    def test_only_tentative(self):
        self.assertIn("监测", stage({"S": study("tentative")})["primary_stage"])

    def test_confirmed_external_id_does_not_override_quarantine(self):
        s = study("tentative")
        s["external_ids"] = [{"scheme": "NCT", "value": "NCT12345678", "match_status": "confirmed"}]
        self.assertEqual(stage({"S": s})["registered_studies"], [])

    def test_explicit_legacy_status_is_not_verified(self):
        s = study()
        s["evidence_status"] = "legacy_record"
        self.assertFalse(study_eligibility(s)["eligible"])

    def test_evidence_change_impacts_regulatory_entity(self):
        from knowledge.compiler.orchestrator import _resolve_impacted_targets
        ctx = dict(entities={"E": {}}, studies={}, cases={}, study_to_entities={},
                   case_to_entities={}, events={"V": {"primary_entity_id": "E", "evidence_ids": ["EV"]}},
                   changeset={"operations": [{"model": "Evidence", "target_id": "EV"}]})
        self.assertEqual(_resolve_impacted_targets(ctx, "pilot", run_id="RUN")["entities"], ["E"])

    def test_index_projection_uses_store_identity(self):
        from knowledge.indexes.builder import partition_study_index_rows
        out = partition_study_index_rows([{"study_id": "A"}, {"study_id": "B"}],
                                         {"A": study(), "B": study("tentative")})
        self.assertEqual(out, {"eligible": ["A"], "pending": ["B"], "excluded": []})

    def test_pending_evidence(self):
        s = study()
        s["evidence_status"] = "unknown"
        self.assertEqual(stage({"S": s})["pending_studies"], ["S"])

    def test_snapshot_recompiles_both_directions(self):
        with tempfile.TemporaryDirectory() as td:
            ctx = context({"S": study()})
            a = compile_entity_snapshot("E", ctx, td)
            ctx["studies"]["S"]["identity_status"] = "tentative"
            b = compile_entity_snapshot("E", ctx, td)
            ctx["studies"]["S"]["identity_status"] = "confirmed"
            c = compile_entity_snapshot("E", ctx, td)
            self.assertTrue(all(x["created"] for x in (a, b, c)))
            self.assertEqual(b["history"][-1]["research_stage_and_clinical_status"]["clinical_trial_count"], 0)
            self.assertEqual(b["history"][-1]["research_stage_and_clinical_status"]["pending_study_count"], 1)
            self.assertEqual(c["history"][-1]["research_stage_and_clinical_status"]["clinical_trial_count"], 1)

    def test_resolver_does_not_relink_tentative(self):
        import yaml
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "store/studies"
            p.mkdir(parents=True)
            s = study("tentative")
            s["study_id"] = "STD-TEST"
            s["external_ids"] = [{"scheme": "NCT", "value": "NCT12345678", "match_status": "confirmed"}]
            (p / "STD-TEST.yaml").write_text(yaml.safe_dump(s))
            for candidate in ({"study_id": "STD-TEST"}, {"external_ids": s["external_ids"]}):
                out = resolve_identities(td, {"candidates": {"studies": [candidate]}})
                self.assertEqual(out["studies"], [])
                self.assertEqual(out["weak_matches"][0]["kind"], "study_identity_pending")

    def test_real_ids_regression(self):
        for sid in ("STD-NCT07147296", "STD-NCT07603752"):
            s = study("tentative")
            self.assertEqual(stage({sid: s})["registered_studies"], [])


class RegulatoryPolicyTests(unittest.TestCase):
    def decision(self, **changes):
        d = dict(authority="FDA", product_id="P", indication="spinal_cord_injury",
                 region="US", decision="cleared", decision_kind="510k_clearance",
                 decided_at="2024-01-01", verification_status="verified", evidence_ids=["EV"])
        d.update(changes)
        return d

    def event(self, d):
        return dict(event_id="EVT", event_type="regulatory_event", regulatory_decision=d,
                    evidence_ids=["EV"], title="News title", verification_status="verified")

    def evidence(self, d):
        return {"EV": dict(source_type="regulatory_file", source_url="https://fda.gov/example",
                           verification_status="verified", regulatory_assertion=dict(d))}

    def test_text_never_authorizes(self):
        texts = ["尚未获批上市", "未获得 FDA 批准", "计划申请上市许可", "正在申请 FDA 批准",
                 "已提交 510(k) 申请", "510(k) 审评中", "FDA 拒绝上市申请", "上市许可被撤销",
                 "获批开展临床试验", "获得突破性医疗器械认定", "仅用于研究用途",
                 "其他疾病适应症已获批", "FDA approval pending", "Not FDA approved",
                 "Application submitted", "Clearance denied"]
        for text in texts:
            with self.subTest(text=text):
                self.assertEqual(stage({}, [{"event_id": "EVT", "title": text}])["commercial_signals"], [])

    def test_verified_clearance(self):
        d = self.decision()
        self.assertEqual(len(sci_marketing_decisions([self.event(d)], self.evidence(d))), 1)

    def test_specific_approval(self):
        d = self.decision(decision="approved", decision_kind="pma_approval")
        self.assertEqual(len(sci_marketing_decisions([self.event(d)], self.evidence(d))), 1)

    def test_other_indication(self):
        d = self.decision(indication="stroke")
        self.assertEqual(sci_marketing_decisions([self.event(d)], self.evidence(d)), [])

    def test_nonmarketing_decisions(self):
        for kind in ("clinical_trial_authorization", "breakthrough_designation", "research_use", "application"):
            d = self.decision(decision_kind=kind)
            self.assertEqual(sci_marketing_decisions([self.event(d)], self.evidence(d)), [])

    def test_revocation(self):
        a = self.decision()
        b = self.decision(decision="revoked", decided_at="2025-01-01", evidence_ids=["EV2"])
        ev2 = dict(self.event(b), evidence_ids=["EV2"])
        evidence = self.evidence(a)
        evidence["EV2"] = dict(source_type="regulatory_file", source_url="https://fda.gov/example2",
                                verification_status="verified", regulatory_assertion=b)
        self.assertEqual(sci_marketing_decisions([ev2, self.event(a)], evidence), [])

    def test_regions_and_indications(self):
        a = self.decision()
        b = self.decision(region="EU", indication="stroke", evidence_ids=["EV2"])
        evidence = self.evidence(a)
        evidence["EV2"] = dict(source_type="regulatory_file", source_url="https://example.test",
                                verification_status="verified", regulatory_assertion=b)
        events = [self.event(a), dict(self.event(b), evidence_ids=["EV2"])]
        self.assertEqual(len(regulatory_status(events, evidence)), 2)
        self.assertEqual(len(sci_marketing_decisions(events, evidence)), 1)

    def test_news_conflict_and_legacy_arc(self):
        d = self.decision()
        ev = self.evidence(d)
        ev["EV"]["regulatory_assertion"] = self.decision(decision="rejected")
        self.assertEqual(sci_marketing_decisions([self.event(d)], ev), [])
        arc = {"event_id": "EVT-K21-2815B2B7", "event_type": "regulatory_event",
               "title": "ARC-EX FDA 510(k) 居家使用许可", "verification_status": "verified"}
        self.assertEqual(stage({}, [arc])["commercial_signals"], [])

    def test_authorization_id_must_match_evidence(self):
        d = self.decision(authorization_id="AUTH-A")
        evidence = self.evidence(d)
        evidence["EV"]["regulatory_assertion"]["authorization_id"] = "AUTH-B"
        self.assertEqual(sci_marketing_decisions([self.event(d)], evidence), [])

    def test_future_decision(self):
        d = self.decision(decided_at="2099-01-01")
        self.assertEqual(regulatory_status([self.event(d)], self.evidence(d), "2026-01-01"), [])
