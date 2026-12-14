import glob
import os
import re
import yaml

from knowledge.store.manifest_manager import load_manifest

_VERIFICATION_TABLE_PREFIXES = (
    "AIS", "NLI", "UEMS", "LEMS", "SCIM", "基线残余", "伤后时间",
    "实际样本量", "实际完成", "对照条件", "辅助设备", "人员辅助",
    "刺激", "停止干预", "不良事件", "随访时间", "临床实际意义",
)

_SEMANTIC_RULES = [
    ("basic_info", ("主体基本", "机构基本", "实体概况", "基本信息")),
    ("positioning", ("研究定位", "核心定位", "核心修复定位", "技术定位")),
    ("tech_principle", ("技术原理", "作用机制", "技术路线", "架构")),
    ("pipeline", ("产品与研发管线", "产品管线", "院内临床项目", "合作管线", "研发管线")),
    ("clinical_trials", ("临床试验", "试验与监管")),
    ("human_results", ("人体研究成果",)),
    ("papers", ("关键论文", "原始证据", "官方文件")),
    ("timeline", ("时间线", "重大里程碑")),
    ("risks", ("失败", "风险", "局限", "开放冲突", "争议")),
    ("patient_value", ("患者价值",)),
    ("watchlist", ("后续跟踪", "观察指标")),
    ("attribution", ("归属与证据映射", "成果归属")),
]


def _classify_semantic_key(title: str) -> str:
    for sem_key, keywords in _SEMANTIC_RULES:
        if any(kw in title for kw in keywords):
            return sem_key
    return ""


def _load_yaml_dir(dir_path: str, pk: str) -> dict:
    out = {}
    if not os.path.exists(dir_path):
        return out
    for fn in sorted(os.listdir(dir_path)):
        if fn.endswith(".yaml") or fn.endswith(".yml"):
            with open(os.path.join(dir_path, fn), "r", encoding="utf-8") as f:
                obj = yaml.safe_load(f)
            if obj and pk in obj:
                out[obj[pk]] = obj
    return out


def _extract_v21_frozen_sections(base_dir: str, entity_id: str, entity_obj: dict = None) -> dict:
    """
    C01: Context-aware parser for frozen V2.1 entity documents.
    Supports '02. ...', '## 02 ...', '02 ...', '第02章 ...'.
    Prevents 17-item verification table rows (01..17 inside Ch.06) or numbered
    list items from overwriting formal chapters.
    Distinguishes: 'source_missing', 'parse_failed', 'parsed_ok'.
    """
    matches = []
    if entity_obj:
        bref = entity_obj.get("baseline_ref") or {}
        snap_rel = bref.get("snapshot_path")
        if snap_rel:
            cand_path = snap_rel if os.path.isabs(snap_rel) else os.path.join(base_dir, snap_rel)
            if os.path.isfile(cand_path):
                matches = [cand_path]
    if not matches:
        pattern = os.path.join(base_dir, "snapshots", "full_docs", f"{entity_id}_*.txt")
        matches = sorted(glob.glob(pattern))
    if not matches:
        return {
            "source_file": None,
            "parse_status": "source_missing",
            "sections": {},
            "semantic_sections": {},
            "section_titles": {},
        }

    path = matches[0]
    with open(path, "r", encoding="utf-8-sig") as f:
        lines = f.read().splitlines()

    sections = {}
    section_titles = {}
    semantic_sections = {}
    current_key = None
    current_sem = None
    max_chap_seen = 0
    buf = []

    re_zh_chap = re.compile(r"^第\s*0?(\d{1,2})\s*章[\s:：\.、]*(.+)$")
    re_md_chap = re.compile(r"^#{1,2}\s+0?(\d{1,2})(?:[\.、\s]+)(.+)$")
    re_num_chap = re.compile(r"^(0\d|1[0-2])(?:[\.、]\s*|\s+)([^\d\s].+)$")

    def _flush():
        nonlocal buf
        if current_key:
            text = "\n".join(buf).strip()
            sections[current_key] = text
            if current_sem and current_sem not in semantic_sections:
                semantic_sections[current_sem] = text
        buf = []

    for line in lines:
        s = line.strip()
        chap_num = None
        chap_title = None
        is_explicit_formal = False

        m_zh = re_zh_chap.match(s)
        m_md = re_md_chap.match(s) if not m_zh else None
        m_num = re_num_chap.match(s) if (not m_zh and not m_md) else None

        if m_zh:
            chap_num = int(m_zh.group(1))
            chap_title = m_zh.group(2).strip()
            is_explicit_formal = True
        elif m_md:
            chap_num = int(m_md.group(1))
            chap_title = m_md.group(2).strip()
            is_explicit_formal = True
        elif m_num and len(s) <= 80:
            cand_num = int(m_num.group(1))
            cand_title = m_num.group(2).strip()
            # Filter out 17-item verification table rows & prose sentences
            if not any(cand_title.startswith(pfx) for pfx in _VERIFICATION_TABLE_PREFIXES):
                if not cand_title.endswith(("。", "；", ";")):
                    chap_num = cand_num
                    chap_title = cand_title

        if chap_num is not None and 1 <= chap_num <= 12:
            key = f"{chap_num:02d}"
            # Monotonicity + no-overwrite guard: never let inner sub-items overwrite formal chapters
            sem_guess = _classify_semantic_key(chap_title)
            accept = False
            if key not in sections:
                if is_explicit_formal:
                    accept = True
                elif chap_num >= max_chap_seen and (sem_guess or chap_num <= 12):
                    accept = True
            if accept:
                _flush()
                current_key = key
                current_sem = sem_guess
                section_titles[key] = chap_title
                max_chap_seen = max(max_chap_seen, chap_num)
                continue

        if current_key:
            buf.append(line)

    _flush()

    parse_status = "parsed_ok" if len(sections) > 0 else "parse_failed"
    return {
        "source_file": os.path.basename(path),
        "parse_status": parse_status,
        "sections": sections,
        "semantic_sections": semantic_sections,
        "section_titles": section_titles,
    }


