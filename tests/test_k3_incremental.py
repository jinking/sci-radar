import hashlib
import glob
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
import yaml

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(REPO_ROOT, "src"))

from knowledge.adapters.queue_processor import build_unified_queue
from knowledge.adapters.raw_adapter import load_raw_package
from knowledge.changeset.manager import (
    propose_candidate_allocation,
    approve_run,
    commit_run,
    propose_run,
    rollback_run,
    validate_run,
)
from knowledge.store.manifest_manager import (
    WriterLock,
    atomic_write_yaml,
    compute_store_counts,
    compute_store_digest,
    load_manifest,
)


def _copy_repo_to_temp(tmpdir: str, store_env: str = "test_sandbox") -> str:
    dst = os.path.join(tmpdir, "repo")
    for sub in ("config", "baseline", "imports", "store", "indexes"):
        shutil.copytree(os.path.join(REPO_ROOT, sub), os.path.join(dst, sub))
    if os.path.isdir(os.path.join(REPO_ROOT, "snapshots")):
        os.symlink(os.path.join(REPO_ROOT, "snapshots"), os.path.join(dst, "snapshots"))
    os.makedirs(os.path.join(dst, "runs"), exist_ok=True)
    mpath = os.path.join(dst, "store", "manifest.yaml")
    m = _load_yaml(mpath)
    m["store_environment"] = store_env
    atomic_write_yaml(mpath, m)
    return dst


def _write_pkg(path: str, pkg: dict):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(pkg, f, ensure_ascii=False, indent=2)


