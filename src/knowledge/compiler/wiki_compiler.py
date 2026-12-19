import os
import re
from knowledge.compiler.study_policy import partition_studies, partition_entity_studies, eligible_entity_cases


def _ev_citation(ev_id: str, evidence_map: dict) -> str:
    ev = evidence_map.get(ev_id)
    if not ev:
        return f"`{ev_id}` (missing)"
    url = ev.get("source_url") or ""
    stype = ev.get("source_type", "unknown")
    loc = (", ".join(f"{k}:{v}" for k, v in ev.get("locator", {}).items() if v) if isinstance(ev.get("locator"), dict) else str(ev.get("locator", "")))
    if url:
        return f"`{ev_id}` ([{stype}]({url}), 定位: {loc})"
    return f"`{ev_id}` ({stype}, 定位: {loc})"


def _collect_facts_for_entity(entity_id: str, ctx: dict) -> list:
    facts = {}
    for ft in ctx["facts_by_subject"].get(entity_id, []):
        facts[ft["fact_id"]] = ft
    study_ids, _, _ = partition_entity_studies(entity_id, ctx)
    for sid in study_ids:
        for ft in ctx["facts_by_subject"].get(sid, []):
            facts[ft["fact_id"]] = ft
    for cid in eligible_entity_cases(entity_id, ctx):
        for ft in ctx["facts_by_subject"].get(cid, []):
            facts[ft["fact_id"]] = ft
    return sorted(facts.values(), key=lambda x: x["fact_id"])


def _collect_conflicts_for_entity(entity_id: str, ctx: dict) -> list:
    cset = {}
    targets = {entity_id} | set(ctx["entity_to_studies"].get(entity_id, [])) | set(ctx["entity_to_cases"].get(entity_id, []))
    for tgt in targets:
        for cf in ctx["conflicts_by_target"].get(tgt, []):
            cset[cf["conflict_id"]] = cf
    return sorted(cset.values(), key=lambda x: x["conflict_id"])


def crest_registry_limit(study_ids, ctx):
    """Use the isolated corrected sample projection, not legacy report prose."""
    sid = "STD-NCT07964788"
    if sid not in study_ids:
        return None
    st = ctx["studies"][sid]
    s = st["status"]
    ss = st["sample_size"]
    if s.get("registry_updated_at") != "2026-12-07" or s.get("recruitment") != "RECRUITING":
        return None
    if ss.get("planned") != 13 or any(ss.get(k) is not None for k in ("enrolled", "treated", "completed")):
        return None
    return f"CREST（{sid}）：登记公开于 {s['registry_updated_at']}，报告 {s['recruitment']}；计划 13 人，实际入组、治疗、完成随访人数均未报告。公开日期不代表开始招募或首例入组日期。"


def _partition_facts(facts: list) -> dict:
    verified = []
    pending = []
    isolated_non_sci = []
    isolated_preclinical = []
    for ft in facts:
        ind = ft.get("indication_scope", "spinal_cord_injury")
        vstat = ft.get("verification_status", "")
        vstate = ft.get("value_state", "")
        spec = ft.get("species", "human")
        if ind == "non_sci_isolated":
            isolated_non_sci.append(ft)
        elif spec and spec not in ("human", "unknown", "NR"):
            isolated_preclinical.append(ft)
        elif vstat not in ("verified", "partially_verified") or vstate in ("pending", "Pending"):
            pending.append(ft)
        else:
            verified.append(ft)
    return {
        "verified": verified,
        "pending": pending,
        "isolated_non_sci": isolated_non_sci,
        "isolated_preclinical": isolated_preclinical,
    }


