from knowledge.compiler.study_policy import partition_studies, partition_entity_studies, eligible_entity_cases
from knowledge.compiler.snapshot_compiler import classify_entity_research_stage
from knowledge.compiler.wiki_compiler import _collect_conflicts_for_entity, _collect_facts_for_entity, _partition_facts, crest_registry_limit


def _operation_label(operation):
    """Render the canonical K3 operation fields in the change narrative."""
    return " ".join("`" + str(operation.get(key) or "未提供") + "`"
                    for key in ("operation", "model", "target_id"))


def _extract_population_summary(entity_id: str, ctx: dict) -> str:
    study_ids = ctx["entity_to_studies"].get(entity_id, [])
    case_ids = ctx["entity_to_cases"].get(entity_id, [])
    study_ids, _, _ = partition_entity_studies(entity_id, ctx)
    case_ids = eligible_entity_cases(entity_id, ctx)
    stages = set()
    ais_set = set()
    levels = set()
    for sid in study_ids:
        pop = ctx["studies"][sid].get("population", {})
        if pop.get("injury_stage") and pop.get("injury_stage") not in ("unspecified", "NR"):
            stages.add(pop["injury_stage"])
        for a in pop.get("ais") or []:
            if a and a != "NR":
                ais_set.add(a)
        if pop.get("neurological_level"):
            levels.add(str(pop["neurological_level"]))
    for cid in case_ids:
        cs = ctx["cases"][cid]
        if cs.get("ais_grade") and cs.get("ais_grade") not in ("NR", "Pending"):
            ais_set.add(cs["ais_grade"])
        if cs.get("neurological_level") and "Pending" not in str(cs["neurological_level"]):
            levels.add(str(cs["neurological_level"]))
    parts = []
    if stages:
        parts.append(f"分期: {', '.join(sorted(stages))}")
    if levels:
        parts.append(f"节段: {', '.join(sorted(levels))}")
    if ais_set:
        parts.append(f"AIS: {', '.join(sorted(ais_set))}")
    return "；".join(parts) if parts else "结构化适用人群字段待补采（参考冻结档案 `archived_only_unatomized` 适用边界）"


