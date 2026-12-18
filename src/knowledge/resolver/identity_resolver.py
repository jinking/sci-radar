import glob
import os
import yaml

from knowledge.extraction.candidate_extractor import normalize_study_external_ids


def _load_dir(store_dir: str, sub: str) -> list:
    out = []
    d = os.path.join(store_dir, sub)
    if not os.path.isdir(d):
        return out
    for fp in sorted(glob.glob(os.path.join(d, "*.yaml"))):
        with open(fp, "r", encoding="utf-8") as f:
            out.append(yaml.safe_load(f))
    return out


def resolve_identities(base_dir: str, extraction: dict) -> dict:
    """
    K3-03 Identity Resolution & Knowledge Matching.
    Supports exact Entity ID / historical_ids / alias, Study ID / normalized external_ids (NCT/ChiCTR/PMID/PMCID/DOI/EUDRACT/ORPHANET),
    Case ID / subject code, and Fact ID / semantic_key matching.
    Weak matches enter candidate/review queue and are NEVER auto-merged.
    """
    store_dir = os.path.join(base_dir, "store")
    entities = _load_dir(store_dir, "entities")
    studies = _load_dir(store_dir, "studies")
    cases = _load_dir(store_dir, "cases")
    facts = _load_dir(store_dir, "facts")
    evidence = _load_dir(store_dir, "evidence")

    ent_by_id = {e["entity_id"]: e for e in entities}
    ent_by_hist = {}
    ent_by_name = {}
    for e in entities:
        for hid in e.get("historical_ids") or []:
            if hid:
                ent_by_hist[str(hid).strip().upper()] = e["entity_id"]
        for nm in [e.get("canonical_name_zh"), e.get("canonical_name_en")] + list(e.get("aliases") or []):
            if nm:
                ent_by_name.setdefault(nm.strip().lower(), []).append(e["entity_id"])

    study_by_id = {s["study_id"]: s for s in studies}
    study_by_ext = {}
    study_by_scheme_ext = {}
    for s in studies:
        for ext in normalize_study_external_ids(s):
            sch = ext["scheme"]
            val = ext["value"]
            if val and not val.upper().startswith("PENDING"):
                study_by_ext.setdefault(val.upper(), []).append(s["study_id"])
                study_by_scheme_ext.setdefault((sch, val.upper()), []).append(s["study_id"])

    case_by_id = {c["case_id"]: c for c in cases}
    fact_by_id = {f["fact_id"]: f for f in facts}
    fact_by_sem = {f["semantic_key"]: f for f in facts}
    ev_by_raw = {}
    for ev in evidence:
        if ev.get("raw_id"):
            ev_by_raw.setdefault((ev["raw_id"], ev.get("raw_version_id")), ev["evidence_id"])

    cands = extraction["candidates"]
    resolved = {
        "entities": [],
        "studies": [],
        "cases": [],
        "facts": [],
        "weak_matches": [],
        "existing_evidence_by_raw": ev_by_raw,
    }

    # Resolve Entities
    for em in cands.get("entities", []):
        eid = em.get("entity_id")
        if eid and eid in ent_by_id:
            resolved["entities"].append({"input": em, "match_type": "exact_id", "matched_id": eid})
            continue
        if eid and eid.strip().upper() in ent_by_hist:
            resolved["entities"].append({
                "input": em,
                "match_type": "exact_historical_id",
                "matched_id": ent_by_hist[eid.strip().upper()],
            })
            continue
        name = (em.get("name") or em.get("canonical_name_zh") or em.get("canonical_name_en") or "").strip().lower()
        exact_hits = ent_by_name.get(name, []) if name else []
        if len(exact_hits) == 1:
            resolved["entities"].append({"input": em, "match_type": "exact_alias", "matched_id": exact_hits[0]})
        elif len(exact_hits) > 1:
            resolved["weak_matches"].append({
                "kind": "entity_ambiguous_alias",
                "input": em,
                "candidate_ids": exact_hits,
                "reason": "多个主体共享同一别名，禁止自动合并，转入人工复核队列",
            })
        else:
            partial = [
                e["entity_id"] for e in entities
                if name and len(name) >= 2 and (
                    name in (e.get("canonical_name_zh") or "").lower()
                    or name in (e.get("canonical_name_en") or "").lower()
                )
            ]
            if partial:
                resolved["weak_matches"].append({
                    "kind": "entity_weak_match",
                    "input": em,
                    "candidate_ids": partial,
                    "reason": "仅存在部分名称重叠，属于弱匹配，进入候选/人工复核队列",
                })
            else:
                resolved["entities"].append({"input": em, "match_type": "unmatched_candidate", "matched_id": None})

    # Resolve Studies (normalize flat nct_id/pmid/etc. + external_ids)
    for st in cands.get("studies", []):
        st_norm = dict(st)
        st_norm["external_ids"] = normalize_study_external_ids(st_norm)
        sid = st_norm.get("study_id")
        if sid and sid in study_by_id and study_by_id[sid].get("identity_status") != "confirmed":
            resolved["weak_matches"].append({"kind": "study_identity_pending", "input": st_norm,
                "candidate_ids": [sid], "reason": "研究身份未确认，须人工复核"})
            continue
        if sid and sid in study_by_id:
            resolved["studies"].append({"input": st_norm, "match_type": "exact_id", "matched_id": sid})
            continue
        matched_sids = []
        for ext in st_norm["external_ids"]:
            sch = ext["scheme"]
            val_u = ext["value"].upper()
            if val_u.startswith("PENDING"):
                continue
            hits = study_by_scheme_ext.get((sch, val_u), [])
            if not hits:
                hits = study_by_ext.get(val_u, [])
            matched_sids.extend(hits)
        matched_sids = sorted(set(matched_sids))
        if len(matched_sids) == 1 and study_by_id[matched_sids[0]].get("identity_status") != "confirmed":
            resolved["weak_matches"].append({"kind": "study_identity_pending", "input": st_norm,
                "candidate_ids": matched_sids, "reason": "隔离研究禁止自动关联"})
        elif len(matched_sids) == 1:
            resolved["studies"].append({"input": st_norm, "match_type": "exact_external_id", "matched_id": matched_sids[0]})
        elif len(matched_sids) > 1:
            resolved["weak_matches"].append({
                "kind": "study_ambiguous_external_id",
                "input": st_norm,
                "candidate_ids": matched_sids,
                "reason": "外部编号命中多个研究主记录，禁止自动合并",
            })
        else:
            resolved["studies"].append({"input": st_norm, "match_type": "unmatched_candidate", "matched_id": None})

    # Resolve Cases (only by exact case_id or explicit subject_code+study_id; never alias alone)
    for cs in cands.get("cases", []):
        cid = cs.get("case_id")
        if cid and cid in case_by_id:
            resolved["cases"].append({"input": cs, "match_type": "exact_id", "matched_id": cid})
        else:
            aliases = {a.strip().lower() for a in cs.get("aliases", []) if a}
            weak_cids = [
                c["case_id"] for c in cases
                if aliases and any(
                    len(a) >= 2 and (a in ca.strip().lower() or ca.strip().lower() in a)
                    for a in aliases
                    for ca in (c.get("aliases") or [])
                )
            ]
            if weak_cids:
                resolved["weak_matches"].append({
                    "kind": "case_alias_weak_match",
                    "input": cs,
                    "candidate_ids": weak_cids,
                    "reason": "病例仅存在别名重叠，禁止按别名自动合并，转入人工复核",
                })
            else:
                resolved["cases"].append({"input": cs, "match_type": "unmatched_candidate", "matched_id": None})

    # Resolve Facts by target_fact_id or semantic_key
    for ft in cands.get("facts", []):
        tfid = ft.get("target_fact_id")
        sem = ft.get("semantic_key")
        if not sem:
            subj = ft.get("subject_ref")
            if not subj and ft.get("study_external_id"):
                hits = study_by_ext.get(ft["study_external_id"].strip().upper(), [])
                if len(hits) == 1 and study_by_id[hits[0]].get("identity_status") == "confirmed":
                    subj = hits[0]
                    ft["subject_ref"] = subj
            sem = f"{subj or 'UNKNOWN'}|{ft['predicate']}|{ft.get('effective_at', 'NA')}"
            ft["semantic_key"] = sem

        if tfid and tfid in fact_by_id:
            resolved["facts"].append({"input": ft, "match_type": "exact_fact_id", "matched_fact": fact_by_id[tfid]})
        elif sem in fact_by_sem:
            resolved["facts"].append({"input": ft, "match_type": "exact_semantic_key", "matched_fact": fact_by_sem[sem]})
        else:
            resolved["facts"].append({"input": ft, "match_type": "new_semantic_key", "matched_fact": None})

    return resolved