def _frozen_bg_block(entity_id: str, sec_num: str, ctx: dict, sem_key: str = None, max_chars: int = 2400) -> str:
    fv = ctx["frozen_v21"].get(entity_id, {})
    pstat = fv.get("parse_status", "source_missing")
    src = fv.get("source_file") or "未找到冻结源文件"
    if pstat == "source_missing":
        return "> [冻结基线状态: `source_missing` — 当前主体未在冻结快照目录找到 V2.1 原文]"
    if pstat == "parse_failed":
        return f"> [冻结基线状态: `parse_failed` | 来源: `{src}` — 源文档存在但章节结构未能解析，请人工核查原文]"

    sec_text = ""
    if sem_key:
        sec_text = fv.get("semantic_sections", {}).get(sem_key, "")
    if not sec_text:
        sec_text = fv.get("sections", {}).get(sec_num, "")
    if not sec_text:
        return f"> [冻结基线状态: `parsed_ok` | 来源: `{src}` | 知识状态: `archived_only_unatomized` — 本章在 V2.1 原文中无对应独立段落]"

    snippet = sec_text[:max_chars] + ("..." if len(sec_text) > max_chars else "")
    return (
        f"> [历史来源背景引用 | 来源: `{src}` | 解析状态: `{pstat}` | 知识状态: `archived_only_unatomized`（尚未完成逐条原子化核验，不得冒充 `verified Fact`；若历史档案中的研究状态、归属或数值与上方权威 Store 不一致，均以最新权威 Store 为准，历史表述视为已过时）]\n\n"
        f"{snippet}"
    )


def _extract_study_frozen_context(study_id: str, ctx: dict) -> list:
    """
    Extract study-specific historical context from connected Entities' V2.1 frozen documents.
    Clearly tagged as archived_only_unatomized (never promoted to verified Fact).
    """
    st = ctx["studies"][study_id]
    ent_ids = ctx["study_to_entities"].get(study_id, [])
    tokens = []
    for ext in st.get("external_ids", []):
        val = str(ext.get("value", "")).strip()
        if val and len(val) >= 4:
            tokens.append(val)
    title = st.get("title", "")
    # Extract distinctive title keywords (e.g. Up-LIFT, RESTORE, CONNECT, STIMO-BSI, HemON)
    for m in re.findall(r"[A-Za-z][A-Za-z0-9\-]{2,}", title):
        if m.upper() not in ("THE", "AND", "FOR", "SCI", "ARC", "PHASE"):
            tokens.append(m)

    hits = []
    for eid in ent_ids:
        fv = ctx["frozen_v21"].get(eid, {})
        if fv.get("parse_status") != "parsed_ok":
            continue
        src = fv.get("source_file", "")
        text = fv.get("semantic_sections", {}).get("clinical_trials") or fv.get("sections", {}).get("05", "")
        if not text:
            continue
        lines = text.splitlines()
        matched_idx = None
        for idx, line in enumerate(lines):
            if any(tok.lower() in line.lower() for tok in tokens):
                matched_idx = idx
                break
        if matched_idx is not None:
            # Capture subsection around matched_idx until next numbered sub-header or ~22 lines
            start = max(0, matched_idx)
            end = min(len(lines), start + 22)
            for j in range(start + 1, end):
                s = lines[j].strip()
                if re.match(r"^(\d+\)\s+|\d+\.\d+\s+)", s):
                    end = j
                    break
            block = "\n".join(lines[start:end]).strip()
            if crest_registry_limit([study_id], ctx):
                # Historical source bytes stay unchanged. Do not repeat its old inferred
                # counts with wording such as "current" in the compiled study page.
                block = block.replace("；当前入组 0 例 / 完成 0 例", "；该旧版人数推断不再展示（见当前样本量与原档）")
                block = re.sub(r"(?m)^\* 临床结果状态：[^\n]*入组例数为0[^\n]*$",
                               "* 临床结果状态：旧基线的筛选及人数推断已退出当前视图；历史原文仍保留。", block)
            if block:
                hits.append({
                    "entity_id": eid,
                    "source_file": src,
                    "section": "05. 临床试验",
                    "snippet": block[:1600],
                })
    return hits