def compile_entity_intelligence(entity_id: str, ctx: dict, snapshot_history: list = None) -> tuple:
    """
    K4-05 & C03: 7-section structured Intelligence report.
    - Separates 【原始事实】, 【证据评价】, 【推断性判断】.
    - Evaluates by product/tech route/research stage/population rather than generic record counts.
    - Reports newly added knowledge only from actual committed ChangeSet or Snapshot diffs.
    """
    ent = ctx["entities"][entity_id]
    all_facts = _collect_facts_for_entity(entity_id, ctx)
    parts = _partition_facts(all_facts)
    conflicts = _collect_conflicts_for_entity(entity_id, ctx)
    study_ids = ctx["entity_to_studies"].get(entity_id, [])
    case_ids = ctx["entity_to_cases"].get(entity_id, [])
    events = sorted(ctx["entity_to_events"].get(entity_id, []), key=lambda x: str(x.get("occurred_at", "")))
    stage_info = classify_entity_research_stage(entity_id, ctx, parts)
    study_ids = stage_info["eligible_studies"]
    case_ids = stage_info["confirmed_cases"]
    pop_summary = _extract_population_summary(entity_id, ctx)
    tech_routes = "、".join((ent.get("technology_tags") or ent.get("tech_routes")) or ["未标注"])

    lines = [
        f"# Intelligence 研究进展分析：{ent['canonical_name_zh']}（`{entity_id}`）",
        "",
        f"- **基线 Manifest**：`{ctx['manifest']['manifest_id']}` | **编译器**：`K4-V1.1` | **技术路线**：{tech_routes}",
        "- **声明**：本分析严格区分【原始事实】、【证据评价】与【推断性判断】，不自动生成未经批准的证据评分或患者治疗建议。",
        "",
        "## 1. 已经发生的实质变化",
        f"- **【证据评价】** 主体 **{ent['canonical_name_zh']}**（技术路线：{tech_routes}）当前所处阶段为：**{'、'.join(stage_info['stages_present'])}**；结构化适用人群特征：{pop_summary}。",
    ]

    if stage_info["commercial_signals"]:
        for sig in stage_info["commercial_signals"]:
            lines.append(f"- **【原始事实】** 特定 SCI 适应症监管许可：{sig}。")
    if stage_info["registered_studies"]:
        for sid in stage_info["registered_studies"]:
            st = ctx["studies"][sid]
            lines.append(f"- **【原始事实】** 注册/确证性临床研究 `{sid}`（{st.get('title')}）：招募 `{st.get('status', {}).get('recruitment')}`，结果 `{st.get('status', {}).get('results')}`。")
    if stage_info["early_studies"]:
        for sid in stage_info["early_studies"][:4]:
            st = ctx["studies"][sid]
            lines.append(f"- **【原始事实】** 早期人体探索研究 `{sid}`（{st.get('title')}）：招募 `{st.get('status', {}).get('recruitment')}`，结果 `{st.get('status', {}).get('results')}`。")
    if stage_info["preclinical_studies"]:
        lines.append(f"- **【原始事实】** 临床前/动物研究：{', '.join(stage_info['preclinical_studies'])}（已与人体疗效隔离）。")
    if events:
        for ev in events[-3:]:
            label = "登记事件" if ev.get("verification_status") == "verified" else "待核验事件"
            lines.append(f"- **【证据记录】** {label} `{ev['event_id']}`（{ev.get('occurred_at')}）：{(ev.get('title') or ev.get('summary'))}。")

    lines.append(f"- **【证据评价】** 待核验研究 {len(stage_info['pending_studies'])} 项，未纳入阶段判断。")
    lines += ["", "## 2. 相对既往知识新增了什么"]
    cs = ctx.get("changeset")
    hist = snapshot_history or []
    if cs:
        ops = cs.get("operations", [])
        lines.append(
            f"- **【原始事实】** 本次由已提交增量变更集 `{cs.get('run_id')}`（`committed_manifest_id={cs.get('committed_manifest_id')}`）触发，共包含 {len(ops)} 项原子操作："
        )
        for op in ops[:5]:
            lines.append(f"  - {_operation_label(op)}")
    elif len(hist) >= 2:
        prev, curr = hist[-2], hist[-1]
        new_facts = sorted(set(curr.get("fact_revision_refs", {}).keys()) - set(prev.get("fact_revision_refs", {}).keys()))
        new_events = sorted(set(curr.get("event_ids", [])) - set(prev.get("event_ids", [])))
        lines.append(
            f"- **【证据评价】** 对比上一历史快照 `{prev.get('snapshot_id')}` 与当前快照 `{curr.get('snapshot_id')}`：新增原子 Fact {len(new_facts)} 条（{', '.join(new_facts) or '无'}），新增事件 {len(new_events)} 条（{', '.join(new_events) or '无'}）。"
        )
    else:
        lines.append(
            "- **【证据评价】** 当前为初始基线编译（无已提交增量 `ChangeSet` 且无既往可比 `Snapshot` 基线），尚无可比版本差异，**不将历史存量记录的重新编译视为新增研究成果**。"
        )

    lines += ["", "## 3. 证据能够支持哪些结论"]
    if note := crest_registry_limit(study_ids, ctx):
        lines.append(f"- **【登记观察】** {note}")
    if parts["verified"]:
        for ft in parts["verified"][:8]:
            ev_ids = ", ".join(fe["evidence_id"] for fe in ft.get("fact_evidences", []))
            lines.append(
                f"- **【原始事实】** `{ft['fact_id']}` (`{ft['verification_status']}`): `{ft['subject_ref']}` 的 `{ft['predicate']}` = `{ft['value']}` ({ft.get('unit') or 'text'})，依据 `{ev_ids}`。"
            )
    else:
        lines.append("- **【证据评价】** 当前权威 Store 尚无已核实人体定量原子 Fact，仅可依据研究注册状态与 `archived_only_unatomized` 历史档案追踪其研发动向。")

    lines += [
        "",
        "## 4. 证据不能支持哪些结论",
        "- **【证据评价】** 以下内容严禁用于外推普遍临床疗效或安全性：",
        f"  - {len(parts['pending'])} 条 `Pending` / 未拆分候选事实（尚缺完整原子化核验）；",
        f"  - {len(conflicts)} 项开放冲突（{', '.join(c['conflict_id'] for c in conflicts) or '无'}）；",
        f"  - {len(parts['isolated_preclinical'])} 条动物/体外实验与 {len(parts['isolated_non_sci'])} 条非 SCI 适应证记录；",
        "  - 个案报道（如有）不能替代大样本对照试验证明普遍疗效；计划入组（`planned`）不能等同于实际入组（`enrolled`）；冻结历史背景（`archived_only_unatomized`）不能直接作为已核实定量依据。",
        "",
        "## 5. 对患者的实际意义",
    ]
    if stage_info["commercial_signals"]:
        lines.append(
            f"- **【推断性判断】** 该主体已有部分产品获得特定监管许可信号（{'; '.join(stage_info['commercial_signals'])}），但仍须严格核对获批适应证、使用场景（如居家/门诊）及纳入损伤节段边界；其余在研管线尚不能替代标准临床治疗。"
        )
    elif stage_info["registered_studies"]:
        lines.append(
            f"- **【推断性判断】** 核心管线已推进至注册/确证性临床阶段（{', '.join(stage_info['registered_studies'])}），对符合入排标准（{pop_summary}）的患者具有临床试验关注价值，但最终安全性与有效性仍待完整终点读出与上市审批。"
        )
    elif stage_info["early_studies"] or case_ids:
        lines.append(
            "- **【推断性判断】** 当前主要处于早期人体探索或个案概念验证阶段，样本量有限且多数对照/长期随访仍在完善中，现阶段仅具备科研追踪意义，不构成临床治疗推荐。"
        )
    else:
        lines.append(
            "- **【推断性判断】** 尚无经独立核实的人体 SCI 疗效证据，现阶段对患者不具备直接临床可及性或治疗意义。"
        )

    lines += [
        "",
        "## 6. 距离临床应用的主要障碍",
        f"- **【推断性判断】** 围绕「{tech_routes}」路线的主要障碍包括：关键定量终点与随访数据尚处于 `Pending`（{len(parts['pending'])} 条）、开放冲突待裁决（{len(conflicts)} 项），以及多中心随机对照确证、长期安全性与医保/监管准入路径尚未全部打通。",
        "",
        "## 7. 后续值得观察的指标",
        f"- **【证据评价】** 下次计划复核时间：`{ent.get('next_review_at')}`。",
        f"- 建议按管线跟踪：{'、'.join(study_ids[:4]) or '暂无在研注册试验'} 的实际入组（`enrolled`）与完成（`completed`）进展、核心量表（UEMS/LEMS/GRASSP/AIS）同行评审披露、SAE/AE 安全性事件及开放冲突裁决。",
    ]

    return "\n".join(lines) + "\n", {
        "entity_id": entity_id,
        "verified_fact_count": len(parts["verified"]),
        "pending_fact_count": len(parts["pending"]),
        "conflict_count": len(conflicts),
        "primary_stage": stage_info["primary_stage"],
    }
