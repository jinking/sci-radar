import glob
import json
import os
import time
import yaml

from knowledge.adapters.queue_processor import build_unified_queue
from knowledge.changeset.manager import commit_run, propose_run, validate_run
from knowledge.compiler.orchestrator import compile_knowledge
from knowledge.store.manifest_manager import compute_store_counts, compute_store_digest, load_manifest


def _load_yaml_safe(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _list_runs(base_dir: str) -> list:
    runs_dir = os.path.join(base_dir, "runs")
    if not os.path.isdir(runs_dir):
        return []
    results = []
    for run_id in sorted(os.listdir(runs_dir)):
        cs_path = os.path.join(runs_dir, run_id, "changeset.yaml")
        if os.path.exists(cs_path):
            cs = _load_yaml_safe(cs_path)
            results.append({
                "run_id": cs.get("run_id", run_id),
                "status": cs.get("status", "UNKNOWN"),
                "created_at": cs.get("created_at", ""),
                "review_required": bool(cs.get("review_required", False)),
                "committed_manifest_id": cs.get("committed_manifest_id"),
                "raw_id": cs.get("raw_id"),
                "diff_summary": cs.get("diff_summary", {}),
                "operations_count": len(cs.get("operations", [])),
            })
    return results


def _list_candidates(base_dir: str) -> list:
    cand_dir = os.path.join(base_dir, "store", "candidates")
    if not os.path.isdir(cand_dir):
        return []
    items = []
    for fp in sorted(glob.glob(os.path.join(cand_dir, "*.yaml"))):
        d = _load_yaml_safe(fp)
        items.append({
            "candidate_id": d.get("candidate_id"),
            "object_type": d.get("object_type"),
            "status": d.get("status"),
            "formal_id": d.get("formal_id"),
            "raw_id": d.get("raw_id"),
        })
    return items


def _count_open_conflicts(base_dir: str) -> int:
    cdir = os.path.join(base_dir, "store", "conflicts")
    if not os.path.isdir(cdir):
        return 0
    cnt = 0
    for fp in glob.glob(os.path.join(cdir, "*.yaml")):
        d = _load_yaml_safe(fp)
        if d.get("status") == "open":
            cnt += 1
    return cnt


def get_ops_status(base_dir: str) -> dict:
    manifest = load_manifest(base_dir)
    store_dir = os.path.join(base_dir, "store")
    actual_counts = compute_store_counts(store_dir)
    actual_digest = compute_store_digest(store_dir)
    runs = _list_runs(base_dir)
    compile_man_path = os.path.join(base_dir, "wiki", "compile_manifest.yaml")
    compile_man = _load_yaml_safe(compile_man_path)

    return {
        "action": "ops.status",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "store_environment": manifest.get("store_environment", "production"),
        "manifest_id": manifest.get("manifest_id"),
        "baseline_version": manifest.get("baseline_version"),
        "digest_match": actual_digest == manifest.get("store_digest"),
        "store_digest": actual_digest,
        "store_counts": actual_counts,
        "open_conflicts_count": _count_open_conflicts(base_dir),
        "total_runs": len(runs),
        "recent_runs": runs[-5:],
        "wiki_compiled": bool(compile_man),
        "wiki_input_manifest_id": compile_man.get("input_manifest_id"),
        "wiki_total_artifact_files": compile_man.get("total_artifact_files", 0),
        "automation_mode": "manual_only (no unattended auto-write, no auto-publish, no periodic scheduling)",
    }


def get_pending_reviews(base_dir: str) -> dict:
    runs = _list_runs(base_dir)
    pending_changesets = [
        r for r in runs if r["status"] in ("PROPOSED", "VALIDATED", "PENDING_REVIEW", "BLOCKED")
    ]
    candidates = _list_candidates(base_dir)
    pending_candidates = [c for c in candidates if c.get("status") not in ("allocated", "promoted")]

    q_path = os.path.join(base_dir, "imports", "k3_unified_processing_queue.json")
    if os.path.exists(q_path):
        with open(q_path, "r", encoding="utf-8") as f:
            uq = json.load(f)
    else:
        uq = build_unified_queue(base_dir)

    return {
        "action": "ops.pending-reviews",
        "pending_changesets_count": len(pending_changesets),
        "pending_changesets": pending_changesets,
        "pending_candidates_count": len(pending_candidates),
        "pending_candidates": pending_candidates,
        "historical_queue": {
            "total_items": uq.get("total_items", 0),
            "candidate_facts_count": uq.get("candidate_facts_count", 0),
            "pending_sources_count": uq.get("pending_sources_count", 0),
        },
        "open_conflicts_count": _count_open_conflicts(base_dir),
    }


def ingest_batch(
    base_dir: str,
    input_paths: list,
    auto_commit_low_risk: bool = False,
    compile_on_commit: bool = False,
    output_dir: str = None,
    allow_sandbox: bool = False,
) -> dict:
    """
    Manual batch ingestion entrypoint:
    - Runs propose -> validate for each RawEvidencePackage.
    - High-risk ChangeSets (review_required=True) ALWAYS stop at the human approval gate.
    - Only low-risk VALIDATED ChangeSets may commit when auto_commit_low_risk=True.
    - Never fabricates human approval; never enables unattended scheduling.
    """
    results = []
    for idx, inp in enumerate(sorted(input_paths), 1):
        cs = propose_run(base_dir, inp)
        run_id = cs["run_id"]
        entry = {
            "input": inp,
            "run_id": run_id,
            "propose_status": cs["status"],
            "review_required": cs.get("review_required", False),
            "validate_status": None,
            "commit_result": None,
            "compile_result": None,
            "stopped_at_gate": None,
        }
        if cs["status"] == "NO_CHANGE":
            entry["stopped_at_gate"] = "duplicate_no_change"
            results.append(entry)
            continue

        val_cs = validate_run(base_dir, run_id)
        entry["validate_status"] = val_cs["status"]
        entry["review_required"] = val_cs.get("review_required", False)

        if val_cs["status"] == "PENDING_REVIEW" or val_cs.get("review_required"):
            entry["stopped_at_gate"] = "human_approval_required"
            results.append(entry)
            continue
        if val_cs["status"] != "VALIDATED":
            entry["stopped_at_gate"] = f"validation_{val_cs['status'].lower()}"
            results.append(entry)
            continue

        if val_cs.get("review_required"):
            entry["stopped_at_gate"] = "human_approval_required"
            results.append(entry)
            continue

        if auto_commit_low_risk:
            cres = commit_run(base_dir, run_id)
            entry["commit_result"] = cres
            if (cres.get("committed") or cres.get("status") == "COMMITTED") and compile_on_commit:
                comp_res = compile_knowledge(
                    base_dir,
                    scope="full",
                    run_id=run_id,
                    output_dir=output_dir,
                    allow_sandbox=allow_sandbox,
                )
                entry["compile_result"] = {
                    "status": comp_res.get("status"),
                    "total_artifact_files": comp_res.get("total_artifact_files"),
                    "compiled_counts": comp_res.get("compiled_counts"),
                }
        else:
            entry["stopped_at_gate"] = "awaiting_manual_commit"

        results.append(entry)

    return {
        "action": "ops.ingest-batch",
        "total_inputs": len(input_paths),
        "results": results,
    }


def generate_daily_digest(base_dir: str, output_path: str = None) -> dict:
    status = get_ops_status(base_dir)
    reviews = get_pending_reviews(base_dir)
    lines = [
        f"# SCI Radar 每日运行摘要 ({status['timestamp'][:10]})",
        "",
        f"- **运行环境**: `{status['store_environment']}` | **Manifest**: `{status['manifest_id']}` | **Digest 校验**: `{'PASS' if status['digest_match'] else 'FAIL'}`",
        f"- **知识库规模**: Entity `{status['store_counts'].get('Entity', 0)}` / Study `{status['store_counts'].get('Study', 0)}` / Case `{status['store_counts'].get('Case', 0)}` / Evidence `{status['store_counts'].get('Evidence', 0)}` / Fact `{status['store_counts'].get('Fact', 0)}` / Event `{status['store_counts'].get('Event', 0)}`",
        f"- **待处理审批 ChangeSet**: `{reviews['pending_changesets_count']}` | **待分配候选对象**: `{reviews['pending_candidates_count']}` | **开放冲突**: `{reviews['open_conflicts_count']}`",
        f"- **Wiki 编译状态**: `{'已同步' if status['wiki_input_manifest_id'] == status['manifest_id'] else '待增量编译'}` (目标 Manifest: `{status['wiki_input_manifest_id']}`, 产物 `{status['wiki_total_artifact_files']}` 份)",
        "",
        "## 最近运行记录 (Runs)",
        "| Run ID | Raw ID | 状态 | 需人工审批 | 操作数 | Manifest |",
        "|---|---|---|---|---|---|",
    ]
    for r in status["recent_runs"]:
        lines.append(
            f"| `{r['run_id']}` | `{r.get('raw_id') or '-'}` | `{r['status']}` | `{r['review_required']}` | `{r['operations_count']}` | `{r.get('committed_manifest_id') or '-'}` |"
        )
    md = "\n".join(lines) + "\n"
    if output_path:
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(md)
    return {"action": "ops.daily-digest", "output_path": output_path, "markdown": md}


def generate_weekly_report(base_dir: str, output_path: str = None) -> dict:
    status = get_ops_status(base_dir)
    reviews = get_pending_reviews(base_dir)
    runs = _list_runs(base_dir)
    committed_runs = [r for r in runs if r["status"] == "COMMITTED"]
    lines = [
        f"# SCI Radar 每周运行与风险报告 ({status['timestamp'][:10]})",
        "",
        "## 1. 基线与安全状态",
        f"- **Manifest ID**: `{status['manifest_id']}` (Store Digest 一致性: `{'通过' if status['digest_match'] else '异常'}`)",
        f"- **运行模式**: `{status['automation_mode']}`",
        f"- **累计增量 Run**: `{len(runs)}` 次（已提交 COMMITTED: `{len(committed_runs)}` 次）",
        "",
        "## 2. 积压与待审批事项",
        f"- **待人工审批/拦截 ChangeSet**: `{reviews['pending_changesets_count']}` 项",
        f"- **待分配正式 ID 候选对象**: `{reviews['pending_candidates_count']}` 项",
        f"- **历史待加工队列 (K2.1 遗留)**: 共 `{reviews['historical_queue']['total_items']}` 项（候选事实 `{reviews['historical_queue']['candidate_facts_count']}` + 待加工来源 `{reviews['historical_queue']['pending_sources_count']}`）",
        f"- **开放中知识冲突 (Conflict)**: `{reviews['open_conflicts_count']}` 项",
    ]
    if reviews["pending_changesets"]:
        lines.extend(["", "### 待审批 ChangeSet 明细"])
        for pc in reviews["pending_changesets"]:
            lines.append(f"- `{pc['run_id']}` (`{pc['status']}`, review_required=`{pc['review_required']}`, raw=`{pc.get('raw_id')}`)")
    md = "\n".join(lines) + "\n"
    if output_path:
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(md)
    return {"action": "ops.weekly-report", "output_path": output_path, "markdown": md}