def compile_entity_wiki(entity_id: str, ctx: dict) -> tuple:
    ent = ctx["entities"][entity_id]
    fv = ctx["frozen_v21"].get(entity_id, {})
    study_ids = ctx["entity_to_studies"].get(entity_id, [])
    case_ids = ctx["entity_to_cases"].get(entity_id, [])
    rels = ctx["entity_to_relations"].get(entity_id, [])
    all_facts = _collect_facts_for_entity(entity_id, ctx)
    parts = _partition_facts(all_facts)
    conflicts = _collect_conflicts_for_entity(entity_id, ctx)
    events = sorted(ctx["entity_to_events"].get(entity_id, []), key=lambda x: str(x.get("occurred_at", "")))

    cited_evidences = set(ent.get("evidence_ids", []))
    for f in all_facts:
        for fe in f.get("fact_evidences", []):
            cited_evidences.add(fe["evidence_id"])
    for r in rels:
        for eid_ref in r.get("evidence_ids", []):
            cited_evidences.add(eid_ref)
    for ev in events:
        for eid_ref in ev.get("evidence_ids", []):
            cited_evidences.add(eid_ref)

    rel_by_target = {r.get("to_ref"): r for r in rels}
    src_ref = (ent.get("baseline_ref") or ent.get("source_archive_ref")) or {}
    _ref_url = src_ref.get("drive_url") or src_ref.get("url") or src_ref.get("snapshot_path")
    src_link = f"[{src_ref.get('title', 'V2.1冻结档案')}]({_ref_url})" if _ref_url else "无"

    lines = [
        f"# {ent['canonical_name_zh']}（`{entity_id}`）主体知识视图",
        "",
        f"- **编译版本**：`K4-V1.1` | **输入 Manifest**：`{ctx['manifest']['manifest_id']}` | **Store 访问模式**：只读投影 | **冻结源解析状态**：`{fv.get('parse_status', 'source_missing')}`",
        "",
        "## 01. 主体基本信息",
        "",
        f"- **主体编号**：`{entity_id}` | **类型**：`{ent.get('entity_type')}` | **优先级**：`{ent.get('priority')}` | **生命周期**：`{ent.get('lifecycle_status')}`",
        f"- **中英文全称**：{ent.get('canonical_name_zh')} / {ent.get('canonical_name_en')}",
        f"- **历史名称与别名**：{'、'.join(ent.get('aliases') or []) or '无'}",
        f"- **国家/地区**：{ent.get('country_region') or '未知'}",
        f"- **技术路线标签**：{'、'.join((ent.get('technology_tags') or ent.get('tech_routes')) or []) or '未标注'}",
        f"- **时间四分字段**：来源更新 `{ent.get('source_updated_at')}` | 最近核验 `{ent.get('last_verified_at')}` | 最新事件 `{ent.get('last_event_at')}` | 下次复核 `{ent.get('next_review_at')}`",
        f"- **冻结基线引用**：{src_link}（SHA-256: `{str(src_ref.get('sha256', ''))[:16]}...`）",
        "",
        "## 02. 研究定位",
        "",
        _frozen_bg_block(entity_id, "02", ctx, sem_key="positioning"),
        "",
        "## 03. 技术原理",
        "",
        _frozen_bg_block(entity_id, "03", ctx, sem_key="tech_principle"),
        "",
        "## 04. 产品与研发管线（隔离 SCI 与非 SCI）",
        "",
        f"- **结构化隔离统计**：非 SCI 隔离事实 **{len(parts['isolated_non_sci'])}** 条 | 临床前（动物/体外）隔离事实 **{len(parts['isolated_preclinical'])}** 条（严禁混入人体 SCI 疗效统计）。",
        "",
        _frozen_bg_block(entity_id, "04", ctx, sem_key="pipeline"),
        "",
        "## 05. 临床试验（含计划与实际入组分离）",
        "",
        f"关联研究共 **{len(study_ids)}** 项（计划入组 `planned`、实际入组 `enrolled`、治疗 `treated`、完成 `completed` 严格分离，未知时保留 `null`）：",
        "",
    ]

    eligible, pending, excluded = partition_entity_studies(entity_id, ctx)
    lines += [f"- 已确认 SCI 研究 {len(eligible)} 项，待核验 {len(pending)} 项，非 SCI、范围未确认或仅作技术/背景关联 {len(excluded)} 项。", ""]
    if note := crest_registry_limit(eligible, ctx):
        lines += [f"- {note}", ""]
    if study_ids:
        lines.append("| Study ID | 研究名称与阶段 | 类型 | 身份状态 | 计划 (planned) | 实际入组 (enrolled) | 招募/结果状态 | 参与角色 | 关联 Fact 数 |")
        lines.append("|---|---|---|---|---:|---:|---|---|---:|")
        for sid in study_ids:
            st = ctx["studies"][sid]
            ss = st.get("sample_size", {})
            stat = st.get("status", {})
            rel = rel_by_target.get(sid, {})
            st_facts = ctx["facts_by_subject"].get(sid, [])
            phase = st.get("design", {}).get("phase") or "NR"
            title_short = (st.get("title") or sid)[:32]
            lines.append(
                f"| [`{sid}`](../studies/{sid}.md) | {title_short} ({phase}) | `{st.get('study_type')}` | `{st.get('identity_status')}` | "
                f"{ss.get('planned') if ss.get('planned') is not None else 'null'} | "
                f"{ss.get('enrolled') if ss.get('enrolled') is not None else 'null'} | "
                f"招募: {stat.get('recruitment')} / 结果: {stat.get('results')} | "
                f"{'、'.join(dict.fromkeys(_study_roles(x) for x in rels if x.get('to_ref') == sid)) or '关联方'} ({rel.get('attribution_status', 'unknown')}) | {len(st_facts)} |"
            )
    else:
        lines.append("- 当前无已关联的结构化 Study 记录。")

    lines += [
        "",
        "## 06. 人体研究成果与量化事实（严格隔离已核实、Pending 与 Conflict）",
        "",
        f"### 6.1 权威已核实 / 部分核实原子事实（{len(parts['verified'])} 条）",
        "",
    ]
    if parts["verified"]:
        for ft in parts["verified"]:
            ev_refs = "; ".join(_ev_citation(fe["evidence_id"], ctx["evidence"]) for fe in ft.get("fact_evidences", []))
            lines.append(
                f"- [`{ft['fact_id']}` rev.{ft.get('revision', 1)}] `{ft['verification_status']}` | `{ft['subject_ref']}` | "
                f"`{ft['predicate']}` = **{ft['value']}** ({ft.get('unit') or 'text'}) | "
                f"生效时间: `{ft.get('effective_at')}` | 证据：{ev_refs}"
            )
    else:
        lines.append("- 暂无已核实的人体定量原子 Fact（未原子化内容见上方历史来源背景引用或 6.3 Pending 队列）。")

    lines += [
        "",
        f"### 6.2 关联病例（{len(case_ids)} 例，共享病例通过 Relation 引用不重复计数）",
        "",
    ]
    if case_ids:
        for cid in case_ids:
            cs = ctx["cases"][cid]
            shared_ents = ctx["case_to_entities"].get(cid, [])
            shared_note = (
                f"（**跨主体共享病例**，关联主体: {', '.join(shared_ents)}，禁止重复累加例数）"
                if len(shared_ents) > 1
                else ""
            )
            lines.append(
                f"- [`{cid}`](../cases/{cid}.md) | 研究: [`{cs.get('study_id')}`](../studies/{cs.get('study_id')}.md) | AIS: `{cs.get('ais_grade')}` | 损伤节段: `{cs.get('neurological_level')}` {shared_note}"
            )
    else:
        lines.append("- 暂无关联独立病例。")

    lines += [
        "",
        f"### 6.3 待核验与未拆分候选事实（{len(parts['pending'])} 条 — 非确定性结论，严禁混入临床疗效）",
        "",
    ]
    if parts["pending"]:
        for ft in parts["pending"]:
            cand = ft.get("candidate_value") or ft.get("value")
            lines.append(
                f"- [`{ft['fact_id']}`] `{ft['predicate']}` | 状态: `Pending`（原核验标记: `{ft.get('verification_status')}`）| 候选内容: {str(cand)[:160]}"
            )
    else:
        lines.append("- 无 Pending 候选事实。")

    lines += [
        "",
        "## 07. 关键论文与原始证据",
        "",
    ]
    if cited_evidences:
        for ev_id in sorted(cited_evidences):
            lines.append(f"- {_ev_citation(ev_id, ctx['evidence'])}")
    else:
        lines.append("- 暂无已挂载原始证据。")

    lines += [
        "",
        "## 08. 发展时间线（严格区分事件发生日期、公布日期、发现日期与核验日期）",
        "",
        f"详见独立时间线视图：[发展时间线](../timelines/entities/{entity_id}_timeline.md)（共 {len(events)} 条去重事件）。",
        "",
    ]
    for ev in events:
        lines.append(
            f"- `{ev['event_id']}` | 发生: `{ev.get('occurred_at')}` (`{(ev.get('time_precision') or ev.get('occurred_at_precision'))}`) | "
            f"公布: `{ev.get('source_date')}` | 发现: `{ev.get('detected_at')}` | {(ev.get('title') or ev.get('summary'))}"
        )

    lines += [
        "",
        f"## 09. 失败、风险与开放冲突（{len(conflicts)} 项开放冲突）",
        "",
    ]
    if conflicts:
        for cf in conflicts:
            lines.append(f"- [`{cf['conflict_id']}`] 状态: `{cf.get('status')}` | 目标: `{cf.get('target_ref')}` | 说明: {cf.get('description')}")
    else:
        lines.append("- 当前无开放冲突记录。")

    lines += [
        "",
        "## 10. 患者价值评估与临床意义（分析判断边界）",
        "",
        f"- **客观依据界定**：基于 **{len(parts['verified'])}** 条权威原子事实与 **{len(study_ids)}** 项关联研究；所有 `Pending`（{len(parts['pending'])} 条）、`Conflict`（{len(conflicts)} 项）与历史未原子化段落（`archived_only_unatomized`）均未纳入确定性患者疗效结论。",
        f"- 详细分管线与分阶段分析见 [Intelligence 研究进展分析](../intelligence/{entity_id}_intelligence.md)。",
        "",
        "## 11. 后续跟踪计划与观察指标",
        "",
        f"- 下次复核日期：`{ent.get('next_review_at')}`；重点跟踪开放冲突解决进展、Pending 候选事实补充核验及在研注册试验入组/结果披露。",
        "",
        "## 12. 研究成果归属与证据映射",
        "",
    ]
    if rels:
        lines.append("| Relation ID | 目标对象 | 关系类型 | 参与角色 | 归属状态 | 证据引用 |")
        lines.append("|---|---|---|---|---|---|")
        for r in sorted(rels, key=lambda x: x["relation_id"]):
            evs = ", ".join(r.get("evidence_ids") or []) or "无"
            lines.append(
                f"| `{r['relation_id']}` | `{r.get('to_ref')}` | `{r.get('relation_type')}` | "
                f"{r.get('entity_role') or r.get('role') or '关联方'} | `{r.get('attribution_status')}` | {evs} |"
            )
    else:
        lines.append("- 暂无 Relation 映射记录。")

    # B02 sandbox preview must retain qualifications without making Pending evidence authoritative.
    if ent.get("baseline_ref", {}).get("version") == "V2.1-E001-B02":
        headings = {"05":"试验口径", "06":"人体结果与样本分母", "08":"注册及发表时间", "09":"风险与版本差异", "10":"患者解读边界", "11":"后续指标"}
        for i, line in reversed(list(enumerate(lines))):
            if not line.startswith("## "):
                continue
            chap = line[3:5]
            if chap in headings and fv.get("sections", {}).get(chap):
                excerpt = fv["sections"][chap]
                lines[i+1:i+1] = ["", f"> B02 待审档案补充：{headings[chap]}。不提升事实验证状态。", "", excerpt, ""]
    return "\n".join(lines) + "\n", {
        "fact_ids": [f["fact_id"] for f in all_facts],
        "evidence_ids": sorted(cited_evidences),
        "study_ids": study_ids,
        "case_ids": case_ids,
        "conflict_ids": [cf["conflict_id"] for cf in conflicts],
    }


