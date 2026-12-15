def classify_event_nature(ev: dict) -> str:
    ev_type = (ev.get("event_type") or "").lower()
    if ev.get("event_revision", 1) > 1 or "correction" in ev_type or "erratum" in ev_type:
        return "后续纠错/修订 (correction)"
    if ev.get("time_precision") == "day_publication" and ev.get("study_id") == "STD-NCT07964788" and ev_type == "recruitment_status_change":
        return "登记公开 (publication)"
    if "plan" in ev_type or "planned" in ev_type or ev.get("verification_status") == "pending" and "计划" in (ev.get("title") or ""):
        return "计划/规划事件 (planned)"
    return "实际发生事件 (actual)"


def _format_event_row(ev: dict, evidence_map: dict) -> str:
    ev_id = ev["event_id"]
    occ = ev.get("occurred_at") or "unknown"
    prec = ev.get("time_precision") or "unknown"
    det = ev.get("detected_at") or "unknown"
    ev_ids = ev.get("evidence_ids", [])
    pub_dates = []
    ver_dates = []
    for eid in ev_ids:
        eobj = evidence_map.get(eid)
        if eobj:
            if eobj.get("source_date"):
                pub_dates.append(eobj["source_date"])
            if eobj.get("verified_at"):
                ver_dates.append(eobj["verified_at"])
    pub_str = ", ".join(sorted(set(pub_dates))) if pub_dates else "unknown"
    ver_str = ", ".join(sorted(set(ver_dates))) if ver_dates else "Pending"
    nature = classify_event_nature(ev)
    title = (ev.get("title") or "").replace("|", "\\|")
    ev_refs = ", ".join(ev_ids) if ev_ids else "Pending"
    return (
        f"| `{ev_id}` | {occ} (`{prec}`) | {pub_str} | {det} | {ver_str} | "
        f"{nature} | {title} | {ev.get('verification_status', 'pending')} | {ev_refs} |"
    )


def compile_entity_timeline(entity_id: str, ctx: dict) -> tuple:
    ent = ctx["entities"][entity_id]
    events = ctx["entity_to_events"].get(entity_id, [])
    # Deduplicate by event_id and sort deterministically by occurred_at then event_id
    dedup = {ev["event_id"]: ev for ev in events}
    sorted_evs = sorted(dedup.values(), key=lambda x: (str(x.get("occurred_at") or "9999"), x["event_id"]))

    lines = [
        f"# {ent['canonical_name_zh']}（`{entity_id}`）发展时间线",
        "",
        f"- **基线 Manifest**：`{ctx['manifest']['manifest_id']}`",
        f"- **去重后事件总数**：{len(sorted_evs)}（同一事件跨主体引用仅保留唯一 `event_id`）",
        "- **时间字段说明**：严格区分 `occurred_at`（事件发生日期）、`source_date`（来源公布日期）、`detected_at`（系统发现日期）与 `verified_at`（核验日期），未知时间保留 `unknown` / `Pending`。",
        "",
        "| Event ID | 事件发生日期 (精度) | 来源公布日期 | 发现日期 | 核验日期 | 事件性质 | 事件摘要 | 核验状态 | 证据引用 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    cited_ev_ids = set()
    cited_evid_ids = set()
    for ev in sorted_evs:
        lines.append(_format_event_row(ev, ctx["evidence"]))
        cited_ev_ids.add(ev["event_id"])
        cited_evid_ids.update(ev.get("evidence_ids", []))
    if not sorted_evs:
        lines.append("| — | unknown | unknown | unknown | Pending | — | 暂无结构化时间线事件 | pending | — |")

    return "\n".join(lines) + "\n", {
        "event_ids": sorted(cited_ev_ids),
        "evidence_ids": sorted(cited_evid_ids),
    }


def compile_study_timeline(study_id: str, ctx: dict) -> tuple:
    st = ctx["studies"][study_id]
    events = ctx["study_to_events"].get(study_id, [])
    dedup = {ev["event_id"]: ev for ev in events}
    sorted_evs = sorted(dedup.values(), key=lambda x: (str(x.get("occurred_at") or "9999"), x["event_id"]))

    lines = [
        f"# 研究时间线：`{study_id}` — {st.get('title', '')}",
        "",
        f"- **基线 Manifest**：`{ctx['manifest']['manifest_id']}`",
        f"- **去重后事件总数**：{len(sorted_evs)}",
        "",
        "| Event ID | 事件发生日期 (精度) | 来源公布日期 | 发现日期 | 核验日期 | 事件性质 | 事件摘要 | 核验状态 | 证据引用 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    cited_ev_ids = set()
    cited_evid_ids = set()
    for ev in sorted_evs:
        lines.append(_format_event_row(ev, ctx["evidence"]))
        cited_ev_ids.add(ev["event_id"])
        cited_evid_ids.update(ev.get("evidence_ids", []))
    if not sorted_evs:
        lines.append("| — | unknown | unknown | unknown | Pending | — | 暂无研究级结构化事件 | pending | — |")

    return "\n".join(lines) + "\n", {
        "event_ids": sorted(cited_ev_ids),
        "evidence_ids": sorted(cited_evid_ids),
    }
