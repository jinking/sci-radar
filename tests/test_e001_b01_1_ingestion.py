import hashlib
import json
import os
import shutil
import tempfile
import unittest
import yaml

from knowledge.changeset.manager import (
    approve_run,
    commit_run,
    propose_candidate_allocation,
    propose_operations_changeset,
    propose_run,
    rollback_run,
    validate_run,
)
from knowledge.compiler.orchestrator import compile_knowledge
from knowledge.evaluation.diff_engine import evaluate_operations_risk
from knowledge.extraction.candidate_extractor import extract_candidates
from knowledge.resolver.identity_resolver import resolve_identities
from knowledge.store.manifest_manager import compute_store_digest, load_manifest
from knowledge.validation.validate_k1 import validate_store

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def _sha256_str(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _make_sandbox_copy(tmp_dir: str, store_env: str = "sandbox") -> str:
    sb = os.path.join(tmp_dir, "sb")
    for sub in ("config", "baseline", "imports", "store", "indexes", "snapshots"):
        shutil.copytree(os.path.join(BASE_DIR, sub), os.path.join(sb, sub))
    os.makedirs(os.path.join(sb, "runs"), exist_ok=True)
    m_path = os.path.join(sb, "store", "manifest.yaml")
    with open(m_path, "r", encoding="utf-8") as f:
        man = yaml.safe_load(f)
    man["store_environment"] = store_env
    with open(m_path, "w", encoding="utf-8") as f:
        yaml.safe_dump(man, f, allow_unicode=True, sort_keys=False)
    return sb


def _make_raw_pkg(raw_id: str, title: str, content: str, study_mentions: list = None, entity_mentions: list = None, is_simulated: bool = True) -> dict:
    return {
        "raw_id": raw_id,
        "raw_version_id": "v1",
        "is_simulated": is_simulated,
        "content_sha256": _sha256_str(content),
        "source_meta": {
            "source_url": f"https://example.org/{raw_id}",
            "source_type": "original_registry",
            "source_authority": "primary",
            "provenance_group_id": raw_id,
        },
        "time_meta": {
            "published_at": "2026-12-14",
            "detected_at": "2026-12-14",
        },
        "document": {
            "title": title,
            "content": content,
            "locator": {"section": "Overview", "paragraph": "1"},
        },
        "entity_mentions": entity_mentions or [],
        "study_mentions": study_mentions or [],
        "claims": [],
        "event_mentions": [],
    }


class TestE001B011Ingestion(unittest.TestCase):
    def test_01_entity_types_and_id_prefix_and_historical_mapping(self):
        with tempfile.TemporaryDirectory() as td:
            sb = _make_sandbox_copy(td, store_env="sandbox")
            # Insert a university (SCI-UNIV-99) and a hospital (SCI-HOS-99) with historical_ids
            ops = [
                {
                    "diff_type": "new_fact",
                    "operation": "insert",
                    "model": "Entity",
                    "target_id": "SCI-HOS-99",
                    "payload": {
                        "entity_id": "SCI-HOS-99",
                        "entity_type": "hospital",
                        "canonical_name_zh": "模拟医院 99",
                        "canonical_name_en": "Synthetic Hospital 99 (SIMULATED)",
                        "aliases": ["Synthetic Hospital 99"],
                        "historical_ids": ["SCI-HOS-SIM-HIST"],
                        "country_region": "瑞士·苏黎世",
                        "priority": "P0",
                        "technology_tags": ["抗Nogo-A抗体"],
                        "baseline_ref": {
                            "version": "E001-B01.1",
                            "title": "C001_Balgrist_Simulated",
                            "drive_file_id": None,
                            "drive_url": None,
                            "snapshot_path": "snapshots/sim_balgrist.md",
                            "sha256": _sha256_str("sim_balgrist"),
                        },
                    },
                },
                {
                    "diff_type": "new_fact",
                    "operation": "insert",
                    "model": "Entity",
                    "target_id": "SCI-UNIV-99",
                    "payload": {
                        "entity_id": "SCI-UNIV-99",
                        "entity_type": "university",
                        "canonical_name_zh": "洛桑联邦理工学院（模拟）",
                        "canonical_name_en": "EPFL (SIMULATED)",
                        "aliases": ["EPFL"],
                        "country_region": "瑞士·洛桑",
                        "priority": "P0",
                        "technology_tags": ["脑脊接口"],
                        "baseline_ref": {
                            "version": "E001-B01.1",
                            "title": "C002_EPFL_Simulated",
                            "drive_file_id": None,
                            "drive_url": None,
                            "snapshot_path": "snapshots/sim_epfl.md",
                            "sha256": _sha256_str("sim_epfl"),
                        },
                    },
                },
            ]
            cs = propose_operations_changeset(
                sb, ops,
                raw_ref={"raw_id": "SIM-ENT-01", "raw_version_id": "v1", "content_sha256": _sha256_str("sim1")},
                is_simulated=True,
                affected_entity_ids=["SCI-HOS-99", "SCI-UNIV-99"],
            )
            val = validate_run(sb, cs["run_id"])
            self.assertEqual(val["status"], "PENDING_REVIEW", val.get("validation_errors"))
            approve_run(sb, cs["run_id"], reviewer="qa_sim", decision="approved")
            cres = commit_run(sb, cs["run_id"])
            self.assertEqual(cres["status"], "COMMITTED")
            self.assertEqual(cres["store_counts"]["Entity"], load_manifest(BASE_DIR)["store_counts"]["Entity"] + 2)

            # Historical ID SCI-HOS-SIM-HIST resolves to SCI-HOS-99
            ext = extract_candidates(_make_raw_pkg(
                "SIM-HIST", "Hist check", "content",
                entity_mentions=[{"entity_id": "SCI-HOS-SIM-HIST", "name": "Synthetic Hospital 99", "entity_type": "hospital"}],
            ))
            res = resolve_identities(sb, ext)
            self.assertEqual(res["entities"][0]["matched_id"], "SCI-HOS-99")
            self.assertEqual(res["entities"][0]["match_type"], "exact_historical_id")

            # An occupied ID must reject even when the entity type matches.
            occupied = dict(ops[0], target_id="SCI-HOS-11",
                            payload=dict(ops[0]["payload"], entity_id="SCI-HOS-11"))
            occupied_cs = propose_operations_changeset(
                sb, [occupied], raw_ref={"raw_id": "SIM-OCCUPIED", "raw_version_id": "v1",
                                        "content_sha256": _sha256_str("occupied")},
                is_simulated=True)
            occupied_val = validate_run(sb, occupied_cs["run_id"])
            self.assertEqual(occupied_val["status"], "BLOCKED")
            self.assertTrue(any("ID_ALREADY_OCCUPIED" in e for e in occupied_val["validation_errors"]))

            # Mismatched prefix (university with SCI-HOS-98) must be blocked
            bad_ops = [{
                "diff_type": "new_fact",
                "operation": "insert",
                "model": "Entity",
                "target_id": "SCI-HOS-98",
                "payload": {
                    "entity_id": "SCI-HOS-98",
                    "entity_type": "university",
                    "canonical_name_zh": "错误前缀大学",
                    "canonical_name_en": "Wrong Prefix Univ",
                    "country_region": "瑞士",
                    "priority": "P1",
                    "technology_tags": ["神经调控"],
                    "baseline_ref": {"version": "E001-B01.1", "title": "Bad", "sha256": _sha256_str("bad")},
                },
            }]
            bad_cs = propose_operations_changeset(
                sb, bad_ops,
                raw_ref={"raw_id": "SIM-BAD-PREFIX", "raw_version_id": "v1", "content_sha256": _sha256_str("bad")},
                is_simulated=True,
            )
            bad_val = validate_run(sb, bad_cs["run_id"])
            self.assertEqual(bad_val["status"], "BLOCKED")
            self.assertTrue(any("ID_TYPE_MISMATCH" in e for e in bad_val["validation_errors"]))

    def test_02_dynamic_full_store_audit_preserves_44_baseline(self):
        with tempfile.TemporaryDirectory() as td:
            sb = _make_sandbox_copy(td, store_env="sandbox")
            # Deleting a frozen baseline entity must fail full_44_entities_coverage
            os.remove(os.path.join(sb, "store", "entities", "SCI-ENT-01.yaml"))
            rep = validate_store(sb, snapshots_base_dir=sb, check_indexes=False, scope="full")
            self.assertEqual(rep["status"], "FAILED")
            self.assertTrue(any("FULL_COVERAGE" in e for e in rep["errors"]))

    def test_03_study_identity_resolution_regression_and_dedup(self):
        with tempfile.TemporaryDirectory() as td:
            sb = _make_sandbox_copy(td, store_env="sandbox")
            # Fixed regression targets: NCT04632290, NCT06243952, NCT07234903 via flat nct_id AND nested external_ids
            pkg = _make_raw_pkg(
                "SIM-REG-STD",
                "Regression Studies",
                "Testing NCT04632290, NCT06243952, NCT07234903",
                study_mentions=[
                    {"nct_id": "nct04632290", "title": "STIMO-BSI"},
                    {"external_ids": [{"scheme": "NCT", "value": "NCT06243952", "match_status": "confirmed"}], "title": "ARC-EX"},
                    {"nct_id": "NCT07234903", "title": "Onward Study"},
                ],
            )
            ext = extract_candidates(pkg)
            res = resolve_identities(sb, ext)
            matched_ids = [s["matched_id"] for s in res["studies"]]
            self.assertEqual(matched_ids, ["STD-NCT04632290", "STD-NCT06243952", "STD-NCT07234903"])

            # Existing registry IDs must resolve to existing studies without new inserts.
            existing = _make_raw_pkg("SIM-EXISTING", "Existing studies", "Synthetic test",
                study_mentions=[{"nct_id": n, "title": n}
                    for n in ("NCT02936453", "NCT03935321", "NCT06817577", "NCT07840196")])
            existing_res = resolve_identities(sb, extract_candidates(existing))["studies"]
            self.assertEqual([r["matched_id"] for r in existing_res],
                ["STD-NCT02936453", "STD-NCT03935321", "STD-NCT06817577", "STD-NCT07840196"])
            self.assertTrue(all(r["match_type"] == "exact_external_id" for r in existing_res))

            # New synthetic IDs exercise candidate deduplication across packages.
            paths = [os.path.join(td, "p1.json"), os.path.join(td, "p2.json")]
            for i, path in enumerate(paths):
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(_make_raw_pkg("SIM-NEW-" + str(i), "Synthetic studies", "content",
                        study_mentions=[{"nct_id": n, "title": n}
                            for n in ("NCT99990001", "NCT99990002")]), f)
            changes = [propose_run(sb, path) for path in paths]
            ids = [[op["target_id"] for op in cs["operations"]
                    if op.get("candidate_type") == "Study"] for cs in changes]
            self.assertEqual(len(ids[0]), 2)
            self.assertEqual(len(set(ids[0])), 2)
            self.assertEqual(ids[0], ids[1])
            self.assertTrue(all(op["model"] == "Candidate" for cs in changes for op in cs["operations"]))

    def test_04_sequential_commits_stale_manifest_and_k4_compile_and_rollback(self):
        with tempfile.TemporaryDirectory() as td:
            sb = _make_sandbox_copy(td, store_env="sandbox")
            wiki_out = os.path.join(td, "sandbox_wiki")

            # Compile baseline first so we can verify unaffected entity hashes remain unchanged
            compile_knowledge(sb, scope="full", output_dir=wiki_out, allow_sandbox=True)
            ent01_path = os.path.join(wiki_out, "entities", "SCI-ENT-01.md")
            with open(ent01_path, "rb") as f:
                ent01_hash_before = hashlib.sha256(f.read()).hexdigest()

            # Step 1: Commit Entity SCI-INST-99
            cs1 = propose_operations_changeset(
                sb,
                [{
                    "diff_type": "new_fact",
                    "operation": "insert",
                    "model": "Entity",
                    "target_id": "SCI-INST-99",
                    "payload": {
                        "entity_id": "SCI-INST-99",
                        "entity_type": "research_institute",
                        "canonical_name_zh": "神经恢复研究所（模拟）",
                        "canonical_name_en": "NeuroRestore (SIMULATED)",
                        "aliases": ["NeuroRestore"],
                        "country_region": "瑞士·洛桑",
                        "priority": "P0",
                        "technology_tags": ["脑脊接口"],
                        "baseline_ref": {"version": "E001-B01.1", "title": "Sim", "sha256": _sha256_str("inst")},
                    },
                }],
                raw_ref={"raw_id": "SIM-INST", "raw_version_id": "v1", "content_sha256": _sha256_str("inst")},
                is_simulated=True,
                affected_entity_ids=["SCI-INST-99"],
            )
            # Propose cs2 BEFORE cs1 commits (stale manifest test!)
            cs2_stale = propose_operations_changeset(
                sb,
                [{
                    "diff_type": "new_fact",
                    "operation": "insert",
                    "model": "Study",
                    "target_id": "STD-NCT99990003",
                    "payload": {
                        "study_id": "STD-NCT99990003",
                        "study_type": "clinical_trial",
                        "title": "SIMSTUDY (SIMULATED)",
                        "external_ids": [{"scheme": "NCT", "value": "NCT99990003", "match_status": "confirmed"}],
                    },
                }],
                raw_ref={"raw_id": "SIM-SIMSTUDY-STALE", "raw_version_id": "v1", "content_sha256": _sha256_str("stimo")},
                is_simulated=True,
            )

            val1 = validate_run(sb, cs1["run_id"])
            self.assertEqual(val1["status"], "PENDING_REVIEW", val1.get("validation_errors"))
            approve_run(sb, cs1["run_id"], reviewer="qa_sim")
            commit_run(sb, cs1["run_id"])

            # cs2_stale must now be BLOCKED with MANIFEST_STALE
            val2_stale = validate_run(sb, cs2_stale["run_id"])
            self.assertEqual(val2_stale["status"], "BLOCKED")
            self.assertTrue(any("MANIFEST_STALE" in e for e in val2_stale["validation_errors"]))

            # Re-propose against latest manifest with Study + multi-entity Relation + Fact + Event
            ev_content = "SIMSTUDY actual completion 2026-07-01"
            cs2 = propose_operations_changeset(
                sb,
                [
                    {
                        "diff_type": "new_fact",
                        "operation": "insert",
                        "model": "Study",
                        "target_id": "STD-NCT99990003",
                        "payload": {
                            "study_id": "STD-NCT99990003",
                            "study_type": "clinical_trial",
                            "title": "SIMSTUDY (SIMULATED)",
                            "external_ids": [{"scheme": "NCT", "value": "NCT99990003", "match_status": "confirmed"}],
                        },
                        "evidence": {
                            "evidence_id": "EVID-SIM-SIMSTUDY-01",
                            "raw_id": "SIM-SIMSTUDY-01",
                            "raw_version_id": "v1",
                            "raw_availability": "available",
                            "source_url": "https://example.org/synthetic-study-03",
                            "source_type": "original_registry",
                            "source_authority": "primary",
                            "content_evidence_type": "text_markdown",
                            "source_date": "2026-08-05",
                            "locator": {"section": "Dates", "paragraph": "1"},
                            "excerpt": ev_content,
                            "provenance_group_id": "SIM-SIMSTUDY-01",
                            "access_status": "accessible",
                            "verified_at": "2026-12-14",
                        },
                    },
                    {
                        "diff_type": "new_fact",
                        "operation": "insert",
                        "model": "Relation",
                        "target_id": "REL-SIM-SIMSTUDY-01",
                        "payload": {
                            "relation_id": "REL-SIM-SIMSTUDY-01",
                            "from_ref": "SCI-INST-99",
                            "to_ref": "STD-NCT99990003",
                            "relation_type": "participates_in_study",
                            "entity_role": "联合研究方",
                            "evidence_ids": ["EVID-SIM-SIMSTUDY-01"],
                            "attribution_status": "verified",
                        },
                    },
                    {
                        "diff_type": "new_fact",
                        "operation": "insert",
                        "model": "Fact",
                        "target_id": "FACT-SIM-SIMSTUDY-01",
                        "subject_ref": "STD-NCT99990003",
                        "semantic_key": "STD-NCT99990003|enrolled_count|2026-07-01",
                        "payload": {
                            "subject_ref": "STD-NCT99990003",
                            "predicate": "enrolled_count",
                            "value": 12,
                            "value_state": "numeric_or_text",
                            "unit": "participants",
                            "effective_at": "2026-07-01",
                            "declared_verification_status": "verified",
                            "source_support_status": "直接支持",
                            "support_note": "SIMSTUDY actual enrollment 12",
                            "evidence_id": "EVID-SIM-SIMSTUDY-01",
                        },
                    },
                ],
                raw_ref={"raw_id": "SIM-SIMSTUDY-01", "raw_version_id": "v1", "content_sha256": _sha256_str(ev_content)},
                is_simulated=True,
                affected_entity_ids=["SCI-INST-99"],
                affected_study_ids=["STD-NCT99990003"],
            )
            val2 = validate_run(sb, cs2["run_id"])
            self.assertEqual(val2["status"], "PENDING_REVIEW", val2.get("validation_errors"))
            self.assertEqual(val2["status"], "PENDING_REVIEW", val2.get("validation_errors"))
            approve_run(sb, cs2["run_id"], reviewer="qa_sim")
            cres2 = commit_run(sb, cs2["run_id"])
            self.assertEqual(cres2["status"], "COMMITTED")

            # Idempotency check
            cs2_dup = propose_operations_changeset(
                sb, [],
                raw_ref={"raw_id": "SIM-SIMSTUDY-01", "raw_version_id": "v1", "content_sha256": _sha256_str(ev_content)},
                is_simulated=True,
            )
            self.assertTrue(cs2_dup["idempotency_hit"])
            self.assertEqual(cs2_dup["status"], "NO_CHANGE")

            # K4 incremental compile on cs2
            comp = compile_knowledge(sb, run_id=cs2["run_id"], output_dir=wiki_out, allow_sandbox=True)
            self.assertEqual(comp["status"], "SUCCEEDED")
            self.assertTrue(os.path.exists(os.path.join(wiki_out, "entities", "SCI-INST-99.md")))
            self.assertTrue(os.path.exists(os.path.join(wiki_out, "studies", "STD-NCT99990003.md")))
            with open(ent01_path, "rb") as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), ent01_hash_before)

            # Rollback cs2 cleanly restores Store
            rb = rollback_run(sb, cs2["run_id"], reason="Unit test rollback")
            self.assertEqual(rb["status"], "ROLLED_BACK")
            self.assertFalse(os.path.exists(os.path.join(sb, "store", "studies", "STD-NCT99990003.yaml")))
            self.assertEqual(load_manifest(sb)["store_counts"]["Study"], load_manifest(BASE_DIR)["store_counts"]["Study"])

    def test_05_simulated_rejected_by_production_and_risk_gate(self):
        with tempfile.TemporaryDirectory() as td:
            sb_prod = _make_sandbox_copy(td, store_env="production")
            cs = propose_operations_changeset(
                sb_prod,
                [{
                    "diff_type": "new_fact",
                    "operation": "insert",
                    "model": "Entity",
                    "target_id": "SCI-UNIV-99",
                    "payload": {
                        "entity_id": "SCI-UNIV-99",
                        "entity_type": "university",
                        "canonical_name_zh": "模拟大学",
                        "canonical_name_en": "Sim Univ",
                        "country_region": "瑞士",
                        "priority": "P1",
                        "technology_tags": ["BCI"],
                        "baseline_ref": {"version": "E001-B01.1", "title": "Sim", "sha256": _sha256_str("u")},
                    },
                }],
                raw_ref={"raw_id": "SIM-PROD-REJ", "raw_version_id": "v1", "content_sha256": _sha256_str("u")},
                is_simulated=True,
            )
            val = validate_run(sb_prod, cs["run_id"])
            self.assertEqual(val["status"], "PENDING_REVIEW")
            # Unapproved commit blocked
            with self.assertRaises(PermissionError):
                commit_run(sb_prod, cs["run_id"])
            # Even if approved, production store rejects is_simulated=True
            # Reset status back to PENDING_REVIEW after blocked commit
            cs_path = os.path.join(sb_prod, "runs", cs["run_id"], "changeset.yaml")
            with open(cs_path, "r", encoding="utf-8") as f:
                cso = yaml.safe_load(f)
            cso["status"] = "PENDING_REVIEW"
            with open(cs_path, "w", encoding="utf-8") as f:
                yaml.safe_dump(cso, f, allow_unicode=True, sort_keys=False)
            approve_run(sb_prod, cs["run_id"], reviewer="qa_sim")
            with self.assertRaises(PermissionError) as ctx:
                commit_run(sb_prod, cs["run_id"])
            self.assertIn("SIMULATED_DATA_REJECTED", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