def _study_roles(r):
    # An unverified attribution must never be presented as an established role.
    if r.get('attribution_status') != 'verified':
        return '归属待核验'
    return r.get('entity_role') or r.get('role') or '关联方'

def compile_study_wiki(study_id: str, ctx: dict) -> tuple:
    st = ctx["studies"][study_id]
    ent_ids = ctx["study_to_entities"].get(study_id, [])
    case_ids = ctx["study_to_cases"].get(study_id, [])
    rels = ctx["study_to_relations"].get(study_id, [])
    facts = sorted(ctx["facts_by_subject"].get(study_id, []), key=lambda x: x["fact_id"])
    # Also gather Case facts under this Study for full result visibility
    case_facts = []
    for cid in case_ids:
        case_facts.extend(ctx["facts_by_subject"].get(cid, []))
    all_facts = sorted(facts + case_facts, key=lambda x: x["fact_id"])
    parts = _partition_facts(all_facts)
    conflicts = sorted(ctx["conflicts_by_target"].get(study_id, []), key=lambda x: x["conflict_id"])
    events = sorted(ctx["study_to_events"].get(study_id, []), key=lambda x: str(x.get("occurred_at", "")))
    frozen_hits = _extract_study_frozen_context(study_id, ctx)

    cited_evidences = set()
    for f in all_facts:
        for fe in f.get("fact_evidences", []):
            cited_evidences.add(fe["evidence_id"])
    for r in rels:
        for ev_id in r.get("evidence_ids", []):
            cited_evidences.add(ev_id)
    for ev in events:
        for ev_id in ev.get("evidence_ids", []):
            cited_evidences.add(ev_id)

    ss = st.get("sample_size", {})
    des = st.get("design", {})
    pop = st.get("population", {})
    stat = st.get("status", {})
    ext_ids = ", ".join(f"{e.get('scheme')}:{e.get('value')}({e.get('match_status')})" for e in st.get("external_ids", [])) or "无"
    rel_by_ent = {r.get("from_ref"): r for r in rels}

    lines = [
        f"# {st.get('title')}（`{study_id}`）研究知识视图",
        "",
        f"- **编译版本**：`K4-V1.1` | **输入 Manifest**：`{ctx['manifest']['manifest_id']}` | **Store 访问模式**：只读投影",
        f"- **外部注册号/文献标识**：{ext_ids}",
        "",
        "## 1. 研究目的与定位",
        "",
        f"- **研究类型**：`{st.get('study_type')}` | **适应证范围**：`{st.get('condition')}` | **身份状态**：`{st.get('identity_status')}`",
        f"- **注册年份**：`{stat.get('registered')}` | **招募状态**：`{stat.get('recruitment')}` | **结果披露状态**：`{stat.get('results')}`",
        "",
        "## 2. 研究设计与干预措施",
        "",
        f"- **临床分期/类型**：`{des.get('phase')}` | **随机分配**：`{des.get('allocation')}` | **盲法**：`{des.get('masking')}` | **对照组**：`{des.get('comparator')}`",
        f"- **干预措施**：{'、'.join(st.get('interventions') or []) or '未标注'}",
        "",
        "## 3. 受试者人群与入排特征",
        "",
        f"- **物种**：`{pop.get('species')}` | **损伤分期**：`{pop.get('injury_stage')}` | **AIS 分级**：`{', '.join(pop.get('ais') or []) or 'NR'}` | **神经节段**：`{pop.get('neurological_level')}`",
        "",
        "## 4. 样本量口径（计划与实际严格分离）",
        "",
        "| 计划入组 (planned) | 实际入组 (enrolled) | 实际治疗 (treated) | 完成随访 (completed) | 疗效分析集 | 安全性分析集 | 口径说明 |",
        "|---:|---:|---:|---:|---:|---:|---|",
        f"| {ss.get('planned') if ss.get('planned') is not None else 'null'} | "
        f"{ss.get('enrolled') if ss.get('enrolled') is not None else 'null'} | "
        f"{ss.get('treated') if ss.get('treated') is not None else 'null'} | "
        f"{ss.get('completed') if ss.get('completed') is not None else 'null'} | "
        f"{ss.get('efficacy_analysis') if ss.get('efficacy_analysis') is not None else 'null'} | "
        f"{ss.get('safety_analysis') if ss.get('safety_analysis') is not None else 'null'} | {ss.get('status_note', '无')} |",
        "",
        "## 5. 终点指标与已核实研究结果（权威原子事实）",
        "",
    ]
    lineage_labels = {
        "technical_predecessor_distinct_trial": "技术前序（独立试验）",
        "technical_successor_distinct_trial": "技术后续（独立试验）",
    }
    lineage = []
    for link in st.get("related_study_ids", []):
        other = link.get("study_id")
        label = lineage_labels.get(link.get("relation"))
        if label and other in ctx["studies"]:
            lineage.append(f"- **{label}**：[{ctx['studies'][other]['title']}](./{other}.md)；不继承对方的机构角色或受试者分母。")
    if lineage:
        anchor = lines.index("## 2. 研究设计与干预措施")
        lines[anchor:anchor] = lineage + [""]

    if parts["verified"]:
        for ft in parts["verified"]:
            ev_refs = "; ".join(_ev_citation(fe["evidence_id"], ctx["evidence"]) for fe in ft.get("fact_evidences", []))
            lines.append(f"- [`{ft['fact_id']}` rev.{ft.get('revision', 1)}] `{ft['verification_status']}` | `{ft['subject_ref']}` | `{ft['predicate']}` = **{ft['value']}** ({ft.get('unit') or 'text'}) | 证据：{ev_refs}")
    else:
        lines.append("- 当前 Study 名下暂无独立拆分的已核实原子 Fact（请结合关联主体原子 Fact 与第 6 节历史来源背景阅读）。")

    lines += ["", "## 6. 历史来源背景补充（`archived_only_unatomized` — 非 `verified Fact`）", ""]
    if frozen_hits:
        for h in frozen_hits:
            lines.append(
                f"> [历史来源背景引用 | 关联主体: [`{h['entity_id']}`](../entities/{h['entity_id']}.md) | 来源: `{h['source_file']}` | 章节: `{h['section']}` | 知识状态: `archived_only_unatomized`（尚未完成 Study 级结构化原子核验，不得直接提升为 `verified Fact`）]\n"
            )
            lines.append(h["snippet"])
            lines.append("")
    else:
        lines.append("- 关联主体冻结原文中未检索到该研究的额外独立背景段落。")

    lines += [
        "## 7. 待核验 Pending、开放冲突与证据限制",
        "",
        f"- **Pending 候选事实**：{len(parts['pending'])} 条 | **开放冲突**：{len(conflicts)} 项",
    ]
    for ft in parts["pending"]:
        lines.append(f"  - [`{ft['fact_id']}`] `Pending` | `{ft['predicate']}` | 候选: {str(ft.get('candidate_value') or ft.get('value'))[:140]}")
    for cf in conflicts:
        lines.append(f"  - [`{cf['conflict_id']}`] `{cf.get('status')}` | {cf.get('description')}")

    if note := crest_registry_limit([study_id], ctx):
        lines += ["", f"- {note}"]
    # Explicit evidence limitations
    lims = [
        "第 6 节历史来源背景属于 `archived_only_unatomized` 溯源参考，不替代独立原子化核验。",
        "计划入组（`planned`）严禁等同于实际入组（`enrolled`）或完成随访（`completed`）。",
    ]
    if st.get("study_type") in ("animal_study", "preclinical"):
        lims.append("本研究属临床前/动物模型研究，结果严禁外推至人体临床疗效。")
    if "结果未公布" in str(stat.get("results", "")) or "not_published" in str(stat.get("results", "")):
        lims.append("试验结果尚未完整公布，当前尚不构成疗效或安全性确证依据。")
    if len(case_ids) == 1:
        lims.append("仅含个案报道或单例临床观察，样本量极小，不可外推至一般患者群体。")
    for l in lims:
        lines.append(f"- **证据限制**：{l}")

    lines += [
        "",
        "## 8. 关联主体、病例与原始证据映射",
        "",
        f"- **关联主体（{len(ent_ids)} 个）**：" + (", ".join(f"[`{eid}`](../entities/{eid}.md) ({_study_roles(rel_by_ent.get(eid, {}))})" for eid in ent_ids) or "无"),
        f"- **关联病例（{len(case_ids)} 例）**：" + (", ".join(f"[`{cid}`](../cases/{cid}.md)" for cid in case_ids) or "无"),
        f"- **独立时间线**：[研究时间线](../timelines/studies/{study_id}_timeline.md)（{len(events)} 条事件）",
        "",
        "### 原始证据列表",
        "",
    ]
    for ev_id in sorted(cited_evidences):
        lines.append(f"- {_ev_citation(ev_id, ctx['evidence'])}")
    if not cited_evidences:
        lines.append("- 暂无直接挂载证据。")

    return "\n".join(lines) + "\n", {
        "fact_ids": [f["fact_id"] for f in all_facts],
        "evidence_ids": sorted(cited_evidences),
        "entity_ids": ent_ids,
        "case_ids": case_ids,
        "conflict_ids": [cf["conflict_id"] for cf in conflicts],
    }


