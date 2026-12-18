import os
import shutil
import sys
import tempfile
import unittest
import yaml

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from knowledge.compiler.loader import _extract_v21_frozen_sections, load_compiled_knowledge_context
from knowledge.compiler.orchestrator import _compute_dir_digest, compile_knowledge

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


class TestK41Rectification(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="k4_1_test_")
        self.work_repo = os.path.join(self.tmpdir, "repo")
        shutil.copytree(os.path.join(REPO_ROOT, "store"), os.path.join(self.work_repo, "store"))
        shutil.copytree(os.path.join(REPO_ROOT, "config"), os.path.join(self.work_repo, "config"))
        shutil.copytree(os.path.join(REPO_ROOT, "snapshots"), os.path.join(self.work_repo, "snapshots"))
        os.makedirs(os.path.join(self.work_repo, "runs"), exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_c01_chapter_parsing_and_fidelity_onward_nervgen(self):
        ctx = load_compiled_knowledge_context(self.work_repo)
        # ONWARD: 02., 03., 04. must NOT be overwritten by 06. 17-item table
        onw = ctx["frozen_v21"]["SCI-ENT-02"]
        self.assertEqual(onw["parse_status"], "parsed_ok")
        self.assertIn("ARC-EX", onw["sections"]["02"])
        self.assertIn("经皮脊髓电刺激", onw["sections"]["03"])
        self.assertIn("ARC-EX System", onw["sections"]["04"])
        self.assertNotIn("AIS 损伤分级", onw["sections"]["02"])

        # NervGen: 第02章, 第03章, 第04章
        nvg = ctx["frozen_v21"]["SCI-ENT-20"]
        self.assertEqual(nvg["parse_status"], "parsed_ok")
        self.assertIn("轴突再生", nvg["sections"]["02"])
        self.assertIn("CSPGs", nvg["sections"]["03"])
        self.assertIn("NVG-291", nvg["sections"]["04"])
        self.assertIn("NVG-300", nvg["sections"]["04"])

    def test_c01_parse_status_distinction(self):
        # source_missing
        miss = _extract_v21_frozen_sections(self.work_repo, "SCI-NONEXISTENT-99")
        self.assertEqual(miss["parse_status"], "source_missing")

        # parse_failed
        bad_file = os.path.join(self.work_repo, "snapshots", "full_docs", "SCI-BAD-01_bad_v2.1.txt")
        with open(bad_file, "w", encoding="utf-8") as f:
            f.write("无任何章节结构的纯文本内容\n第二行无编号\n")
        bad = _extract_v21_frozen_sections(self.work_repo, "SCI-BAD-01")
        self.assertEqual(bad["parse_status"], "parse_failed")

    def test_c02_study_wiki_uplift_restore_and_shared_case(self):
        compile_knowledge(
            self.work_repo,
            scope="pilot",
            entity_ids=["SCI-ENT-02", "SCI-ENT-20", "SCI-ENT-23", "SCI-HOS-04", "SCI-ENT-10"],
            case_ids=["CASE-XS228-001"],
        )
        # Up-LIFT
        with open(os.path.join(self.work_repo, "wiki", "studies", "STD-NCT04697472.md"), "r", encoding="utf-8") as f:
            uplift = f.read()
        self.assertIn("Up-LIFT", uplift)
        self.assertIn("archived_only_unatomized", uplift)
        self.assertIn("入组 65 例，完成治疗与随访 60 例", uplift)
        self.assertIn("SCI-ENT-02", uplift)

        # RESTORE
        with open(os.path.join(self.work_repo, "wiki", "studies", "STD-NCT07799532.md"), "r", encoding="utf-8") as f:
            restore = f.read()
        self.assertIn("RESTORE", restore)
        self.assertIn("Phase 3 关键注册性试验", restore)
        self.assertIn("试验结果尚未完整公布", restore)

        # Shared case CASE-XS228-001
        with open(os.path.join(self.work_repo, "wiki", "cases", "CASE-XS228-001.md"), "r", encoding="utf-8") as f:
            case_txt = f.read()
        self.assertIn("../studies/STD-NCT06976229.md", case_txt)
        self.assertIn("跨主体共享病例：全库仅保留 1 份主记录，不重复计数", case_txt)

    def test_c03_intelligence_stage_and_baseline_honesty(self):
        compile_knowledge(self.work_repo, scope="pilot", entity_ids=["SCI-ENT-02", "SCI-ENT-20"])
        with open(os.path.join(self.work_repo, "wiki", "intelligence", "SCI-ENT-02_intelligence.md"), "r", encoding="utf-8") as f:
            onw_intel = f.read()
        self.assertNotIn("已商业化/获批器械许可", onw_intel)
        self.assertNotIn("已获特定 SCI 适应症监管许可", onw_intel)
        self.assertIn("不将历史存量记录的重新编译视为新增研究成果", onw_intel)

        with open(os.path.join(self.work_repo, "wiki", "intelligence", "SCI-ENT-20_intelligence.md"), "r", encoding="utf-8") as f:
            nvg_intel = f.read()
        self.assertIn("注册临床阶段", nvg_intel)
        self.assertIn("早期人体探索阶段", nvg_intel)
        self.assertNotIn("临床前研究阶段", nvg_intel)
        self.assertIn("待核验研究 1 项", nvg_intel)

    def test_c04_reject_proposed_changeset_incremental_compile(self):
        compile_knowledge(self.work_repo, scope="pilot", entity_ids=["SCI-ENT-20"])
        wiki_before = _compute_dir_digest(os.path.join(self.work_repo, "wiki"))

        run_dir = os.path.join(self.work_repo, "runs", "RUN-PROPOSED-BAD")
        os.makedirs(run_dir, exist_ok=True)
        with open(os.path.join(run_dir, "changeset.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump({
                "run_id": "RUN-PROPOSED-BAD",
                "status": "PROPOSED",
                "operations": [{"op": "update", "object_type": "Study", "object_id": "STD-NCT07799532"}],
            }, f, allow_unicode=True)

        with self.assertRaises(RuntimeError) as cm:
            compile_knowledge(self.work_repo, scope="full", run_id="RUN-PROPOSED-BAD")
        self.assertIn("INVALID_CHANGESET_STATUS", str(cm.exception))
        self.assertEqual(wiki_before, _compute_dir_digest(os.path.join(self.work_repo, "wiki")))

    def test_c04_reject_simulated_store_explicit_formal_output_dir(self):
        compile_knowledge(self.work_repo, scope="pilot", entity_ids=["SCI-ENT-20"])
        wiki_before = _compute_dir_digest(os.path.join(self.work_repo, "wiki"))

        man_path = os.path.join(self.work_repo, "store", "manifest.yaml")
        with open(man_path, "r", encoding="utf-8") as f:
            man = yaml.safe_load(f)
        man["store_environment"] = "simulated_test"
        with open(man_path, "w", encoding="utf-8") as f:
            yaml.safe_dump(man, f, allow_unicode=True)

        formal_wiki_path = os.path.join(self.work_repo, "wiki")
        with self.assertRaises(RuntimeError) as cm:
            compile_knowledge(
                self.work_repo,
                scope="pilot",
                entity_ids=["SCI-ENT-20"],
                output_dir=formal_wiki_path,
                allow_sandbox=True,
            )
        self.assertIn("RELEASE_GUARD_BLOCKED", str(cm.exception))
        self.assertEqual(wiki_before, _compute_dir_digest(formal_wiki_path))

    def test_c04_formal_directory_replace_failure_recovery(self):
        compile_knowledge(self.work_repo, scope="pilot", entity_ids=["SCI-ENT-20"])
        wiki_path = os.path.join(self.work_repo, "wiki")
        wiki_before = _compute_dir_digest(wiki_path)

        with self.assertRaises(RuntimeError) as cm:
            compile_knowledge(
                self.work_repo,
                scope="pilot",
                entity_ids=["SCI-ENT-02"],
                simulate_replace_failure=True,
            )
        self.assertIn("replacement failure", str(cm.exception))
        self.assertTrue(os.path.exists(wiki_path))
        self.assertEqual(wiki_before, _compute_dir_digest(wiki_path))
        self.assertTrue(os.path.exists(os.path.join(wiki_path, "entities", "SCI-ENT-20.md")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
