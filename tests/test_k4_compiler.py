import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
import yaml

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from knowledge.compiler.loader import load_compiled_knowledge_context
from knowledge.compiler.orchestrator import _compute_dir_digest, compile_knowledge
from knowledge.compiler.snapshot_compiler import compile_entity_snapshot

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


class TestK4Compiler(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="k4_test_")
        self.work_repo = os.path.join(self.tmpdir, "repo")
        shutil.copytree(os.path.join(REPO_ROOT, "store"), os.path.join(self.work_repo, "store"))
        shutil.copytree(os.path.join(REPO_ROOT, "config"), os.path.join(self.work_repo, "config"))
        shutil.copytree(os.path.join(REPO_ROOT, "snapshots"), os.path.join(self.work_repo, "snapshots"))
        os.makedirs(os.path.join(self.work_repo, "runs"), exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_01_read_only_store_invariant(self):
        before = _compute_dir_digest(os.path.join(self.work_repo, "store"))
        res = compile_knowledge(self.work_repo, scope="full")
        after = _compute_dir_digest(os.path.join(self.work_repo, "store"))
        self.assertEqual(before, after)
        self.assertEqual(res["store_digest"], after)
        self.assertEqual(res["compiled_counts"]["entities"], yaml.safe_load((Path(self.work_repo) / "store" / "manifest.yaml").read_text())["store_counts"]["Entity"])
        self.assertEqual(res["compiled_counts"]["studies"], yaml.safe_load((Path(self.work_repo) / "store" / "manifest.yaml").read_text())["store_counts"]["Study"])
        self.assertEqual(res["compiled_counts"]["cases"], yaml.safe_load((Path(self.work_repo) / "store" / "manifest.yaml").read_text())["store_counts"]["Case"])

    def test_02_valid_cited_ids(self):
        compile_knowledge(self.work_repo, scope="full")
        ctx = load_compiled_knowledge_context(self.work_repo)
        with open(os.path.join(self.work_repo, "wiki", "source_citation_index.json"), "r", encoding="utf-8") as f:
            idx = json.load(f)
        for eid, meta in idx["entities"].items():
            self.assertIn(eid, ctx["entities"])
            for fid in meta["fact_ids"]:
                self.assertIn(fid, ctx["facts"])
            for evid in meta["evidence_ids"]:
                self.assertIn(evid, ctx["evidence"])

    def test_03_pending_and_conflict_isolation(self):
        compile_knowledge(self.work_repo, scope="full")
        with open(os.path.join(self.work_repo, "wiki", "entities", "SCI-ENT-02.md"), "r", encoding="utf-8") as f:
            txt = f.read()
        sec61 = txt.split("### 6.1")[1].split("### 6.2")[0]
        self.assertNotIn("FACT-K21-CAND-", sec61)
        sec63 = txt.split("### 6.3")[1].split("## 07.")[0]
        self.assertIn("FACT-K21-CAND-", sec63)

    def test_04_shared_case_non_duplication(self):
        compile_knowledge(self.work_repo, scope="full")
        case_files = os.listdir(os.path.join(self.work_repo, "wiki", "cases"))
        self.assertEqual(len(case_files), 13)
        with open(os.path.join(self.work_repo, "wiki", "cases", "CASE-XS228-001.md"), "r", encoding="utf-8") as f:
            c_txt = f.read()
        self.assertIn("跨主体共享病例：全库仅保留 1 份主记录，不重复计数", c_txt)
        for eid in ("SCI-ENT-23", "SCI-HOS-04", "SCI-TEAM-03"):
            self.assertIn(eid, c_txt)

    def test_05_planned_vs_enrolled_separation(self):
        compile_knowledge(self.work_repo, scope="full")
        with open(os.path.join(self.work_repo, "wiki", "entities", "SCI-ENT-23.md"), "r", encoding="utf-8") as f:
            txt = f.read()
        self.assertIn("`STD-NCT06976229`", txt)
        self.assertIn("| `clinical_trial` | `confirmed` | 12 | null |", txt)

    def test_06_timeline_date_separation(self):
        compile_knowledge(self.work_repo, scope="full")
        with open(os.path.join(self.work_repo, "wiki", "timelines", "entities", "SCI-ENT-23_timeline.md"), "r", encoding="utf-8") as f:
            t_txt = f.read()
        self.assertIn("`occurred_at`（事件发生日期）", t_txt)
        self.assertIn("`source_date`（来源公布日期）", t_txt)
        self.assertIn("`detected_at`（系统发现日期）", t_txt)
        self.assertIn("`verified_at`（核验日期）", t_txt)
        self.assertIn("| Event ID | 事件发生日期 (精度) | 来源公布日期 | 发现日期 | 核验日期 |", t_txt)

    def test_07_compile_idempotency(self):
        compile_knowledge(self.work_repo, scope="full")
        with open(os.path.join(self.work_repo, "wiki", "compile_manifest.yaml"), "r", encoding="utf-8") as f:
            m1 = yaml.safe_load(f)
        res2 = compile_knowledge(self.work_repo, scope="full")
        with open(os.path.join(self.work_repo, "wiki", "compile_manifest.yaml"), "r", encoding="utf-8") as f:
            m2 = yaml.safe_load(f)
        self.assertEqual(m1["file_hashes"], m2["file_hashes"])
        self.assertEqual(res2["compiled_counts"]["snapshots_created"], 0)
        self.assertEqual(res2["compiled_counts"]["snapshots_reused"], yaml.safe_load((Path(self.work_repo) / "store" / "manifest.yaml").read_text())["store_counts"]["Entity"])

    def test_08_incremental_single_study_trigger(self):
        compile_knowledge(self.work_repo, scope="full")
        run_dir = os.path.join(self.work_repo, "runs", "RUN-INC-TEST-01")
        os.makedirs(run_dir, exist_ok=True)
        cs = {
            "run_id": "RUN-INC-TEST-01",
            "status": "COMMITTED",
            # Synthetic K4 unit fixture linked to the actual sandbox HEAD.
            "committed_manifest_id": yaml.safe_load(
                (Path(self.work_repo) / "store" / "manifest.yaml").read_text(encoding="utf-8")
            )["manifest_id"],
            "operations": [
                {"op": "update", "object_type": "Study", "object_id": "STD-NCT06976229", "payload": {}}
            ],
        }
        with open(os.path.join(run_dir, "changeset.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump(cs, f, allow_unicode=True)
        res = compile_knowledge(self.work_repo, scope="full", run_id="RUN-INC-TEST-01")
        self.assertEqual(res["scope"], "incremental")
        self.assertEqual(res["compiled_counts"]["studies"], 1)
        self.assertGreaterEqual(res["compiled_counts"]["entities"], 2)  # SCI-ENT-23 & SCI-HOS-04

    def test_09_unaffected_wiki_hash_preservation(self):
        compile_knowledge(self.work_repo, scope="full")
        with open(os.path.join(self.work_repo, "wiki", "compile_manifest.yaml"), "r", encoding="utf-8") as f:
            h_before = yaml.safe_load(f)["file_hashes"]
        run_dir = os.path.join(self.work_repo, "runs", "RUN-INC-TEST-02")
        os.makedirs(run_dir, exist_ok=True)
        cs = {
            "run_id": "RUN-INC-TEST-02",
            "status": "COMMITTED",
            # Synthetic K4 unit fixture linked to the actual sandbox HEAD.
            "committed_manifest_id": yaml.safe_load(
                (Path(self.work_repo) / "store" / "manifest.yaml").read_text(encoding="utf-8")
            )["manifest_id"],
            "operations": [
                {"op": "update", "object_type": "Study", "object_id": "STD-NCT06976229", "payload": {}}
            ],
        }
        with open(os.path.join(run_dir, "changeset.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump(cs, f, allow_unicode=True)
        compile_knowledge(self.work_repo, scope="full", run_id="RUN-INC-TEST-02")
        with open(os.path.join(self.work_repo, "wiki", "compile_manifest.yaml"), "r", encoding="utf-8") as f:
            h_after = yaml.safe_load(f)["file_hashes"]
        self.assertEqual(h_before["entities/SCI-ENT-02.md"], h_after["entities/SCI-ENT-02.md"])
        self.assertEqual(h_before["entities/SCI-ENT-20.md"], h_after["entities/SCI-ENT-20.md"])

    def test_10_append_only_snapshot_history(self):
        compile_knowledge(self.work_repo, scope="pilot", entity_ids=["SCI-ENT-20"])
        snap_dir = os.path.join(self.work_repo, "wiki", "snapshots")
        hist_file = os.path.join(snap_dir, "SCI-ENT-20", "snapshot_history.yaml")
        with open(hist_file, "r", encoding="utf-8") as f:
            hist1 = yaml.safe_load(f)
        self.assertEqual(len(hist1), 1)
        # Simulate a Fact revision bump in memory context
        ctx = load_compiled_knowledge_context(self.work_repo)
        for fid, ft in ctx["facts"].items():
            if ft.get("subject_ref") == "SCI-ENT-20":
                ft["revision"] = ft.get("revision", 1) + 1
                break
        res2 = compile_entity_snapshot("SCI-ENT-20", ctx, snap_dir)
        self.assertTrue(res2["created"])
        self.assertEqual(res2["history_count"], 2)
        with open(hist_file, "r", encoding="utf-8") as f:
            hist2 = yaml.safe_load(f)
        self.assertEqual(len(hist2), 2)
        self.assertEqual(hist2[0]["snapshot_id"], hist1[0]["snapshot_id"])

    def test_11_atomic_failure_preservation(self):
        compile_knowledge(self.work_repo, scope="full")
        before_digest = _compute_dir_digest(os.path.join(self.work_repo, "wiki"))
        with self.assertRaises(RuntimeError):
            compile_knowledge(self.work_repo, scope="full", simulate_compile_failure=True)
        after_digest = _compute_dir_digest(os.path.join(self.work_repo, "wiki"))
        self.assertEqual(before_digest, after_digest)

    def test_12_simulated_data_guard(self):
        man_path = os.path.join(self.work_repo, "store", "manifest.yaml")
        with open(man_path, "r", encoding="utf-8") as f:
            man = yaml.safe_load(f)
        man["store_environment"] = "simulated_test"
        with open(man_path, "w", encoding="utf-8") as f:
            yaml.safe_dump(man, f, allow_unicode=True)
        with self.assertRaises(RuntimeError):
            compile_knowledge(self.work_repo, scope="full")


if __name__ == "__main__":
    unittest.main(verbosity=2)