def _format_case_followup(fu) -> list:
    if isinstance(fu, dict) and "items" in fu:
        items = fu.get("items") or {}
        if not items:
            return [f"- **随访投影**：暂无已投影随访条目（source: `{fu.get('projection_source', 'authoritative_facts')}`）"]
        out = [f"- **随访投影**（来源：`{fu.get('projection_source', 'authoritative_facts')}` | 含待核验候选：`{fu.get('has_pending_candidates', False)}`）："]
        for fid, item in items.items():
            out.append(
                f"  - `{fid}` (`{item.get('verification_status')}`): `{item.get('predicate')}` = **{item.get('value')}** (生效: `{item.get('effective_at')}`)"
            )
        return out
    return [f"- **随访投影**：`{fu}`"]


def compile_case_wiki(case_id: str, ctx: dict) -> tuple:
    cs = ctx["cases"][case_id]
    ent_ids = ctx["case_to_entities"].get(case_id, [])
    facts = sorted(ctx["facts_by_subject"].get(case_id, []), key=lambda x: x["fact_id"])
    parts = _partition_facts(facts)
    cited_evidences = set(cs.get("evidence_ids", []))
    for f in facts:
        for fe in f.get("fact_evidences", []):
            cited_evidences.add(fe["evidence_id"])

    is_shared = len(ent_ids) > 1
    sid = cs.get("study_id")
    study_link = f"[`{sid}`](../studies/{sid}.md)" if sid in ctx["studies"] else f"`{sid}`"
    lines = [
        f"# 病例知识视图：`{case_id}`",
        "",
        f"- **编译版本**：`K4-V1.1` | **输入 Manifest**：`{ctx['manifest']['manifest_id']}` | **Store 访问模式**：只读投影",
        f"- **公开化名/别名**：{'、'.join(cs.get('aliases') or []) or '无'} | **身份状态**：`{cs.get('identity_status')}`",
        f"- **所属研究**：{study_link}",
        f"- **关联主体**：{', '.join(f'[`{eid}`](../entities/{eid}.md)' for eid in ent_ids) or 'Pending'}"
        + ("（**跨主体共享病例：全库仅保留 1 份主记录，不重复计数**）" if is_shared else ""),
        "",
        "## 1. 基线临床特征",
        "",
        f"- **损伤日期**：`{cs.get('injury_date')}`（精度：`{cs.get('injury_date_precision')}`）",
        f"- **神经平面**：`{cs.get('neurological_level')}` | **AIS 分级**：`{cs.get('ais_grade')}`",
        f"- **干预措施**：{'、'.join(cs.get('interventions') or []) or 'Pending'}",
        f"- **AE/SAE**：`{cs.get('ae_sae')}`",
        *_format_case_followup(cs.get("follow_up")),
        "",
        "## 2. 已核实原子事实与 Pending 隔离",
        "",
    ]
    for ft in parts["verified"]:
        ev_refs = "; ".join(_ev_citation(fe["evidence_id"], ctx["evidence"]) for fe in ft.get("fact_evidences", []))
        lines.append(f"- [`{ft['fact_id']}`] `{ft['verification_status']}` | `{ft['predicate']}` = **{ft['value']}** | 证据：{ev_refs}")
    for ft in parts["pending"]:
        lines.append(f"- [`{ft['fact_id']}`] `Pending` | `{ft['predicate']}` | 候选: {str(ft.get('candidate_value') or ft.get('value'))[:120]}")
    if not facts:
        lines.append("- 暂无挂载至该病例的独立 Fact。")

    lines += ["", "## 3. 原始证据引用", ""]
    for eid in sorted(cited_evidences):
        lines.append(f"- {_ev_citation(eid, ctx['evidence'])}")

    return "\n".join(lines) + "\n", {
        "fact_ids": [f["fact_id"] for f in facts],
        "evidence_ids": sorted(cited_evidences),
        "study_ids": [sid] if sid in ctx["studies"] else [],
        "case_ids": [case_id],
        "entity_ids": ent_ids,
    }
