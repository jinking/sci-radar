import glob
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
import yaml

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(BASE_DIR, "src"))

from knowledge.adapters.idempotent_importer import run_idempotent_import
from knowledge.adapters.pilot_migrator import migrate_pilot_input
from knowledge.indexes.builder import build_pilot_indexes
from knowledge.validation.validate_k1 import validate_store


def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_jsonl(path):
    with open(path, "r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def sha256_file(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def load_yaml(path):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def save_yaml(path, data):
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


class TestK1PilotRegression(unittest.TestCase):
    def test_01_v21_baseline_44_integrity(self):
        bm = load_yaml(os.path.join(BASE_DIR, "baseline/v2.1/baseline_44_manifest.yaml"))
        self.assertEqual(bm["total_entities"], 44)
        self.assertEqual(bm["counts_by_type"], {"企业": 30, "医院": 10, "重点研究团队": 4})

        im = load_yaml(os.path.join(BASE_DIR, "imports/import_manifest.yaml"))
        self.assertEqual(im["summary"]["failed_pilot_docs"], 0)
        self.assertEqual(im["summary"]["failed_sheets"], 0)
        self.assertEqual(len(im["pilot_documents"]), 10)
        self.assertEqual(len(im["verification_sheets"]), 13)
        self.assertEqual(len(im["full_documents"]), 44)

    def test_02_deterministic_validation_passes(self):
        report = validate_store(BASE_DIR, snapshots_base_dir=BASE_DIR)
        self.assertEqual(report["status"], "PASSED", msg=f"Errors: {report['errors']}")
        self.assertEqual(report["error_count"], 0)
        self.assertTrue(all(c["status"] == "PASSED" for c in report["checks"]))

    def test_03_case_xs228_001_cross_entity_dedup(self):
        cases = load_jsonl(os.path.join(BASE_DIR, "indexes/cases.jsonl"))
        xs = [c for c in cases if c["case_id"] == "CASE-XS228-001"]
        self.assertEqual(len(xs), 1)
        self.assertEqual(xs[0]["unique_case_count"], 1)
        self.assertEqual(set(xs[0]["entity_ids"]), {"SCI-ENT-23", "SCI-HOS-04", "SCI-TEAM-03"})

        entities = load_jsonl(os.path.join(BASE_DIR, "indexes/entities.jsonl"))
        for eid in ("SCI-ENT-23", "SCI-HOS-04", "SCI-TEAM-03"):
            ent = next(e for e in entities if e["entity_id"] == eid)
            self.assertIn("CASE-XS228-001", ent["case_ids"])

    def test_04_neo_confirmatory_vs_exploratory_and_laoyang_isolation(self):
        studies = load_jsonl(os.path.join(BASE_DIR, "indexes/studies.jsonl"))
        s_ids = {s["study_id"] for s in studies}
        self.assertIn("STD-NCT06990412", s_ids)
        self.assertIn("STD-NCT05920174", s_ids)

        cases = load_jsonl(os.path.join(BASE_DIR, "indexes/cases.jsonl"))
        xw = next(c for c in cases if c["case_id"] == "CASE-NEO-XW-LAOYANG-P01")
        hs = next(c for c in cases if c["case_id"] == "CASE-NEO-HS-LAOYANG-61Y")
        self.assertEqual(xw["study_id"], "STD-NCT05920174")
        self.assertEqual(hs["study_id"], "STD-NCT06990412")
        self.assertNotEqual(xw["case_id"], hs["case_id"])

    def test_05_shenfu_poc_vs_gcp_isolation(self):
        studies = load_jsonl(os.path.join(BASE_DIR, "indexes/studies.jsonl"))
        poc = next(s for s in studies if s["study_id"] == "STD-CHICTR2500095359")
        gcp = next(s for s in studies if s["study_id"] == "STD-SHENFU-BSI-GCP-2026")
        self.assertEqual(poc["identity_status"], "confirmed")
        self.assertEqual(gcp["identity_status"], "pending_registration")
        self.assertEqual(poc["sample_size"]["enrolled"], 4)
        self.assertIsNone(gcp["sample_size"]["enrolled"])
        self.assertEqual(gcp["sample_size_states"]["enrolled"], "Pending")
        self.assertNotEqual(poc["study_id"], gcp["study_id"])

    def test_06_cofun_sponsor_conflict_preserved(self):
        cf = load_yaml(os.path.join(BASE_DIR, "store/conflicts/CONF-COFUN-SPONSOR-001.yaml"))
        self.assertEqual(cf["status"], "open")
        self.assertEqual(cf["target_ref"], "STD-NCT04969042")
        self.assertEqual(len(cf["claims"]), 2)
        ev_ids = {c["evidence_id"] for c in cf["claims"]}
        self.assertEqual(ev_ids, {"EVID-K1-PMID42209714", "EVID-K1-NCT04969042"})

        pending = load_jsonl(os.path.join(BASE_DIR, "indexes/pending.jsonl"))
        self.assertTrue(any(p["target_id"] == "CONF-COFUN-SPONSOR-001" and p["verification_status"] == "conflict_open" for p in pending))

    def test_07_negative_rules_and_index_idempotency(self):
        studies = load_jsonl(os.path.join(BASE_DIR, "indexes/studies.jsonl"))
        crest = next(s for s in studies if s["study_id"] == "STD-NCT07964788")
        self.assertEqual(crest["sample_size"]["planned"], 13)
        self.assertIsNone(crest["sample_size"]["enrolled"])
        self.assertIsNone(crest["sample_size"]["efficacy_analysis"])

        # Index builds must not modify the restored production baseline.
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(os.path.join(BASE_DIR, "store"), os.path.join(tmp, "store"))
            idx_files = ["entities.jsonl", "studies.jsonl", "cases.jsonl", "evidence.jsonl", "pending.jsonl"]
            build_pilot_indexes(tmp)
            hashes_1 = {fn: sha256_file(os.path.join(tmp, "indexes", fn)) for fn in idx_files}
            build_pilot_indexes(tmp)
            hashes_2 = {fn: sha256_file(os.path.join(tmp, "indexes", fn)) for fn in idx_files}
            self.assertEqual(hashes_1, hashes_2)

    def test_08_abnormal_inputs_fail_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)

            dup_case = os.path.join(tmp_kb, "store/cases/CASE-XS228-001-DUP.yaml")
            shutil.copy(os.path.join(tmp_kb, "store/cases/CASE-XS228-001.yaml"), dup_case)
            rep_dup = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(rep_dup["status"], "FAILED")
            self.assertTrue(any("[ID_DUPLICATE]" in e for e in rep_dup["errors"]))
            os.remove(dup_case)

            rel_path = os.path.join(tmp_kb, "store/relations/REL-XS228-01.yaml")
            rel = load_yaml(rel_path)
            orig_role = rel["entity_role"]
            rel["entity_role"] = "非法自定义角色"
            save_yaml(rel_path, rel)
            rep_role = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(rep_role["status"], "FAILED")
            self.assertTrue(any("[ENUM]" in e for e in rep_role["errors"]))
            rel["entity_role"] = orig_role
            save_yaml(rel_path, rel)

            rel = load_yaml(rel_path)
            rel["to_ref"] = "STD-NONEXISTENT-999"
            save_yaml(rel_path, rel)
            rep_fk = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(rep_fk["status"], "FAILED")
            self.assertTrue(any("[FK]" in e for e in rep_fk["errors"]))

    def test_09_abnormal_study_references_nonexistent_fact(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)
            st_path = os.path.join(tmp_kb, "store/studies/STD-NCT06976229.yaml")
            st = load_yaml(st_path)
            st["fact_ids"].append("FACT-NONEXISTENT-999")
            save_yaml(st_path, st)

            rep = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(rep["status"], "FAILED")
            self.assertTrue(any("[FK]" in e and "FACT-NONEXISTENT-999" in e for e in rep["errors"]))

    def test_10_abnormal_huashan_laoyang_in_exploratory_study(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)
            cs_path = os.path.join(tmp_kb, "store/cases/CASE-NEO-HS-LAOYANG-61Y.yaml")
            cs = load_yaml(cs_path)
            cs["study_id"] = "STD-NCT05920174"
            save_yaml(cs_path, cs)

            rep = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(rep["status"], "FAILED")
            self.assertTrue(any("[REGRESSION]" in e and "CASE-NEO-HS-LAOYANG-61Y" in e for e in rep["errors"]))

    def test_11_abnormal_conflict_references_nonexistent_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)
            cf_path = os.path.join(tmp_kb, "store/conflicts/CONF-COFUN-SPONSOR-001.yaml")
            cf = load_yaml(cf_path)
            cf["claims"][0]["evidence_id"] = "EVID-NONEXISTENT-999"
            save_yaml(cf_path, cf)

            rep = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(rep["status"], "FAILED")
            self.assertTrue(any("[FK]" in e and "EVID-NONEXISTENT-999" in e for e in rep["errors"]))

    def test_12_abnormal_unknown_gcp_enrolled_encoded_as_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)
            st_path = os.path.join(tmp_kb, "store/studies/STD-SHENFU-BSI-GCP-2026.yaml")
            st = load_yaml(st_path)
            st["sample_size"]["enrolled"] = 0
            save_yaml(st_path, st)

            rep = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(rep["status"], "FAILED")
            self.assertTrue(any("[ZERO_VS_MISSING]" in e for e in rep["errors"]))

    def test_13_abnormal_evidence_illegal_source_type(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)
            ev_path = os.path.join(tmp_kb, "store/evidence/EVID-K1-NCT06976229.yaml")
            ev = load_yaml(ev_path)
            ev["source_type"] = "unverified_rumor_blog"
            save_yaml(ev_path, ev)

            rep = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(rep["status"], "FAILED")
            self.assertTrue(any("[ENUM]" in e and "source_type" in e for e in rep["errors"]))

    def test_14_abnormal_fact_empty_evidence_refs(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)
            ft_path = os.path.join(tmp_kb, "store/facts/FACT-COFUN-MSE.yaml")
            ft = load_yaml(ft_path)
            ft["fact_evidences"] = []
            save_yaml(ft_path, ft)

            rep = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(rep["status"], "FAILED")
            self.assertTrue(any("[FACT_NO_EVIDENCE]" in e for e in rep["errors"]))

    def test_15_abnormal_two_studies_same_confirmed_reg_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)
            st_path = os.path.join(tmp_kb, "store/studies/STD-NCT07964788.yaml")
            st = load_yaml(st_path)
            st["external_ids"].append({"scheme": "NCT", "value": "NCT04969042", "match_status": "confirmed"})
            save_yaml(st_path, st)

            rep = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(rep["status"], "FAILED")
            self.assertTrue(any("[UNIQUE_REG_ID]" in e for e in rep["errors"]))

    def test_16_missing_snapshots_not_executed_and_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)
            shutil.rmtree(os.path.join(tmp_kb, "snapshots"))

            rep = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(rep["status"], "FAILED")
            statuses = {c["check"]: c["status"] for c in rep["checks"]}
            self.assertEqual(statuses["pilot_document_hashes"], "NOT_EXECUTED")
            self.assertEqual(statuses["verification_sheet_and_shared_snapshots"], "NOT_EXECUTED")
            self.assertTrue(any("[NOT_EXECUTED]" in e for e in rep["errors"]))

    def test_17_duplicate_import_and_projection_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)

            im_path = os.path.join(tmp_kb, "imports/import_manifest.yaml")
            im = load_yaml(im_path)
            im["pilot_documents"].append(dict(im["pilot_documents"][0]))
            save_yaml(im_path, im)

            rep_dup = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(rep_dup["status"], "FAILED")
            self.assertTrue(any("[DUPLICATE_IMPORT]" in e for e in rep_dup["errors"]))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)
            st_path = os.path.join(tmp_kb, "store/studies/STD-SHENFU-BSI-GCP-2026.yaml")
            st = load_yaml(st_path)
            st["sample_size"]["enrolled"] = 4
            save_yaml(st_path, st)

            rep_proj = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(rep_proj["status"], "FAILED")
            self.assertTrue(any("[PROJECTION_MISMATCH]" in e for e in rep_proj["errors"]))

    def test_18_atomic_facts_and_knowledge_import_idempotency(self):
        for fid in ("FACT-XS228-001-D360-STAND", "FACT-XS228-001-D360-WALK", "FACT-XS228-001-D360-SAE"):
            ft = load_yaml(os.path.join(BASE_DIR, f"store/facts/{fid}.yaml"))
            self.assertIn("FACT-XS228-001-D360", ft.get("historical_fact_ids", []))
            self.assertIsInstance(ft.get("measurement_conditions"), dict)
        self.assertFalse(os.path.exists(os.path.join(BASE_DIR, "store/facts/FACT-XS228-001-D360.yaml")))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)
            h1 = run_idempotent_import(tmp_kb)
            h2 = run_idempotent_import(tmp_kb)
            self.assertEqual(h1, h2)

    # --- K2-Preflight New Tests (19 - 26) ---

    def test_19_abnormal_case_followup_contradicts_fact(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)
            cs_path = os.path.join(tmp_kb, "store/cases/CASE-XS228-001.yaml")
            cs = load_yaml(cs_path)
            cs["follow_up"]["items"]["FACT-XS228-001-D360-STAND"]["value"] = "人工篡改矛盾结论"
            save_yaml(cs_path, cs)

            rep = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(rep["status"], "FAILED")
            self.assertTrue(any("[CASE_FACT_CONTRADICTION]" in e for e in rep["errors"]))

    def test_20_abnormal_cases_index_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)
            os.remove(os.path.join(tmp_kb, "indexes/cases.jsonl"))

            rep = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(rep["status"], "FAILED")
            self.assertTrue(any("[INDEX_MISSING]" in e and "cases.jsonl" in e for e in rep["errors"]))
            self.assertTrue(os.path.exists(os.path.join(tmp_kb, "indexes/cases.jsonl")) is False)

    def test_21_abnormal_studies_index_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)
            with open(os.path.join(tmp_kb, "indexes/studies.jsonl"), "w", encoding="utf-8") as f:
                f.write("")

            rep = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(rep["status"], "FAILED")
            self.assertTrue(any("[INDEX_EMPTY]" in e and "studies.jsonl" in e for e in rep["errors"]))

    def test_22_abnormal_pending_evidence_supports_deterministic_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)
            ft_path = os.path.join(tmp_kb, "store/facts/FACT-CREST-ENROLLED-ZERO.yaml")
            ft = load_yaml(ft_path)
            # Construct an invalid numeric claim only inside the temporary copy.
            self.assertEqual(ft["value_state"], "NR")
            ft["value"] = 0
            ft["value_state"] = "numeric_or_text"
            ft["verification_status"] = "pending"
            ft["fact_evidences"][0]["source_support_status"] = "Pending"
            save_yaml(ft_path, ft)

            rep = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(rep["status"], "FAILED")
            self.assertTrue(any("[PENDING_EVIDENCE_ZERO]" in e for e in rep["errors"]))

    def test_23_abnormal_fact_duplicate_semantic_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)
            ft = load_yaml(os.path.join(tmp_kb, "store/facts/FACT-COFUN-PLANNED.yaml"))
            ft["fact_id"] = "FACT-COFUN-PLANNED-DUP"
            save_yaml(os.path.join(tmp_kb, "store/facts/FACT-COFUN-PLANNED-DUP.yaml"), ft)

            rep = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(rep["status"], "FAILED")
            self.assertTrue(any("[FACT_SEMANTIC_KEY_DUPLICATE]" in e for e in rep["errors"]))

    def test_24_abnormal_relation_wrong_entity_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)
            rel_path = os.path.join(tmp_kb, "store/relations/REL-XS228-01.yaml")
            rel = load_yaml(rel_path)
            # Flip direction: Study -> Entity for participates_in_study
            rel["from_ref"], rel["to_ref"] = rel["to_ref"], rel["from_ref"]
            save_yaml(rel_path, rel)

            rep = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(rep["status"], "FAILED")
            self.assertTrue(any("[REL_DIRECTION]" in e for e in rep["errors"]))

    def test_25_migrator_empty_store_first_import_and_repeat_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)
            shutil.rmtree(os.path.join(tmp_kb, "store"))
            shutil.rmtree(os.path.join(tmp_kb, "indexes"))

            input_path = os.path.join(tmp_kb, "imports/pilot_migration_input.json")
            # 1. First import from empty store
            rep1 = migrate_pilot_input(tmp_kb, input_path)
            self.assertEqual(rep1["summary"]["created"], 116)
            self.assertEqual(rep1["summary"]["unchanged_idempotent"], 0)
            self.assertEqual(rep1["summary"]["conflict_detected"], 0)
            self.assertTrue(all("source_ref" in r and "status" in r for r in rep1["records"]))

            # Build indexes and validate full store
            counts = build_pilot_indexes(tmp_kb)
            self.assertEqual(counts, {"entities": 10, "studies": 8, "cases": 6, "evidence": 16, "pending": 24})
            audit1 = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(audit1["status"], "PASSED", msg=f"Errors: {audit1['errors']}")

            # 2. Second identical import -> zero new creations, zero duplicates
            rep2 = migrate_pilot_input(tmp_kb, input_path)
            self.assertEqual(rep2["summary"]["created"], 0)
            self.assertEqual(rep2["summary"]["unchanged_idempotent"], 116)
            self.assertEqual(rep2["summary"]["conflict_detected"], 0)

            audit2 = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(audit2["status"], "PASSED")
            self.assertEqual(audit2["counts"], audit1["counts"])

    def test_26_migrator_incremental_new_source_and_semantic_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)

            inc_bundle = {
                "migration_batch_id": "MIG-INCREMENTAL-TEST-002",
                "evidence": [
                    {
                        "evidence_id": "EVID-K2-PREFLIGHT-NEW",
                        "raw_id": None,
                        "raw_version_id": None,
                        "raw_availability": "missing",
                        "source_url": "https://example.org/new-source",
                        "source_type": "institutional_announcement",
                        "source_authority": "测试新增来源",
                        "content_evidence_type": "followup_note",
                        "source_date": "2026-12-14",
                        "locator": {"section": "test", "page": None, "table": None, "figure": None, "paragraph": None},
                        "excerpt": "新增来源测试摘录",
                        "provenance_group_id": "PG-TEST-01",
                        "access_status": "legacy_url_only",
                        "verified_at": "2026-12-14",
                        "_source_ref": {"source_id": "NEW-SRC-01"},
                    }
                ],
                "facts": [
                    # Conflicting value on existing semantic_key -> must generate Conflict, NOT overwrite!
                    {
                        "fact_id": "FACT-COFUN-PLANNED-CONFLICT",
                        "revision": 2,
                        "subject_ref": "STD-NCT04969042",
                        "predicate": "planned_enrollment",
                        "value": 12,
                        "value_state": "numeric_or_text",
                        "unit": "participants",
                        "context": {"species": "human", "condition": "chronic_sci", "analysis_set": "planned_protocol", "timepoint": "registration"},
                        "effective_at": "2026-12-14",
                        "verification_status": "pending",
                        "semantic_key": "STD-NCT04969042|planned_enrollment|registration",
                        "fact_evidences": [
                            {
                                "evidence_id": "EVID-K2-PREFLIGHT-NEW",
                                "source_support_status": "部分支持",
                                "support_note": "模拟冲突来源声称12例",
                                "verified_at": "2026-12-14",
                            }
                        ],
                        "_source_ref": {"source_id": "NEW-SRC-01"},
                    }
                ],
            }
            inc_path = os.path.join(tmp_kb, "imports/inc_test.json")
            with open(inc_path, "w", encoding="utf-8") as f:
                json.dump(inc_bundle, f, ensure_ascii=False, indent=2)

            rep = migrate_pilot_input(tmp_kb, inc_path)
            self.assertEqual(rep["summary"]["created"], 1)  # EVID-K2-PREFLIGHT-NEW
            self.assertEqual(rep["summary"]["conflict_detected"], 1)
            # Original FACT-COFUN-PLANNED must remain 10 (not silently overwritten!)
            orig_fact = load_yaml(os.path.join(tmp_kb, "store/facts/FACT-COFUN-PLANNED.yaml"))
            self.assertEqual(orig_fact["value"], 10)
            # A new Conflict file must exist and pass validation
            build_pilot_indexes(tmp_kb)
            audit = validate_store(tmp_kb, snapshots_base_dir=tmp_kb)
            self.assertEqual(audit["status"], "PASSED", msg=f"Errors: {audit['errors']}")
            expected_cf = len([fn for fn in os.listdir(os.path.join(BASE_DIR, "store/conflicts")) if fn.endswith(".yaml")]) + 1
            self.assertEqual(audit["counts"]["Conflict"], expected_cf)


    def test_27_same_semantic_key_same_value_appends_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)
            inc_bundle = {
                "migration_batch_id": "MIG-PREFLIGHT-FIX1",
                "evidence": [
                    {
                        "evidence_id": "EVID-K2-APPEND-SRC",
                        "raw_id": None,
                        "raw_version_id": None,
                        "raw_availability": "missing",
                        "source_url": "https://example.org/append-src",
                        "source_type": "original_paper",
                        "source_authority": "追加佐证论文",
                        "content_evidence_type": "study_design",
                        "source_date": "2026-12-14",
                        "locator": {"section": "Methods", "page": None, "table": None, "figure": None, "paragraph": None},
                        "excerpt": "Confirming planned enrollment = 10",
                        "provenance_group_id": "PG-APPEND-01",
                        "access_status": "legacy_url_only",
                        "verified_at": "2026-12-14",
                        "_source_ref": {"source_id": "APPEND-SRC-01"},
                    }
                ],
                "facts": [
                    {
                        "fact_id": "FACT-COFUN-PLANNED-ALT",
                        "revision": 1,
                        "subject_ref": "STD-NCT04969042",
                        "predicate": "planned_enrollment",
                        "value": 10,
                        "value_state": "numeric_or_text",
                        "unit": "participants",
                        "context": {"species": "human", "condition": "chronic_sci", "analysis_set": "planned_protocol", "timepoint": "registration"},
                        "effective_at": "2026-12-14",
                        "verification_status": "verified",
                        "semantic_key": "STD-NCT04969042|planned_enrollment|registration",
                        "fact_evidences": [
                            {
                                "evidence_id": "EVID-K2-APPEND-SRC",
                                "source_support_status": "直接支持",
                                "support_note": "论文佐证计划10例",
                                "verified_at": "2026-12-14",
                            }
                        ],
                        "_source_ref": {"source_id": "APPEND-SRC-01"},
                    }
                ],
            }
            inc_path = os.path.join(tmp_kb, "imports/inc_append.json")
            with open(inc_path, "w", encoding="utf-8") as f:
                json.dump(inc_bundle, f, ensure_ascii=False, indent=2)

            rep = migrate_pilot_input(tmp_kb, inc_path)
            self.assertEqual(rep["summary"]["updated"], 1)
            # Only 1 Fact exists for that semantic_key, with both evidences deduplicated-appended
            self.assertFalse(os.path.exists(os.path.join(tmp_kb, "store/facts/FACT-COFUN-PLANNED-ALT.yaml")))
            orig_fact = load_yaml(os.path.join(tmp_kb, "store/facts/FACT-COFUN-PLANNED.yaml"))
            ev_ids = [fe["evidence_id"] for fe in orig_fact["fact_evidences"]]
            self.assertEqual(ev_ids, ["EVID-K1-NCT04969042", "EVID-K2-APPEND-SRC"])

            # Repeat same import -> unchanged_idempotent, no duplicate evidence
            rep2 = migrate_pilot_input(tmp_kb, inc_path)
            self.assertEqual(rep2["summary"]["updated"], 0)
            self.assertEqual(rep2["summary"]["unchanged_idempotent"], 2)

    def test_28_same_semantic_key_consecutive_conflicts_preserve_all_claims(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_kb = os.path.join(tmp, "kb")
            shutil.copytree(BASE_DIR, tmp_kb)
            # Round 1 conflict (value=12)
            inc1 = {
                "migration_batch_id": "MIG-CONF-R1",
                "evidence": [
                    {
                        "evidence_id": "EVID-K2-CONF-R1",
                        "raw_id": None,
                        "raw_version_id": None,
                        "raw_availability": "missing",
                        "source_url": "https://example.org/conf-r1",
                        "source_type": "media_report",
                        "source_authority": "媒体口径1",
                        "content_evidence_type": "news",
                        "source_date": "2026-12-14",
                        "locator": {"section": "body", "page": None, "table": None, "figure": None, "paragraph": None},
                        "excerpt": "Claim 12",
                        "provenance_group_id": "PG-CONF-R1",
                        "access_status": "legacy_url_only",
                        "verified_at": "2026-12-14",
                    }
                ],
                "facts": [
                    {
                        "fact_id": "FACT-COFUN-PLANNED-R1",
                        "revision": 2,
                        "subject_ref": "STD-NCT04969042",
                        "predicate": "planned_enrollment",
                        "value": 12,
                        "value_state": "numeric_or_text",
                        "unit": "participants",
                        "context": {"species": "human"},
                        "effective_at": "2026-12-14",
                        "verification_status": "pending",
                        "semantic_key": "STD-NCT04969042|planned_enrollment|registration",
                        "fact_evidences": [{"evidence_id": "EVID-K2-CONF-R1", "source_support_status": "部分支持", "support_note": "R1", "verified_at": "2026-12-14"}],
                    }
                ],
            }
            p1 = os.path.join(tmp_kb, "imports/inc_r1.json")
            with open(p1, "w", encoding="utf-8") as f:
                json.dump(inc1, f, ensure_ascii=False, indent=2)
            migrate_pilot_input(tmp_kb, p1)

            # Round 2 consecutive conflict (value=15)
            inc2 = {
                "migration_batch_id": "MIG-CONF-R2",
                "evidence": [
                    {
                        "evidence_id": "EVID-K2-CONF-R2",
                        "raw_id": None,
                        "raw_version_id": None,
                        "raw_availability": "missing",
                        "source_url": "https://example.org/conf-r2",
                        "source_type": "institutional_announcement",
                        "source_authority": "机构口径2",
                        "content_evidence_type": "news",
                        "source_date": "2026-12-14",
                        "locator": {"section": "body", "page": None, "table": None, "figure": None, "paragraph": None},
                        "excerpt": "Claim 15",
                        "provenance_group_id": "PG-CONF-R2",
                        "access_status": "legacy_url_only",
                        "verified_at": "2026-12-14",
                    }
                ],
                "facts": [
                    {
                        "fact_id": "FACT-COFUN-PLANNED-R2",
                        "revision": 3,
                        "subject_ref": "STD-NCT04969042",
                        "predicate": "planned_enrollment",
                        "value": 15,
                        "value_state": "numeric_or_text",
                        "unit": "participants",
                        "context": {"species": "human"},
                        "effective_at": "2026-12-14",
                        "verification_status": "pending",
                        "semantic_key": "STD-NCT04969042|planned_enrollment|registration",
                        "fact_evidences": [{"evidence_id": "EVID-K2-CONF-R2", "source_support_status": "部分支持", "support_note": "R2", "verified_at": "2026-12-14"}],
                    }
                ],
            }
            p2 = os.path.join(tmp_kb, "imports/inc_r2.json")
            with open(p2, "w", encoding="utf-8") as f:
                json.dump(inc2, f, ensure_ascii=False, indent=2)
            migrate_pilot_input(tmp_kb, p2)

            sem_hash = hashlib.sha256("STD-NCT04969042|planned_enrollment|registration".encode("utf-8")).hexdigest()[:8].upper()
            cf = load_yaml(os.path.join(tmp_kb, f"store/conflicts/CONF-SEM-{sem_hash}.yaml"))
            claim_vals = {c["claim_value"] for c in cf["claims"]}
            self.assertEqual(claim_vals, {"10", "12", "15"})
            self.assertEqual(set(cf["evidence_ids"]), {"EVID-K1-NCT04969042", "EVID-K2-CONF-R1", "EVID-K2-CONF-R2"})


    def test_29_full_library_44_entities_and_scope_full_audit(self):
        report = validate_store(BASE_DIR, snapshots_base_dir=BASE_DIR, scope="full")
        self.assertEqual(report["status"], "PASSED", msg=f"Errors: {report['errors']}")
        self.assertEqual(report["counts"]["Entity"], load_yaml(os.path.join(BASE_DIR, "store", "manifest.yaml"))["store_counts"]["Entity"])
        # The frozen historical inventory remains a separate 44-entity check.
        frozen = load_yaml(os.path.join(BASE_DIR, "baseline/v2.1/baseline_44_manifest.yaml"))
        self.assertEqual(frozen["total_entities"], 44)
        self.assertGreaterEqual(report["counts"]["Study"], 100)
        self.assertGreaterEqual(report["counts"]["Case"], 13)
        self.assertGreaterEqual(report["counts"]["Conflict"], 6)

    def test_30_full_library_cross_batch_dedup_and_conflicts(self):
        studies = load_jsonl(os.path.join(BASE_DIR, "indexes/studies.jsonl"))
        s_map = {s["study_id"]: s for s in studies}
        self.assertIn("STD-NCT06881134", s_map)
        self.assertIn("STD-XZDNMGCP001", s_map)
        self.assertIn("STD-NCT07784088", s_map)
        self.assertIn("STD-ZJU2-EES-2025", s_map)
        self.assertIn("STD-ANGELL-SCI-2026", s_map)
        # Confirmed cross-batch participants for STD-NCT06881134 (Xuanwu + Rishena)
        nct688_eids = {p["entity_id"] for p in s_map["STD-NCT06881134"]["participants"]}
        self.assertTrue({"SCI-HOS-01", "SCI-ENT-09"} <= nct688_eids)

        cases = load_jsonl(os.path.join(BASE_DIR, "indexes/cases.jsonl"))
        c_ids = {c["case_id"] for c in cases}
        for req_cid in ("CASE-XS228-001", "CASE-SCS-EXS-001", "CASE-ZHIMING-001", "CASE-STIMO-BSI-001", "CASE-LEAP-XIAOKAI-01", "CASE-ZJU2-EES-01", "CASE-ZBZ-ZH-01"):
            self.assertIn(req_cid, c_ids)

    def test_31_full_library_migration_idempotency(self):
        with tempfile.TemporaryDirectory() as tmp_kb:
            for sub in ("store", "config", "baseline", "imports"):
                shutil.copytree(os.path.join(BASE_DIR, sub), os.path.join(tmp_kb, sub))
            rep = migrate_pilot_input(tmp_kb, os.path.join(BASE_DIR, "imports/full_migration_input.json"))
            self.assertEqual(rep["summary"]["created"], 0)
            self.assertEqual(rep["summary"]["conflict_detected"], 0)
            self.assertEqual(rep["summary"]["unchanged_idempotent"], rep["total_processed"])
            vrep = validate_store(tmp_kb, snapshots_base_dir=BASE_DIR, check_indexes=False, scope="full")
            self.assertEqual(vrep["status"], "PASSED", msg=f"Errors: {vrep['errors']}")


    def test_32_k21_regulatory_events_not_clinical_trial(self):
        studies = load_jsonl(os.path.join(BASE_DIR, "indexes/studies.jsonl"))
        s_titles = " ".join(s["title"] for s in studies)
        for bad_kw in ("国械注准20253071815", "孤儿药认定", "突破性疗法认定", "医保乙类", "融资金额"):
            self.assertNotIn(bad_kw, s_titles)
        evts = [load_yaml(fp) for fp in glob.glob(os.path.join(BASE_DIR, "store/events/*.yaml"))]
        evt_types = {e["event_type"] for e in evts}
        self.assertIn("regulatory_event", evt_types)

    def test_33_k21_negative_search_not_real_study(self):
        studies = load_jsonl(os.path.join(BASE_DIR, "indexes/studies.jsonl"))
        for s in studies:
            self.assertNotIn("否定性检索", s["title"])
            self.assertNotIn("NEG-", s["study_id"])

    def test_34_k21_summary_rows_not_in_facts_or_reconciliation(self):
        rec = load_json(os.path.join(BASE_DIR, "imports/full_input_reconciliation.json"))
        self.assertEqual(rec["three_distinct_metrics"]["2_structured_sheet_business_migration"]["excluded_summary_rows"], 4)
        for fp in glob.glob(os.path.join(BASE_DIR, "store/facts/*.yaml")):
            ft = load_yaml(fp)
            self.assertNotIn("关键数字条目总数", str(ft.get("value")))
            self.assertNotIn("完全核实数", str(ft.get("value")))

    def test_35_k21_heterogeneous_sheet_header_mapping_23_26(self):
        clog = load_json(os.path.join(BASE_DIR, "imports/k2_1_correction_log.json"))
        samples = clog["k2_02_fixed_regression_samples"]
        for nid in ("NUM-B07-04", "NUM-B07-07", "NUM-B06-03", "NUM-B06-10"):
            self.assertIn(nid, samples)
        self.assertEqual(samples["NUM-B06-03"]["entity_id"], "SCI-ENT-03")
        self.assertEqual(samples["NUM-B06-10"]["entity_id"], "SCI-ENT-14")
        self.assertEqual(samples["NUM-B07-04"]["entity_id"], "SCI-ENT-17")
        self.assertEqual(samples["NUM-B07-07"]["entity_id"], "SCI-ENT-19")
        f_b0603 = load_yaml(os.path.join(BASE_DIR, "store/facts/FACT-K21-NUM-B06-03.yaml"))
        self.assertEqual(f_b0603["value"], 1)

    def test_36_k21_in_vitro_and_animal_not_labeled_human(self):
        f_invitro = load_yaml(os.path.join(BASE_DIR, "store/facts/FACT-K21-NUM-B07-04-WEEKS.yaml"))
        self.assertEqual(f_invitro["context"]["species"], "in_vitro")
        self.assertEqual(f_invitro["verification_status"], "isolated_preclinical")
        f_animal = load_yaml(os.path.join(BASE_DIR, "store/facts/FACT-K21-NUM-B07-07-N.yaml"))
        self.assertEqual(f_animal["context"]["species"], "animal")
        self.assertEqual(f_animal["verification_status"], "isolated_preclinical")

    def test_37_k21_multi_metric_decomposed_to_atomic_facts(self):
        for fid in ("FACT-K21-NUM-B06-10-IMPLANTATION", "FACT-K21-NUM-B06-10-REMOVAL", "FACT-K21-NUM-B06-10-ADAPTATION", "FACT-K21-NUM-B07-04-WEEKS", "FACT-K21-NUM-B07-04-SIZE"):
            self.assertTrue(os.path.exists(os.path.join(BASE_DIR, f"store/facts/{fid}.yaml")), f"Missing {fid}")
        hmap = load_json(os.path.join(BASE_DIR, "imports/k2_1_historical_id_mapping.json"))
        self.assertGreater(len(hmap["study_reclassifications"]), 10)
        self.assertGreater(len(hmap["fact_decompositions"]), 50)

    def test_38_k21_duplicate_inputs_have_target_record_id(self):
        rec = load_json(os.path.join(BASE_DIR, "imports/full_input_reconciliation.json"))
        dups = [r for r in rec["records"] if r["status"] == "duplicate"]
        self.assertGreater(len(dups), 0)
        for d in dups:
            self.assertTrue(bool(d.get("target_record_id")), f"Duplicate record missing target_record_id: {d}")

    def test_39_k21_three_metrics_computed_from_real_business_rows(self):
        rec = load_json(os.path.join(BASE_DIR, "imports/full_input_reconciliation.json"))
        m = rec["three_distinct_metrics"]
        self.assertIn("1_source_file_archival_coverage", m)
        self.assertIn("2_structured_sheet_business_migration", m)
        self.assertIn("3_body_and_worksheet_content_processing", m)
        self.assertIn("4_atomic_fact_verification_pass_rate", m)


    def test_40_no_mixed_text_masquerading_as_atomic_verified_metric(self):
        for fp in glob.glob(os.path.join(BASE_DIR, "store/facts/*.yaml")):
            ft = load_yaml(fp)
            self.assertNotEqual(ft.get("predicate"), "atomic_verified_metric", f"Unsplit predicate found in {ft['fact_id']}")
        cand = load_json(os.path.join(BASE_DIR, "imports/candidate_facts_queue.json"))
        self.assertGreater(cand["total_candidates"], 50)
        for item in cand["items"]:
            ft = load_yaml(os.path.join(BASE_DIR, f"store/facts/{item['fact_id']}.yaml"))
            self.assertEqual(ft["verification_status"], "pending")
            self.assertEqual(ft["value_state"], "Pending")
            self.assertTrue(bool(ft.get("candidate_value")))

    def test_41_shenfu_14_row26_gcp_maps_to_gcp_not_poc(self):
        rec = load_json(os.path.join(BASE_DIR, "imports/full_input_reconciliation.json"))
        row26 = next(r for r in rec["records"] if "14_b03_numbers.xlsx" in r["source"] and r["row_num"] == 26)
        self.assertEqual(row26["status"], "duplicate")
        self.assertEqual(row26["target_record_id"], "FACT-BSI-GCP-ENROLLED-PENDING")
        self.assertEqual(row26.get("target_study_id"), "STD-SHENFU-BSI-GCP-2026")

    def test_42_hardware_engineering_not_clinical_trial(self):
        studies = load_jsonl(os.path.join(BASE_DIR, "indexes/studies.jsonl"))
        for s in studies:
            if s["study_type"] == "clinical_trial":
                self.assertNotIn("ASIC硬件论文", s["title"])
                self.assertNotIn("原理样机", s["title"])

    def test_43_honest_reconciliation_and_no_hardcoded_nct06881134(self):
        ppq = load_json(os.path.join(BASE_DIR, "imports/pending_processing_queue.json"))
        self.assertEqual(ppq["total_pending_processing"], 51)
        dedup_items = [x for x in ppq["items"] if x["content_type"] == "cross_batch_dedup_worksheet"]
        self.assertEqual(len(dedup_items), 5)
        for d in dedup_items:
            self.assertEqual(d["processing_status"], "pending_processing")
            self.assertNotIn("target_record_id", d)

class ResourceReleaseTests(unittest.TestCase):
    def test_load_json_closes_stream(self):
        import io
        from unittest.mock import patch
        stream = io.StringIO('{"value": 1}')
        with patch("builtins.open", return_value=stream):
            self.assertEqual(load_json("fixture.json"), {"value": 1})
        self.assertTrue(stream.closed)

if __name__ == "__main__":
    unittest.main(verbosity=2)