def _load_yaml(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


class TestK3IncrementalProcessing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = _copy_repo_to_temp(self.tmp.name, store_env="test_sandbox")

    def tearDown(self):
        self.tmp.cleanup()

    def _find_any_fact(self, predicate_exclude="unsplit_candidate_metric"):
        for fp in sorted(glob.glob(os.path.join(self.base, "store/facts/*.yaml"))):
            ft = _load_yaml(fp)
            if ft.get("predicate") != predicate_exclude and ft.get("value") not in (None, "Pending", "NR", "NA"):
                return ft
        raise AssertionError("No suitable Fact found")

    def _find_pending_candidate_fact(self):
        for fp in sorted(glob.glob(os.path.join(self.base, "store/facts/*.yaml"))):
            ft = _load_yaml(fp)
            if ft.get("predicate") == "unsplit_candidate_metric":
                return ft
        raise AssertionError("No unsplit_candidate_metric Fact found")

    def test_k3_00_content_md_meta_yaml_adapter_and_layer3_gaps(self):
        md_dir = os.path.join(REPO_ROOT, "tests/fixtures/k3/sample_md_pkg")
        pkg = load_raw_package(md_dir)
        self.assertEqual(pkg["raw_id"], "RAW-SIM-MD-001")
        self.assertTrue(pkg["is_simulated"])
        self.assertIn("layer3_adaptation_gaps", pkg)
        self.assertEqual(pkg["layer3_adaptation_gaps"]["status"], "pending_layer3_interface_confirmation")
        self.assertIn("acquisition_batch_id", pkg["layer3_adaptation_gaps"]["unconfirmed_fields"])

    def test_k3_01_duplicate_paper_input(self):
        ft = self._find_any_fact()
        pkg_path = os.path.join(self.tmp.name, "dup_paper.json")
        _write_pkg(pkg_path, {
            "raw_id": "RAW-SIM-DUP-001",
            "raw_version_id": "v1",
            "is_simulated": True,
            "source_meta": {"source_url": "https://example.org/dup", "source_type": "original_paper"},
            "time_meta": {"published_at": "2026-12-14", "event_at": "2026-12-14"},
            "document": {"title": "Duplicate Paper", "content": "Duplicate report"},
            "evidence_id": ft["fact_evidences"][0]["evidence_id"],
            "claims": [{
                "target_fact_id": ft["fact_id"],
                "subject_ref": ft["subject_ref"],
                "predicate": ft["predicate"],
                "value": ft["value"],
                "value_state": ft["value_state"],
                "unit": ft["unit"],
                "semantic_key": ft["semantic_key"],
            }],
        })
        cs = propose_run(self.base, pkg_path, run_id="RUN-DUP-01")
        self.assertEqual(cs["status"], "NO_CHANGE")
        self.assertEqual(cs["diff_summary"]["duplicate"], 1)
        res = commit_run(self.base, "RUN-DUP-01")
        self.assertFalse(res["committed"])

    def test_k3_02_new_independent_source_same_study(self):
        ft = self._find_any_fact()
        orig_ev_count = len(ft["fact_evidences"])
        orig_fact_count = compute_store_counts(os.path.join(self.base, "store"))["Fact"]

        pkg_path = os.path.join(self.tmp.name, "new_src.json")
        _write_pkg(pkg_path, {
            "raw_id": "RAW-SIM-NEWSRC-002",
            "raw_version_id": "v1",
            "is_simulated": True,
            "source_meta": {"source_url": "https://example.org/independent-source", "source_type": "original_paper"},
            "time_meta": {"published_at": "2026-12-14", "event_at": "2026-12-14"},
            "document": {"title": "Independent Confirmation", "content": "Independent source confirms same metric"},
            "claims": [{
                "target_fact_id": ft["fact_id"],
                "subject_ref": ft["subject_ref"],
                "predicate": ft["predicate"],
                "value": ft["value"],
                "value_state": ft["value_state"],
                "unit": ft["unit"],
                "semantic_key": ft["semantic_key"],
            }],
        })
        cs = propose_run(self.base, pkg_path, run_id="RUN-SRC-02")
        self.assertEqual(cs["diff_summary"]["evidence_added"], 1)
        validate_run(self.base, "RUN-SRC-02")
        res = commit_run(self.base, "RUN-SRC-02")
        self.assertEqual(res["status"], "COMMITTED")

        updated_ft = _load_yaml(os.path.join(self.base, f"store/facts/{ft['fact_id']}.yaml"))
        self.assertEqual(len(updated_ft["fact_evidences"]), orig_ev_count + 1)
        self.assertEqual(compute_store_counts(os.path.join(self.base, "store"))["Fact"], orig_fact_count)

    def test_k3_03_recruitment_status_change(self):
        pkg_path = os.path.join(self.tmp.name, "recruit_chg.json")
        _write_pkg(pkg_path, {
            "raw_id": "RAW-SIM-RECRUIT-003",
            "raw_version_id": "v1",
            "is_simulated": True,
            "source_meta": {"source_url": "https://clinicaltrials.gov/study/NCT06881134", "source_type": "original_registry"},
            "time_meta": {"published_at": "2026-12-14", "event_at": "2026-12-14"},
            "document": {"title": "NCT06881134 Recruitment Update", "content": "Status updated to Completed_SIMULATED"},
            "status_changes": [{
                "study_id": "STD-NCT06881134",
                "field": "recruitment",
                "new_value": "Completed_SIMULATED",
            }],
            "event_mentions": [{
                "event_type": "recruitment_status_change",
                "title": "[SIMULATED] NCT06881134 招募状态变更",
                "primary_entity_id": "SCI-ENT-01",
                "study_id": "STD-NCT06881134",
            }],
        })
        cs = propose_run(self.base, pkg_path, run_id="RUN-REC-03")
        self.assertEqual(cs["diff_summary"]["status_changed"], 1)
        self.assertTrue(cs["review_required"])
        validate_run(self.base, "RUN-REC-03")
        approve_run(self.base, "RUN-REC-03", reviewer="qa_lead", decision="approved")
        res = commit_run(self.base, "RUN-REC-03")
        self.assertEqual(res["status"], "COMMITTED")
        st = _load_yaml(os.path.join(self.base, "store/studies/STD-NCT06881134.yaml"))
        self.assertEqual(st["status"]["recruitment"], "Completed_SIMULATED")

    def test_k3_04_new_clinical_followup_result(self):
        md_dir = os.path.join(REPO_ROOT, "tests/fixtures/k3/sample_md_pkg")
        cs = propose_run(self.base, md_dir, run_id="RUN-FU-04")
        self.assertEqual(cs["diff_summary"]["new_fact"], 1)
        self.assertTrue(cs["review_required"])
        validate_run(self.base, "RUN-FU-04")
        approve_run(self.base, "RUN-FU-04", reviewer="medical_reviewer", decision="approved")
        res = commit_run(self.base, "RUN-FU-04")
        self.assertEqual(res["status"], "COMMITTED")
        st = _load_yaml(os.path.join(self.base, "store/studies/STD-NCT06881134.yaml"))
        new_fids = [op["target_id"] for op in cs["operations"] if op["model"] == "Fact"]
        self.assertIn(new_fids[0], st["fact_ids"])

    def test_k3_05_consecutive_multiple_conflicts(self):
        ft = self._find_any_fact()
        orig_val = ft["value"]

        for idx, val in enumerate(("999_SIM_CONFLICT_A", "888_SIM_CONFLICT_B"), start=1):
            pkg_path = os.path.join(self.tmp.name, f"conf_{idx}.json")
            _write_pkg(pkg_path, {
                "raw_id": f"RAW-SIM-CONF-{idx}",
                "raw_version_id": "v1",
                "is_simulated": True,
                "source_meta": {"source_url": f"https://example.org/conf/{idx}", "source_type": "media_report"},
                "time_meta": {"published_at": "2026-12-14", "event_at": "2026-12-14"},
                "document": {"title": f"Conflict {idx}", "content": f"Conflicting value {val}"},
                "claims": [{
                    "target_fact_id": ft["fact_id"],
                    "subject_ref": ft["subject_ref"],
                    "predicate": ft["predicate"],
                    "value": val,
                    "semantic_key": ft["semantic_key"],
                }],
            })
            rid = f"RUN-CONF-{idx}"
            cs = propose_run(self.base, pkg_path, run_id=rid)
            self.assertEqual(cs["diff_summary"]["conflict"], 1)
            validate_run(self.base, rid)
            commit_run(self.base, rid)

        after_ft = _load_yaml(os.path.join(self.base, f"store/facts/{ft['fact_id']}.yaml"))
        self.assertEqual(after_ft["value"], orig_val)

        cf_id = [op["target_id"] for op in cs["operations"] if op["model"] == "Conflict"][0]
        cf = _load_yaml(os.path.join(self.base, f"store/conflicts/{cf_id}.yaml"))
        claim_vals = {c["claim_value"] for c in cf["claims"]}
        self.assertIn(str(orig_val), claim_vals)
        self.assertIn("999_SIM_CONFLICT_A", claim_vals)
        self.assertIn("888_SIM_CONFLICT_B", claim_vals)

    def test_k3_06_fact_correction_preserves_history(self):
        ft = self._find_any_fact()
        orig_val = ft["value"]
        orig_rev = ft["revision"]

        pkg_path = os.path.join(self.tmp.name, "corr.json")
        _write_pkg(pkg_path, {
            "raw_id": "RAW-SIM-CORR-006",
            "raw_version_id": "v1",
            "is_simulated": True,
            "source_meta": {"source_url": "https://example.org/erratum", "source_type": "original_paper"},
            "time_meta": {"published_at": "2026-12-14", "event_at": "2026-12-14"},
            "document": {"title": "Official Erratum", "content": "Corrected figure"},
            "claims": [{
                "target_fact_id": ft["fact_id"],
                "subject_ref": ft["subject_ref"],
                "predicate": ft["predicate"],
                "value": "CORRECTED_SIM_VALUE",
                "semantic_key": ft["semantic_key"],
                "operation_hint": "correction",
            }],
        })
        cs = propose_run(self.base, pkg_path, run_id="RUN-CORR-06")
        self.assertEqual(cs["diff_summary"]["correction"], 1)
        self.assertTrue(cs["review_required"])
        validate_run(self.base, "RUN-CORR-06")
        approve_run(self.base, "RUN-CORR-06", reviewer="chief_editor", decision="approved")
        commit_run(self.base, "RUN-CORR-06")

        updated_ft = _load_yaml(os.path.join(self.base, f"store/facts/{ft['fact_id']}.yaml"))
        self.assertEqual(updated_ft["revision"], orig_rev + 1)
        self.assertEqual(updated_ft["value"], "CORRECTED_SIM_VALUE")
        self.assertEqual(updated_ft["revision_history"][-1]["value"], orig_val)

    def test_k3_07_pending_candidate_promotion_and_unified_queue(self):
        q = build_unified_queue(self.base)
        self.assertEqual(q["candidate_facts_count"], 76)
        self.assertEqual(q["pending_sources_count"], 51)
        self.assertEqual(q["total_items"], 127)

        cand_ft = self._find_pending_candidate_fact()
        pkg_path = os.path.join(self.tmp.name, "promote.json")
        _write_pkg(pkg_path, {
            "raw_id": "RAW-SIM-PROMOTE-007",
            "raw_version_id": "v1",
            "is_simulated": True,
            "source_meta": {"source_url": "https://example.org/verified-source", "source_type": "original_paper"},
            "time_meta": {"published_at": "2026-12-14", "event_at": "2026-12-14"},
            "document": {"title": "Candidate Fact Verification", "content": "Verified atomic value"},
            "claims": [{
                "target_fact_id": cand_ft["fact_id"],
                "subject_ref": cand_ft["subject_ref"],
                "predicate": "sample_size_enrolled",
                "value": 12,
                "unit": "participants",
                "verification_status": "verified",
                "semantic_key": cand_ft["semantic_key"],
                "operation_hint": "promote_candidate",
            }],
        })
        propose_run(self.base, pkg_path, run_id="RUN-PROM-07")
        validate_run(self.base, "RUN-PROM-07")
        approve_run(self.base, "RUN-PROM-07", reviewer="medical_reviewer", decision="approved")
        commit_run(self.base, "RUN-PROM-07")

        promoted = _load_yaml(os.path.join(self.base, f"store/facts/{cand_ft['fact_id']}.yaml"))
        self.assertEqual(promoted["verification_status"], "verified")
        self.assertEqual(promoted["predicate"], "sample_size_enrolled")
        self.assertEqual(promoted["value"], 12)

    def test_k3_08_unapproved_high_risk_blocked(self):
        md_dir = os.path.join(REPO_ROOT, "tests/fixtures/k3/sample_md_pkg")
        before_digest = compute_store_digest(os.path.join(self.base, "store"))
        cs = propose_run(self.base, md_dir, run_id="RUN-BLK-08")
        self.assertTrue(cs["review_required"])
        validate_run(self.base, "RUN-BLK-08")
        with self.assertRaises(PermissionError):
            commit_run(self.base, "RUN-BLK-08")
        self.assertEqual(compute_store_digest(os.path.join(self.base, "store")), before_digest)
        cs_after = _load_yaml(os.path.join(self.base, "runs/RUN-BLK-08/changeset.yaml"))
        self.assertEqual(cs_after["status"], "BLOCKED")

    def test_k3_09_mid_commit_failure_recovery(self):
        md_dir = os.path.join(REPO_ROOT, "tests/fixtures/k3/sample_md_pkg")
        before_digest = compute_store_digest(os.path.join(self.base, "store"))
        before_manifest = load_manifest(self.base)["manifest_id"]

        propose_run(self.base, md_dir, run_id="RUN-FAIL-09")
        validate_run(self.base, "RUN-FAIL-09")
        approve_run(self.base, "RUN-FAIL-09", reviewer="qa_lead", decision="approved")
        with self.assertRaises(RuntimeError):
            commit_run(self.base, "RUN-FAIL-09", simulate_mid_commit_failure=True)

        self.assertEqual(compute_store_digest(os.path.join(self.base, "store")), before_digest)
        self.assertEqual(load_manifest(self.base)["manifest_id"], before_manifest)

    def test_k3_10_rollback_preserves_history(self):
        md_dir = os.path.join(REPO_ROOT, "tests/fixtures/k3/sample_md_pkg")
        before_digest = compute_store_digest(os.path.join(self.base, "store"))
        before_manifest = load_manifest(self.base)["manifest_id"]

        propose_run(self.base, md_dir, run_id="RUN-RB-10")
        validate_run(self.base, "RUN-RB-10")
        approve_run(self.base, "RUN-RB-10", reviewer="qa_lead", decision="approved")
        commit_run(self.base, "RUN-RB-10")
        self.assertNotEqual(compute_store_digest(os.path.join(self.base, "store")), before_digest)

        rb = rollback_run(self.base, "RUN-RB-10", reason="模拟数据回滚测试")
        self.assertEqual(rb["status"], "ROLLED_BACK")
        self.assertEqual(compute_store_digest(os.path.join(self.base, "store")), before_digest)
        man = load_manifest(self.base)
        self.assertNotEqual(man["manifest_id"], before_manifest)
        self.assertEqual(len(man["rollback_history"]), 1)
        self.assertTrue(os.path.exists(os.path.join(self.base, "runs/RUN-RB-10/changeset.yaml")))

    def test_k3_11_isolated_update_no_side_effects_and_weak_match_quarantine(self):
        unrelated_ent_before = _load_yaml(os.path.join(self.base, "store/entities/SCI-ENT-02.yaml"))
        pkg_path = os.path.join(self.tmp.name, "weak_and_single.json")
        _write_pkg(pkg_path, {
            "raw_id": "RAW-SIM-ISO-011",
            "raw_version_id": "v1",
            "is_simulated": True,
            "source_meta": {"source_url": "https://example.org/iso", "source_type": "institutional_announcement"},
            "time_meta": {"published_at": "2026-12-14", "event_at": "2026-12-14"},
            "document": {"title": "Single Study Update + Weak Match", "content": "同济医院相关报道"},
            "entity_mentions": [{"name": "同济"}],
            "case_mentions": [{"aliases": ["老杨"]}],
            "status_changes": [{
                "study_id": "STD-NCT06881134",
                "field": "results",
                "new_value": "interim_posted_SIMULATED",
            }],
        })
        propose_run(self.base, pkg_path, run_id="RUN-ISO-11")
        validate_run(self.base, "RUN-ISO-11")
        approve_run(self.base, "RUN-ISO-11", reviewer="qa_lead", decision="approved")
        commit_run(self.base, "RUN-ISO-11")

        unrelated_ent_after = _load_yaml(os.path.join(self.base, "store/entities/SCI-ENT-02.yaml"))
        self.assertEqual(unrelated_ent_before, unrelated_ent_after)
        cand_files = glob.glob(os.path.join(self.base, "store/candidates/*.yaml"))
        self.assertGreaterEqual(len(cand_files), 2)

    def test_k3_12_idempotent_reexecution(self):
        md_dir = os.path.join(REPO_ROOT, "tests/fixtures/k3/sample_md_pkg")
        propose_run(self.base, md_dir, run_id="RUN-IDEM-12A")
        validate_run(self.base, "RUN-IDEM-12A")
        approve_run(self.base, "RUN-IDEM-12A", reviewer="qa_lead", decision="approved")
        commit_run(self.base, "RUN-IDEM-12A")
        counts_after_first = compute_store_counts(os.path.join(self.base, "store"))

        cs2 = propose_run(self.base, md_dir, run_id="RUN-IDEM-12B")
        self.assertEqual(cs2["status"], "NO_CHANGE")
        self.assertTrue(cs2["idempotency_hit"])
        res2 = commit_run(self.base, "RUN-IDEM-12B")
        self.assertFalse(res2["committed"])
        self.assertEqual(compute_store_counts(os.path.join(self.base, "store")), counts_after_first)

    # ===== K3.1 10 Required Negative & Security Tests =====

    def test_k3_13_commit_without_validate_blocked(self):
        """1. 未经 validate 直接 commit -> 阻断且 Store 零变更"""
        md_dir = os.path.join(REPO_ROOT, "tests/fixtures/k3/sample_md_pkg")
        before_digest = compute_store_digest(os.path.join(self.base, "store"))
        propose_run(self.base, md_dir, run_id="RUN-NOVAL-13")
        with self.assertRaises(PermissionError) as ctx:
            commit_run(self.base, "RUN-NOVAL-13")
        self.assertIn("VALIDATION_REQUIRED", str(ctx.exception))
        self.assertEqual(compute_store_digest(os.path.join(self.base, "store")), before_digest)

    def test_k3_14_fact_referencing_nonexistent_study_blocked(self):
        """2. Fact 引用不存在的 Study -> Staging 校验阻断，错误数据未进入 Store"""
        before_digest = compute_store_digest(os.path.join(self.base, "store"))
        pkg_path = os.path.join(self.tmp.name, "bad_fk.json")
        _write_pkg(pkg_path, {
            "raw_id": "RAW-SIM-BADFK-14",
            "raw_version_id": "v1",
            "is_simulated": True,
            "source_meta": {"source_url": "https://example.org/badfk", "source_type": "original_paper"},
            "time_meta": {"published_at": "2026-12-14"},
            "document": {"title": "Bad FK", "content": "Refers to nonexistent study"},
            "claims": [{
                "subject_ref": "STD-DOES-NOT-EXIST-999",
                "predicate": "sample_size_enrolled",
                "value": 5,
                "unit": "participants",
            }],
        })
        propose_run(self.base, pkg_path, run_id="RUN-BADFK-14")
        cs = validate_run(self.base, "RUN-BADFK-14")
        self.assertEqual(cs["status"], "BLOCKED")
        with self.assertRaises(PermissionError):
            commit_run(self.base, "RUN-BADFK-14")
        self.assertEqual(compute_store_digest(os.path.join(self.base, "store")), before_digest)

    def test_k3_15_unapproved_clinical_efficacy_blocked_without_risk_tag(self):
        """3. 未审批的临床疗效数值提交（即使输入未声明 risk_category）-> 程序独立拦截"""
        before_digest = compute_store_digest(os.path.join(self.base, "store"))
        pkg_path = os.path.join(self.tmp.name, "untagged_efficacy.json")
        _write_pkg(pkg_path, {
            "raw_id": "RAW-SIM-EFF-15",
            "raw_version_id": "v1",
            "is_simulated": True,
            "source_meta": {"source_url": "https://example.org/eff", "source_type": "original_paper"},
            "time_meta": {"published_at": "2026-12-14"},
            "document": {"title": "Efficacy Claim", "content": "AIS grade improvement"},
            "claims": [{
                "subject_ref": "STD-NCT06881134",
                "predicate": "efficacy_outcome",
                "value": "ASIA +10",
                "verification_status": "verified",
            }],
        })
        cs = propose_run(self.base, pkg_path, run_id="RUN-EFF-15")
        self.assertTrue(cs["review_required"])
        validate_run(self.base, "RUN-EFF-15")
        with self.assertRaises(PermissionError):
            commit_run(self.base, "RUN-EFF-15")
        self.assertEqual(compute_store_digest(os.path.join(self.base, "store")), before_digest)

    def test_k3_16_tampered_changeset_after_approval_blocked(self):
        """4. 审批后 ChangeSet 内容被修改 -> 哈希不一致阻断，Store 未被修改"""
        md_dir = os.path.join(REPO_ROOT, "tests/fixtures/k3/sample_md_pkg")
        before_digest = compute_store_digest(os.path.join(self.base, "store"))
        propose_run(self.base, md_dir, run_id="RUN-TAMP-16")
        validate_run(self.base, "RUN-TAMP-16")
        approve_run(self.base, "RUN-TAMP-16", reviewer="qa_lead", decision="approved")

        # Tamper with changeset.yaml after approval
        cs_path = os.path.join(self.base, "runs/RUN-TAMP-16/changeset.yaml")
        cs = _load_yaml(cs_path)
        cs["operations"][0]["payload"]["value"] = "TAMPERED_VALUE_999"
        atomic_write_yaml(cs_path, cs)

        with self.assertRaises(PermissionError) as ctx:
            commit_run(self.base, "RUN-TAMP-16")
        self.assertIn("TAMPERED", str(ctx.exception))
        self.assertEqual(compute_store_digest(os.path.join(self.base, "store")), before_digest)

    def test_k3_17_new_entity_study_case_not_ignored(self):
        """5. 新主体、新研究、新病例不得被静默忽略 -> 必须登记候选并支持审核分配 ID"""
        pkg_path = os.path.join(self.tmp.name, "new_objs.json")
        _write_pkg(pkg_path, {
            "raw_id": "RAW-SIM-NEWOBJ-17",
            "raw_version_id": "v1",
            "is_simulated": True,
            "source_meta": {"source_url": "https://example.org/newobjs", "source_type": "institutional_announcement"},
            "time_meta": {"published_at": "2026-12-14"},
            "document": {"title": "Brand New Entity, Study, Case", "content": "New biotech + new NCT + new case"},
            "entity_mentions": [{"name": "全新神经科技公司_SIM"}],
            "study_mentions": [{"external_ids": [{"scheme": "NCT", "value": "NCT99999999", "match_status": "confirmed"}], "title": "New Trial"}],
            "case_mentions": [{"subject_code": "SUBJ-NEW-999", "aliases": ["全新受试者_SIM"]}],
        })
        cs = propose_run(self.base, pkg_path, run_id="RUN-NEWOBJ-17")
        self.assertNotEqual(cs["status"], "NO_CHANGE")
        self.assertEqual(cs["diff_summary"]["new_candidate_object"], 3)
        validate_run(self.base, "RUN-NEWOBJ-17")
        approve_run(self.base, "RUN-NEWOBJ-17", reviewer="qa_lead", decision="approved")
        commit_run(self.base, "RUN-NEWOBJ-17")

        cand_files = sorted(glob.glob(os.path.join(self.base, "store/candidates/CAND-*.yaml")))
        self.assertEqual(len(cand_files), 3)
        ent_cid = next(
            os.path.basename(fp).replace(".yaml", "")
            for fp in cand_files
            if os.path.basename(fp).startswith("CAND-ENT-")
        )
        propose_candidate_allocation(self.base, ent_cid, "SCI-ENT-99", run_id="RUN-ALLOC-17")
        validate_run(self.base, "RUN-ALLOC-17")
        approve_run(self.base, "RUN-ALLOC-17", reviewer="qa_lead", decision="approved")
        alloc_res = commit_run(self.base, "RUN-ALLOC-17")
        self.assertEqual(alloc_res["status"], "COMMITTED")
        allocated = _load_yaml(os.path.join(self.base, f"store/candidates/{ent_cid}.yaml"))
        self.assertEqual(allocated["assigned_formal_id"], "SCI-ENT-99")

    def test_k3_18_json_input_hash_mismatch_rejected(self):
        """6. JSON 输入哈希错误 -> 拒绝接入，Store 零变化"""
        before_digest = compute_store_digest(os.path.join(self.base, "store"))
        pkg_path = os.path.join(self.tmp.name, "bad_hash.json")
        _write_pkg(pkg_path, {
            "raw_id": "RAW-SIM-BADHASH-18",
            "raw_version_id": "v1",
            "content_sha256": "0" * 64,
            "is_simulated": True,
            "source_meta": {"source_url": "https://example.org/badhash", "source_type": "original_paper"},
            "time_meta": {"published_at": "2026-12-14"},
            "document": {"title": "Bad Hash", "content": "Actual content does not match 000..."},
        })
        with self.assertRaises(ValueError) as ctx:
            propose_run(self.base, pkg_path, run_id="RUN-HASH-18")
        self.assertIn("RAW_HASH_MISMATCH", str(ctx.exception))
        self.assertEqual(compute_store_digest(os.path.join(self.base, "store")), before_digest)

    def test_k3_19_non_head_rollback_rejected(self):
        """7. 回滚非 HEAD 历史提交 -> 拒绝回滚，后续知识与 Store 保持完整"""
        md_dir = os.path.join(REPO_ROOT, "tests/fixtures/k3/sample_md_pkg")
        propose_run(self.base, md_dir, run_id="RUN-RB-A")
        validate_run(self.base, "RUN-RB-A")
        approve_run(self.base, "RUN-RB-A", reviewer="qa_lead", decision="approved")
        commit_run(self.base, "RUN-RB-A")

        pkg2 = os.path.join(self.tmp.name, "pkg2.json")
        _write_pkg(pkg2, {
            "raw_id": "RAW-SIM-RB-B",
            "raw_version_id": "v1",
            "is_simulated": True,
            "source_meta": {"source_url": "https://example.org/rb-b", "source_type": "institutional_announcement"},
            "time_meta": {"published_at": "2026-12-14"},
            "document": {"title": "Second Commit", "content": "Second update"},
            "status_changes": [{"study_id": "STD-NCT06881134", "field": "recruitment", "new_value": "Active_SIM"}],
        })
        propose_run(self.base, pkg2, run_id="RUN-RB-B")
        validate_run(self.base, "RUN-RB-B")
        commit_run(self.base, "RUN-RB-B")

        digest_after_b = compute_store_digest(os.path.join(self.base, "store"))
        with self.assertRaises(RuntimeError) as ctx:
            rollback_run(self.base, "RUN-RB-A", reason="Attempt non-HEAD rollback")
        self.assertIn("NON_HEAD_ROLLBACK_REJECTED", str(ctx.exception))
        self.assertEqual(compute_store_digest(os.path.join(self.base, "store")), digest_after_b)

    def test_k3_20_index_failure_recovery_and_retry(self):
        """8. 索引构建失败后的恢复及重试 -> Store 与索引均回滚，且幂等台账未误标成功，随后可重试成功"""
        md_dir = os.path.join(REPO_ROOT, "tests/fixtures/k3/sample_md_pkg")
        before_digest = compute_store_digest(os.path.join(self.base, "store"))
        before_manifest = load_manifest(self.base)["manifest_id"]
        before_ledger = dict(load_manifest(self.base)["idempotency_ledger"])
        def index_hashes():
            root = os.path.join(self.base, "indexes")
            return {os.path.relpath(os.path.join(dp, f), root):
                    hashlib.sha256((Path(dp) / f).read_bytes()).hexdigest()
                    for dp, _, files in os.walk(root) for f in files}

        before_indexes = index_hashes()
        propose_run(self.base, md_dir, run_id="RUN-IDXFAIL-20")
        validate_run(self.base, "RUN-IDXFAIL-20")
        approve_run(self.base, "RUN-IDXFAIL-20", reviewer="qa_lead", decision="approved")
        with self.assertRaises(RuntimeError) as ctx:
            commit_run(self.base, "RUN-IDXFAIL-20", simulate_index_failure=True)
        self.assertIn("SIMULATED_INDEX_FAILURE", str(ctx.exception))

        # Both store and manifest restored; idempotency ledger NOT polluted
        self.assertEqual(compute_store_digest(os.path.join(self.base, "store")), before_digest)
        man = load_manifest(self.base)
        self.assertEqual(man["manifest_id"], before_manifest)
        self.assertEqual(man["idempotency_ledger"], before_ledger)
        self.assertEqual(index_hashes(), before_indexes)

        # Retry succeeds cleanly after resetting status via re-validate + re-approve
        validate_run(self.base, "RUN-IDXFAIL-20")
        approve_run(self.base, "RUN-IDXFAIL-20", reviewer="qa_lead", decision="approved")
        res = commit_run(self.base, "RUN-IDXFAIL-20")
        self.assertEqual(res["status"], "COMMITTED")
        after = load_manifest(self.base)["idempotency_ledger"]
        self.assertEqual(len(after), len(before_ledger) + 1)
        self.assertTrue(before_ledger.items() <= after.items())
        self.assertEqual(list(after.values()).count("RUN-IDXFAIL-20"), 1)
        with self.assertRaises(PermissionError):
            commit_run(self.base, "RUN-IDXFAIL-20")
        replay = propose_run(self.base, md_dir, run_id="RUN-IDXFAIL-20-REPLAY")
        self.assertTrue(replay["idempotency_hit"])
        self.assertEqual(replay["status"], "NO_CHANGE")
        self.assertEqual(load_manifest(self.base)["idempotency_ledger"], after)

    def test_k3_21_concurrent_commit_and_stale_manifest_rejected(self):
        """9. 并发提交（锁互斥）与过期 Manifest -> 均被阻断，Store 不被覆盖"""
        md_dir = os.path.join(REPO_ROOT, "tests/fixtures/k3/sample_md_pkg")
        propose_run(self.base, md_dir, run_id="RUN-CONC-A")
        validate_run(self.base, "RUN-CONC-A")
        approve_run(self.base, "RUN-CONC-A", reviewer="qa_lead", decision="approved")

        # 9a. Active WriterLock blocks concurrent writer
        with WriterLock(os.path.join(self.base, "store")):
            with self.assertRaises(RuntimeError) as ctx:
                commit_run(self.base, "RUN-CONC-A")
            self.assertIn("SINGLE_WRITER_CONFLICT", str(ctx.exception))

        # 9b. Stale manifest detected after another commit advances HEAD
        pkg_b = os.path.join(self.tmp.name, "conc_b.json")
        _write_pkg(pkg_b, {
            "raw_id": "RAW-SIM-CONC-B",
            "raw_version_id": "v1",
            "is_simulated": True,
            "source_meta": {"source_url": "https://example.org/conc-b", "source_type": "institutional_announcement"},
            "time_meta": {"published_at": "2026-12-14"},
            "document": {"title": "Concurrent B", "content": "Advances manifest"},
            "status_changes": [{"study_id": "STD-NCT06881134", "field": "recruitment", "new_value": "Enrolling_SIM"}],
        })
        propose_run(self.base, pkg_b, run_id="RUN-CONC-B")
        validate_run(self.base, "RUN-CONC-B")
        commit_run(self.base, "RUN-CONC-B")
        digest_after_b = compute_store_digest(os.path.join(self.base, "store"))

        with self.assertRaises(RuntimeError) as ctx2:
            commit_run(self.base, "RUN-CONC-A")
        self.assertIn("MANIFEST_CONFLICT", str(ctx2.exception))
        self.assertEqual(compute_store_digest(os.path.join(self.base, "store")), digest_after_b)

    def test_k3_22_simulated_data_rejected_by_production_store(self):
        """10. 模拟数据提交至生产 Store -> 强制拒绝，生产 Store 零污染"""
        prod_tmp = tempfile.TemporaryDirectory()
        try:
            prod_base = _copy_repo_to_temp(prod_tmp.name, store_env="production")
            before_digest = compute_store_digest(os.path.join(prod_base, "store"))
            md_dir = os.path.join(REPO_ROOT, "tests/fixtures/k3/sample_md_pkg")

            propose_run(prod_base, md_dir, run_id="RUN-PROD-SIM-22")
            validate_run(prod_base, "RUN-PROD-SIM-22")
            approve_run(prod_base, "RUN-PROD-SIM-22", reviewer="qa_lead", decision="approved")

            with self.assertRaises(PermissionError) as ctx:
                commit_run(prod_base, "RUN-PROD-SIM-22")
            self.assertIn("SIMULATED_DATA_REJECTED", str(ctx.exception))
            self.assertEqual(compute_store_digest(os.path.join(prod_base, "store")), before_digest)
        finally:
            prod_tmp.cleanup()


    # ===== K3.1 Final Closure 5 Required Security Tests =====

    def test_k3_23_tampered_review_required_false_blocked(self):
        """1. 将 review_required 修改为 false 后尝试提交高风险变更 -> 独立重算风险并阻断，Store 不变"""
        md_dir = os.path.join(REPO_ROOT, "tests/fixtures/k3/sample_md_pkg")
        before_digest = compute_store_digest(os.path.join(self.base, "store"))
        propose_run(self.base, md_dir, run_id="RUN-TAMPER-RR-23")
        validate_run(self.base, "RUN-TAMPER-RR-23")

        # Tamper review_required to False and status to VALIDATED
        cs_path = os.path.join(self.base, "runs/RUN-TAMPER-RR-23/changeset.yaml")
        cs = _load_yaml(cs_path)
        cs["review_required"] = False
        cs["status"] = "VALIDATED"
        atomic_write_yaml(cs_path, cs)

        with self.assertRaises(PermissionError) as ctx:
            commit_run(self.base, "RUN-TAMPER-RR-23")
        self.assertIn("APPROVAL_REQUIRED", str(ctx.exception))
        self.assertEqual(compute_store_digest(os.path.join(self.base, "store")), before_digest)

    def test_k3_24_forged_approved_status_without_approval_blocked(self):
        """2. 无审批记录但将状态修改为 APPROVED -> 阻断，Store 不变"""
        md_dir = os.path.join(REPO_ROOT, "tests/fixtures/k3/sample_md_pkg")
        before_digest = compute_store_digest(os.path.join(self.base, "store"))
        propose_run(self.base, md_dir, run_id="RUN-FORGE-APPR-24")
        validate_run(self.base, "RUN-FORGE-APPR-24")

        # Forge APPROVED status without creating approval.yaml
        cs_path = os.path.join(self.base, "runs/RUN-FORGE-APPR-24/changeset.yaml")
        cs = _load_yaml(cs_path)
        cs["status"] = "APPROVED"
        atomic_write_yaml(cs_path, cs)

        with self.assertRaises(PermissionError) as ctx:
            commit_run(self.base, "RUN-FORGE-APPR-24")
        self.assertIn("APPROVAL_REQUIRED", str(ctx.exception))
        self.assertEqual(compute_store_digest(os.path.join(self.base, "store")), before_digest)

    def test_k3_25_study_candidate_assigned_entity_id_rejected(self):
        """3. 将 Study 候选分配为 Entity 类型 ID -> 校验阻断，Store 不变"""
        pkg_path = os.path.join(self.tmp.name, "new_study_25.json")
        _write_pkg(pkg_path, {
            "raw_id": "RAW-SIM-NEWSTD-25", "raw_version_id": "v1", "is_simulated": True,
            "source_meta": {"source_url": "https://example.org/std25", "source_type": "original_registry"},
            "time_meta": {"published_at": "2026-12-14"},
            "document": {"title": "New Study 25", "content": "Brand new study"},
            "study_mentions": [{"external_ids": [{"scheme": "NCT", "value": "NCT88888888", "match_status": "confirmed"}], "title": "Study 25"}],
        })
        propose_run(self.base, pkg_path, run_id="RUN-REGSTD-25")
        validate_run(self.base, "RUN-REGSTD-25")
        approve_run(self.base, "RUN-REGSTD-25", reviewer="qa_lead", decision="approved")
        commit_run(self.base, "RUN-REGSTD-25")

        std_cid = os.path.basename(glob.glob(os.path.join(self.base, "store/candidates/CAND-STD-*.yaml"))[0]).replace(".yaml", "")
        before_digest = compute_store_digest(os.path.join(self.base, "store"))

        propose_candidate_allocation(self.base, std_cid, "SCI-ENT-99", run_id="RUN-BADID-25")
        cs = validate_run(self.base, "RUN-BADID-25")
        self.assertEqual(cs["status"], "BLOCKED")
        self.assertTrue(any("ID_TYPE_MISMATCH" in e for e in cs["validation_errors"]))
        with self.assertRaises(PermissionError):
            commit_run(self.base, "RUN-BADID-25")
        self.assertEqual(compute_store_digest(os.path.join(self.base, "store")), before_digest)

    def test_k3_26_candidate_assigned_occupied_id_rejected(self):
        """4. 将候选对象分配至已占用 ID -> 校验阻断，Store 不变"""
        pkg_path = os.path.join(self.tmp.name, "new_ent_26.json")
        _write_pkg(pkg_path, {
            "raw_id": "RAW-SIM-NEWENT-26", "raw_version_id": "v1", "is_simulated": True,
            "source_meta": {"source_url": "https://example.org/ent26", "source_type": "institutional_announcement"},
            "time_meta": {"published_at": "2026-12-14"},
            "document": {"title": "New Entity 26", "content": "Brand new company"},
            "entity_mentions": [{"name": "新脑机公司26_SIM"}],
        })
        propose_run(self.base, pkg_path, run_id="RUN-REGENT-26")
        validate_run(self.base, "RUN-REGENT-26")
        approve_run(self.base, "RUN-REGENT-26", reviewer="qa_lead", decision="approved")
        commit_run(self.base, "RUN-REGENT-26")

        ent_cid = os.path.basename(glob.glob(os.path.join(self.base, "store/candidates/CAND-ENT-*.yaml"))[0]).replace(".yaml", "")
        before_digest = compute_store_digest(os.path.join(self.base, "store"))

        # SCI-ENT-01 is already occupied in store/entities/
        propose_candidate_allocation(self.base, ent_cid, "SCI-ENT-01", run_id="RUN-OCC-26")
        cs = validate_run(self.base, "RUN-OCC-26")
        self.assertEqual(cs["status"], "BLOCKED")
        self.assertTrue(any("ID_ALREADY_OCCUPIED" in e for e in cs["validation_errors"]))
        with self.assertRaises(PermissionError):
            commit_run(self.base, "RUN-OCC-26")
        self.assertEqual(compute_store_digest(os.path.join(self.base, "store")), before_digest)

    def test_k3_27_candidate_id_allocation_manifest_hash_consistency(self):
        """5. 候选 ID 分配后 Manifest 与 Store 哈希一致性检查"""
        pkg_path = os.path.join(self.tmp.name, "new_ent_27.json")
        _write_pkg(pkg_path, {
            "raw_id": "RAW-SIM-NEWENT-27", "raw_version_id": "v1", "is_simulated": True,
            "source_meta": {"source_url": "https://example.org/ent27", "source_type": "institutional_announcement"},
            "time_meta": {"published_at": "2026-12-14"},
            "document": {"title": "New Entity 27", "content": "Brand new company 27"},
            "entity_mentions": [{"name": "新脑机公司27_SIM"}],
        })
        propose_run(self.base, pkg_path, run_id="RUN-REGENT-27")
        validate_run(self.base, "RUN-REGENT-27")
        approve_run(self.base, "RUN-REGENT-27", reviewer="qa_lead", decision="approved")
        commit_run(self.base, "RUN-REGENT-27")

        ent_cid = os.path.basename(glob.glob(os.path.join(self.base, "store/candidates/CAND-ENT-*.yaml"))[0]).replace(".yaml", "")
        man_before = load_manifest(self.base)

        propose_candidate_allocation(self.base, ent_cid, "SCI-ENT-98", run_id="RUN-ALLOC-27")
        validate_run(self.base, "RUN-ALLOC-27")
        approve_run(self.base, "RUN-ALLOC-27", reviewer="qa_lead", decision="approved")
        res = commit_run(self.base, "RUN-ALLOC-27")
        self.assertEqual(res["status"], "COMMITTED")

        man_after = load_manifest(self.base)
        self.assertNotEqual(man_after["manifest_id"], man_before["manifest_id"])
        self.assertNotEqual(man_after["store_digest"], man_before["store_digest"])
        self.assertEqual(man_after["store_digest"], compute_store_digest(os.path.join(self.base, "store")))


if __name__ == "__main__":
    unittest.main()
