import hashlib
import json
import os
import time
import yaml

from knowledge.compiler.wiki_compiler import _collect_conflicts_for_entity, _collect_facts_for_entity, _partition_facts, crest_registry_limit


from knowledge.compiler.study_policy import SCI_CONDITIONS, partition_studies, partition_entity_studies, confirmed_entity_study_ids, eligible_entity_cases, study_eligibility
from knowledge.compiler.regulatory_policy import sci_marketing_decisions
import re


def _is_sci_study(study: dict) -> bool:
    return study.get("condition") in SCI_CONDITIONS


def _compute_state_signature(entity_id: str, manifest_id: str, fact_rev_refs: dict, event_ids: list, conflict_ids: list, excluded_studies=None, policy_state=None) -> str:
    payload = {
        "entity_id": entity_id,
        "input_manifest_id": manifest_id,
        "fact_revision_refs": fact_rev_refs,
        "event_ids": sorted(event_ids),
        "conflict_ids": sorted(conflict_ids),
    }
    if excluded_studies:
        payload["sci_condition_policy"] = "v1"
        payload["excluded_studies"] = sorted(excluded_studies)
    if policy_state is not None:
        payload["eligibility_policy"] = "v2"
        payload["policy_state"] = policy_state
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def classify_entity_research_stage(entity_id: str, ctx: dict, parts: dict) -> dict:
    """
    C03: Classify entity into explicit stage buckets:
    - commercialized_or_cleared (已商业化/获批上市)
    - registered_clinical (注册临床阶段: Phase 2/3, GCP, pivotal)
    - early_human_exploration (早期人体探索阶段: IIT, Phase 1, 个案/PoC)
    - preclinical_only (临床前研究阶段)
    - monitoring_no_confirmed_study (尚无确认研究阶段)
    """
    study_ids = ctx["entity_to_studies"].get(entity_id, [])
    case_ids = ctx["entity_to_cases"].get(entity_id, [])
    events = ctx["entity_to_events"].get(entity_id, [])

    decisions = sci_marketing_decisions(events, ctx.get("evidence", {}))
    commercial_signals = [
        f"{d['event_id']}: {d['authority']} / {d['product_id']} / {d['indication']} / "
        f"{d['region']} / {d['decision']} / {d['decided_at']} / {', '.join(d['evidence_ids'])}"
        for d in decisions
    ]
    eligible, pending, excluded = partition_entity_studies(entity_id, ctx)
    registered_studies, early_studies, preclinical_studies = [], [], []
    for sid in eligible:
        st = ctx["studies"][sid]
        stype = st.get("study_type", "")
        phase = str((st.get("design") or {}).get("phase", "")).upper()
        title = str(st.get("title", "")).upper()
        phase_pattern = r"(?:PHASE\s*(?:2|3|II|III)(?![A-Z0-9])|(?:II|III|Ⅱ|Ⅲ)\s*期|PIVOTAL)"
        if stype in ("animal_study", "preclinical"):
            preclinical_studies.append(sid)
        elif stype == "clinical_trial":
            if re.search(phase_pattern, phase) or re.search(phase_pattern, title):
                registered_studies.append(sid)
            else:
                early_studies.append(sid)
        elif stype in ("case_report", "observational", "observational_clinical"):
            early_studies.append(sid)
    confirmed_cases = eligible_entity_cases(entity_id, ctx)

    stages_present = []
    if commercial_signals:
        stages_present.append("已获特定 SCI 适应症监管许可")
    if registered_studies:
        stages_present.append("注册临床阶段")
    if early_studies or confirmed_cases:
        stages_present.append("早期人体探索阶段")
    if preclinical_studies:
        stages_present.append("临床前研究阶段")
    if not stages_present:
        stages_present.append("监测跟踪中（暂无已确认临床/前临床研究）")

    return {
        "primary_stage": stages_present[0],
        "stages_present": stages_present,
        "commercial_signals": commercial_signals,
        "registered_studies": registered_studies,
        "early_studies": early_studies,
        "preclinical_studies": preclinical_studies,
        "eligible_studies": eligible, "pending_studies": pending,
        "excluded_studies": excluded, "confirmed_cases": confirmed_cases,
        "regulatory_decisions": decisions,
    }