def load_compiled_knowledge_context(base_dir: str) -> dict:
    """
    Strictly read-only loader for authoritative Store + reverse relation indexes.
    """
    store_dir = os.path.join(base_dir, "store")
    manifest = load_manifest(base_dir)

    entities = _load_yaml_dir(os.path.join(store_dir, "entities"), "entity_id")
    studies = _load_yaml_dir(os.path.join(store_dir, "studies"), "study_id")
    cases = _load_yaml_dir(os.path.join(store_dir, "cases"), "case_id")
    evidence = _load_yaml_dir(os.path.join(store_dir, "evidence"), "evidence_id")
    facts = _load_yaml_dir(os.path.join(store_dir, "facts"), "fact_id")
    relations = _load_yaml_dir(os.path.join(store_dir, "relations"), "relation_id")
    events = _load_yaml_dir(os.path.join(store_dir, "events"), "event_id")
    conflicts = _load_yaml_dir(os.path.join(store_dir, "conflicts"), "conflict_id")

    entity_to_studies = {eid: set() for eid in entities}
    study_to_entities = {sid: set() for sid in studies}
    entity_to_cases = {eid: set() for eid in entities}
    case_to_entities = {cid: set() for cid in cases}
    study_to_cases = {sid: set() for sid in studies}
    entity_to_relations = {eid: [] for eid in entities}
    study_to_relations = {sid: [] for sid in studies}
    case_to_relations = {cid: [] for cid in cases}

    for rel in relations.values():
        f_ref = rel.get("from_ref", "")
        t_ref = rel.get("to_ref", "")
        if f_ref in entities:
            entity_to_relations[f_ref].append(rel)
            if t_ref in studies:
                entity_to_studies[f_ref].add(t_ref)
                study_to_entities[t_ref].add(f_ref)
            if t_ref in cases:
                entity_to_cases[f_ref].add(t_ref)
                case_to_entities[t_ref].add(f_ref)
        if t_ref in studies:
            study_to_relations[t_ref].append(rel)
        if t_ref in cases:
            case_to_relations[t_ref].append(rel)

    for cid, cs in cases.items():
        for eid in cs.get("entity_ids", []):
            if eid in entities:
                entity_to_cases[eid].add(cid)
                case_to_entities[cid].add(eid)
        sid = cs.get("study_id")
        if sid in studies:
            study_to_cases[sid].add(cid)

    facts_by_subject = {}
    for fid, ft in facts.items():
        facts_by_subject.setdefault(ft.get("subject_ref", ""), []).append(ft)

    conflicts_by_target = {}
    for cf_id, cf in conflicts.items():
        conflicts_by_target.setdefault(cf.get("target_ref", ""), []).append(cf)

    entity_to_events = {eid: {} for eid in entities}
    study_to_events = {sid: {} for sid in studies}
    case_to_events = {cid: {} for cid in cases}
    for ev_id, ev in events.items():
        eids = set()
        if ev.get("primary_entity_id") in entities:
            eids.add(ev["primary_entity_id"])
        for reid in ev.get("related_entity_ids", []):
            if reid in entities:
                eids.add(reid)
        if ev.get("study_id") in study_to_entities:
            eids.update(study_to_entities[ev["study_id"]])
        for eid in eids:
            entity_to_events[eid][ev_id] = ev
        if ev.get("study_id") in study_to_events:
            study_to_events[ev["study_id"]][ev_id] = ev
        if ev.get("case_id") in case_to_events:
            case_to_events[ev["case_id"]][ev_id] = ev

    frozen_v21 = {eid: _extract_v21_frozen_sections(base_dir, eid, ent) for eid, ent in entities.items()}

    return {
        "manifest": manifest,
        "entities": entities,
        "studies": studies,
        "cases": cases,
        "evidence": evidence,
        "facts": facts,
        "relations": relations,
        "events": events,
        "conflicts": conflicts,
        "entity_to_studies": {k: sorted(v) for k, v in entity_to_studies.items()},
        "study_to_entities": {k: sorted(v) for k, v in study_to_entities.items()},
        "entity_to_cases": {k: sorted(v) for k, v in entity_to_cases.items()},
        "case_to_entities": {k: sorted(v) for k, v in case_to_entities.items()},
        "study_to_cases": {k: sorted(v) for k, v in study_to_cases.items()},
        "entity_to_relations": entity_to_relations,
        "study_to_relations": study_to_relations,
        "case_to_relations": case_to_relations,
        "facts_by_subject": facts_by_subject,
        "conflicts_by_target": conflicts_by_target,
        "entity_to_events": {k: list(v.values()) for k, v in entity_to_events.items()},
        "study_to_events": {k: list(v.values()) for k, v in study_to_events.items()},
        "case_to_events": {k: list(v.values()) for k, v in case_to_events.items()},
        "frozen_v21": frozen_v21,
    }