def compile_entity_snapshot(entity_id: str, ctx: dict, snapshots_root: str) -> dict:
    """
    K4-04 & C03: Append-only KnowledgeSnapshot compiler.
    - Never overwrites historical snapshots.
    - Idempotent: if latest snapshot has identical state_signature, does not create a duplicate.
    - Stores concrete stage judgments & evidence basis (not just counts).
    """
    ent = ctx["entities"][entity_id]
    manifest_id = ctx["manifest"]["manifest_id"]
    all_facts = _collect_facts_for_entity(entity_id, ctx)
    parts = _partition_facts(all_facts)
    conflicts = _collect_conflicts_for_entity(entity_id, ctx)
    study_ids = ctx["entity_to_studies"].get(entity_id, [])
    case_ids = ctx["entity_to_cases"].get(entity_id, [])
    events = ctx["entity_to_events"].get(entity_id, [])
    event_ids = sorted({ev["event_id"] for ev in events})
    conflict_ids = [cf["conflict_id"] for cf in conflicts]

    fact_rev_refs = {f["fact_id"]: f.get("revision", 1) for f in all_facts}
    confirmed_links = confirmed_entity_study_ids(entity_id, ctx)
    excluded = [sid for sid in study_ids if not _is_sci_study(ctx["studies"][sid]) or sid not in confirmed_links]
    policy_state = {
        "studies": {sid: ctx["studies"][sid] for sid in sorted(study_ids)},
        "cases": {cid: ctx.get("cases", {}).get(cid) for cid in sorted(case_ids)},
        "events": events,
        "evidence": {eid: ctx.get("evidence", {}).get(eid)
                     for ev in events for eid in ev.get("evidence_ids", [])},
    }
    state_sig = _compute_state_signature(entity_id, manifest_id, fact_rev_refs, event_ids, conflict_ids, excluded, policy_state)

    ent_snap_dir = os.path.join(snapshots_root, entity_id)
    os.makedirs(ent_snap_dir, exist_ok=True)
    hist_path = os.path.join(ent_snap_dir, "snapshot_history.yaml")
    history = []
    if os.path.exists(hist_path):
        with open(hist_path, "r", encoding="utf-8") as f:
            history = yaml.safe_load(f) or []

    if history and history[-1].get("state_signature") == state_sig:
        latest = history[-1]
        return {
            "entity_id": entity_id,
            "snapshot_id": latest["snapshot_id"],
            "created": False,
            "history_count": len(history),
            "history": history,
        }

    seq = len(history) + 1
    snap_id = f"SNAP-{entity_id}-{seq:04d}"
    gen_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    stage_info = classify_entity_research_stage(entity_id, ctx, parts)
    key_verified_facts = [
        f"{f['fact_id']}({f['predicate']}={f['value']})" for f in parts["verified"][:6]
    ]
    key_evidences = sorted({
        fe["evidence_id"]
        for f in parts["verified"]
        for fe in f.get("fact_evidences", [])
    })[:8]

    study_stages = sorted({ctx["studies"][sid].get("study_type", "unknown") for sid in study_ids})
    all_clinical_trials = [sid for sid in study_ids if ctx["studies"][sid].get("study_type") == "clinical_trial"]
    clinical_trials = [sid for sid in all_clinical_trials if sid in stage_info["eligible_studies"]]
    has_human_verified = len(parts["verified"]) > 0

    stage_label_str = "、".join(stage_info["stages_present"])
    if stage_info["commercial_signals"]:
        stage_judgment = (
            f"已出现特定 SCI 适应症监管许可（{'; '.join(stage_info['commercial_signals'])}），"
            f"同时伴随在研/探索性研究（{', '.join(study_ids[:4]) or '无'}）。"
        )
    elif stage_info["registered_studies"]:
        stage_judgment = (
            f"已进入注册/确证性临床阶段（{', '.join(stage_info['registered_studies'])}），"
            f"但尚无全面商业化上市批准记录。"
        )
    elif stage_info["early_studies"] or stage_info["confirmed_cases"]:
        stage_judgment = (
            f"处于早期人体探索/概念验证阶段（研究: {', '.join(stage_info['early_studies'][:4]) or '无'}；"
            f"病例: {', '.join(stage_info['confirmed_cases'][:4]) or '无'}），尚未完成大样本确证。"
        )
    elif stage_info["preclinical_studies"]:
        stage_judgment = f"目前仅见临床前/动物研究记录（{', '.join(stage_info['preclinical_studies'])}），尚未进入人体临床验证。"
    else:
        stage_judgment = "当前权威 Store 尚无已确认的人体或临床前研究记录，处于持续监测状态。"

    snapshot_obj = {
        "snapshot_id": snap_id,
        "entity_id": entity_id,
        "generated_at": gen_at,
        "input_manifest_id": manifest_id,
        "fact_revision_refs": fact_rev_refs,
        "event_ids": event_ids,
        "conflict_ids": conflict_ids,
        "compiler_version": "K4-V1.1",
        "state_signature": state_sig,
        "research_stage_and_clinical_status": {
            "primary_stage": stage_info["primary_stage"],
            "stages_present": stage_info["stages_present"],
            "study_count": len(stage_info["eligible_studies"]),
            "linked_study_count": len(study_ids),
            "pending_study_count": len(stage_info["pending_studies"]),
            "pending_study_ids": stage_info["pending_studies"],
            "excluded_study_ids": stage_info["excluded_studies"],
            "regulatory_decisions": stage_info["regulatory_decisions"],
            "clinical_trial_count": len(clinical_trials),
            "all_clinical_trial_count": len(all_clinical_trials),
            "excluded_clinical_trial_ids": sorted(set(all_clinical_trials) - set(clinical_trials)),
            "case_count": len(case_ids),
            "study_types_present": study_stages,
            "registered_studies": stage_info["registered_studies"],
            "early_studies": stage_info["early_studies"],
            "preclinical_studies": stage_info["preclinical_studies"],
        },
        "evidence_level_and_basis": {
            "verified_or_partial_fact_count": len(parts["verified"]),
            "key_verified_facts": key_verified_facts,
            "key_evidence_ids": key_evidences,
            "pending_fact_count": len(parts["pending"]),
            "isolated_preclinical_count": len(parts["isolated_preclinical"]),
            "isolated_non_sci_count": len(parts["isolated_non_sci"]),
            "open_conflict_count": len(conflicts),
            "basis_note": f"阶段判断基于主体技术路线（{'、'.join((ent.get('technology_tags') or ent.get('tech_routes')) or [])}）、关联研究阶段（{stage_label_str}）及已核实原子 Fact/Evidence，不自动生成未批准的 E0-E7 评分。",
        },
        "current_assessment": (
            f"主体 {ent['canonical_name_zh']}（技术路线：{'、'.join((ent.get('technology_tags') or ent.get('tech_routes')) or ['未标注'])}）"
            f"当前所处阶段：{stage_label_str}。{stage_judgment}"
        ),
        "key_uncertainties": (
            f"存在 {len(parts['pending'])} 条待核验/未拆分候选事实及 {len(conflicts)} 项开放冲突（{', '.join(conflict_ids) or '无'}），"
            f"且 {len(parts['isolated_preclinical'])} 条临床前数据与 {len(parts['isolated_non_sci'])} 条非 SCI 数据已物理隔离。"
        ),
        "patient_relevance": (
            "已有经核实人体研究/监管许可线索，但患者实际获益仍受限于入排人群边界、长期随访及监管适应证范围。"
            if (stage_info["commercial_signals"] or clinical_trials or stage_info["confirmed_cases"]) and has_human_verified
            else "目前缺乏经独立核实的人体 SCI 确定性疗效证据，尚不构成临床治疗推荐依据。"
        ),
        "risks_and_watchlist": {
            "open_conflicts": conflict_ids,
            "next_review_at": ent.get("next_review_at"),
            "watch_indicators": ["开放冲突裁决证据", "在研试验入组与随访终点披露", "Pending 候选事实核验晋升"],
        },
    }

    if note := crest_registry_limit(study_ids, ctx):
        snapshot_obj["research_stage_and_clinical_status"]["crest_registry_observation"] = note
    history.append(snapshot_obj)
    tmp_hist = f"{hist_path}.tmp.{os.getpid()}"
    with open(tmp_hist, "w", encoding="utf-8") as f:
        yaml.safe_dump(history, f, allow_unicode=True, sort_keys=False)
    os.replace(tmp_hist, hist_path)

    md_lines = [
        f"# KnowledgeSnapshot：`{snap_id}` — {ent['canonical_name_zh']}（`{entity_id}`）",
        "",
        f"- **Generated At**: `{gen_at}` | **Input Manifest**: `{manifest_id}` | **Compiler**: `K4-V1.1`",
        f"- **State Signature**: `{state_sig[:16]}...` | **历史快照序号**: #{seq}",
        "",
        "## 1. 研究阶段与临床状态",
        f"- **阶段判定**：`{stage_label_str}`",
        f"- **关联研究与病例**：共 {len(stage_info['eligible_studies'])} 项已确认 SCI 研究，待核验 {len(stage_info['pending_studies'])} 项（注册临床: {len(stage_info['registered_studies'])}、早期探索: {len(stage_info['early_studies'])}、临床前: {len(stage_info['preclinical_studies'])}），{len(case_ids)} 例病例。",
        "",
        "## 2. 证据等级及其依据",
        f"- **关键已核实事实**：{'; '.join(key_verified_facts) or '暂无已核实定量原子事实'}",
        f"- **关键原始证据**：{', '.join(key_evidences) or '无'}",
        f"- **隔离计数**：Pending {len(parts['pending'])} 条 | 临床前 {len(parts['isolated_preclinical'])} 条 | 非 SCI {len(parts['isolated_non_sci'])} 条 | 开放冲突 {len(conflicts)} 项。",
        f"- **依据说明**：{snapshot_obj['evidence_level_and_basis']['basis_note']}",
        "",
        "## 3. 当前阶段性判断",
        f"- {snapshot_obj['current_assessment']}",
        "",
        "## 4. 关键不确定性",
        f"- {snapshot_obj['key_uncertainties']}",
        "",
        "## 5. 患者相关性",
        f"- {snapshot_obj['patient_relevance']}",
        "",
        "## 6. 风险及后续观察指标",
        f"- 开放冲突：{', '.join(conflict_ids) or '无'} | 下次复核：`{ent.get('next_review_at')}`",
    ]
    if note := crest_registry_limit(study_ids, ctx):
        md_lines.insert(md_lines.index("## 2. 证据等级及其依据") - 1, f"- {note}")
    md_path = os.path.join(ent_snap_dir, f"{snap_id}.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(md_lines) + "\n")

    return {
        "entity_id": entity_id,
        "snapshot_id": snap_id,
        "created": True,
        "history_count": len(history),
        "history": history,
    }
