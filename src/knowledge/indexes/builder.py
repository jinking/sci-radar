from knowledge.compiler.study_policy import partition_studies
import glob
import json
import os
import yaml

SAMPLE_SIZE_PREDICATE_MAP = {
    "planned_enrollment": "planned",
    "enrolled_count": "enrolled",
    "treated_count": "treated",
    "completed_followup_count": "completed",
    "efficacy_analysis_count": "efficacy_analysis",
    "safety_analysis_count": "safety_analysis",
}


def load_yaml_dir(dir_path: str) -> list:
    records = []
    if not os.path.isdir(dir_path):
        return records
    for fp in sorted(glob.glob(os.path.join(dir_path, "*.yaml"))):
        with open(fp, "r", encoding="utf-8") as f:
            records.append(yaml.safe_load(f))
    return records


def write_jsonl(path: str, rows: list):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def _is_publishable_fact(fact: dict) -> bool:
    """Distinguish confirmed/partially_verified facts from Pending candidate facts (G03)."""
    vstat = fact.get("verification_status")
    vstate = fact.get("value_state")
    if vstat == "pending" or vstate in ("Pending", "NR", "NA"):
        return False
    supports = {fe.get("source_support_status") for fe in fact.get("fact_evidences", [])}
    if not (supports & {"直接支持", "部分支持"}):
        return False
    return True


def project_study_sample_size(study: dict, facts_by_id: dict) -> tuple:
    """Deterministically project Study.sample_size (published) and candidate_values from authoritative Facts."""
    projected = {
        "planned": None,
        "enrolled": None,
        "treated": None,
        "completed": None,
        "efficacy_analysis": None,
        "safety_analysis": None,
        "status_note": study["sample_size"]["status_note"],
    }
    states = {k: "not_reported" for k in SAMPLE_SIZE_PREDICATE_MAP.values()}
    fact_refs = {}
    candidates = {}

    for fid in study.get("fact_ids", []):
        ft = facts_by_id.get(fid)
        if not ft:
            continue
        pred = ft.get("predicate")
        if pred in SAMPLE_SIZE_PREDICATE_MAP:
            ss_key = SAMPLE_SIZE_PREDICATE_MAP[pred]
            vstate = ft.get("value_state")
            fact_refs[ss_key] = fid
            states[ss_key] = vstate
            if (ft.get("current_projection") or {}).get("eligible") is False:
                # Explicitly retired values are neither current values nor numeric candidates.
                continue
            if _is_publishable_fact(ft) and vstate == "numeric_or_text":
                projected[ss_key] = ft.get("value")
            else:
                projected[ss_key] = None
                if "candidate_value" in ft and ft["candidate_value"] is not None:
                    candidates[ss_key] = ft["candidate_value"]
                elif ft.get("value") is not None:
                    candidates[ss_key] = ft.get("value")
    return projected, states, fact_refs, candidates


def project_case_clinical_fields(case: dict, facts_by_id: dict) -> tuple:
    """Deterministically project Case.follow_up and Case.ae_sae from authoritative Facts (G01/G03)."""
    follow_up_facts = {}
    ae_sae_val = None
    has_pending = False

    for fid in sorted(case.get("fact_ids", [])):
        ft = facts_by_id.get(fid)
        if not ft:
            continue
        pred = ft.get("predicate", "")
        publishable = _is_publishable_fact(ft)
        val = ft.get("value") if publishable else f"Pending ({ft.get('verification_status')})"
        if not publishable:
            has_pending = True

        if "sae" in pred.lower() or pred.endswith("_ae"):
            ae_sae_val = val
        else:
            entry = {
                "fact_id": fid,
                "predicate": pred,
                "value": val,
                "value_state": ft.get("value_state"),
                "verification_status": ft.get("verification_status"),
                "effective_at": ft.get("effective_at"),
            }
            if not publishable:
                entry["candidate_value"] = ft.get("candidate_value", ft.get("value"))
            follow_up_facts[fid] = entry

    if follow_up_facts:
        follow_up = {
            "projection_source": "authoritative_facts",
            "has_pending_candidates": has_pending,
            "items": follow_up_facts,
        }
    else:
        follow_up = {
            "projection_source": "authoritative_facts",
            "has_pending_candidates": True,
            "items": {},
            "status": "Pending",
        }

    if ae_sae_val is None:
        ae_sae_val = case.get("ae_sae") if case.get("ae_sae") in ("NR", "Pending", "NA") else "Pending"

    return follow_up, ae_sae_val


def build_pilot_indexes(base_dir: str, output_idx_dir: str = None) -> dict:
    store_dir = os.path.join(base_dir, "store")
    idx_dir = output_idx_dir if output_idx_dir is not None else os.path.join(base_dir, "indexes")

    entities = load_yaml_dir(os.path.join(store_dir, "entities"))
    studies = load_yaml_dir(os.path.join(store_dir, "studies"))
    cases = load_yaml_dir(os.path.join(store_dir, "cases"))
    evidences = load_yaml_dir(os.path.join(store_dir, "evidence"))
    facts = load_yaml_dir(os.path.join(store_dir, "facts"))
    relations = load_yaml_dir(os.path.join(store_dir, "relations"))
    events = load_yaml_dir(os.path.join(store_dir, "events"))
    conflicts = load_yaml_dir(os.path.join(store_dir, "conflicts"))

    facts_by_id = {f["fact_id"]: f for f in facts}

    # Map entity -> studies, cases, latest event, pending count
    ent_rows = []
    for ent in sorted(entities, key=lambda x: x["entity_id"]):
        eid = ent["entity_id"]
        rel_studies = sorted({r["to_ref"] for r in relations if r["from_ref"] == eid and r["relation_type"] == "participates_in_study"})
        rel_cases = sorted({c["case_id"] for c in cases if eid in c.get("entity_ids", [])})
        ent_events = [ev for ev in events if ev["primary_entity_id"] == eid or eid in ev.get("related_entity_ids", [])]
        latest_evt = max((ev["occurred_at"] for ev in ent_events), default=ent.get("last_event_at"))
        pending_cnt = sum(
            1 for f in facts
            if f["verification_status"] == "pending" and (f["subject_ref"] in rel_studies or f["subject_ref"] in rel_cases)
        )
        ent_rows.append({
            "entity_id": eid,
            "canonical_name_zh": ent["canonical_name_zh"],
            "canonical_name_en": ent["canonical_name_en"],
            "aliases": ent["aliases"],
            "entity_type": ent["entity_type"],
            "country_region": ent["country_region"],
            "priority": ent["priority"],
            "study_ids": rel_studies,
            "case_ids": rel_cases,
            "latest_event_at": latest_evt,
            "pending_count": pending_cnt,
            "wiki_path": f"wiki/entities/{eid}.md",
        })

    # Studies index (sample_size deterministically projected from authoritative Facts)
    study_rows = []
    for st in sorted(studies, key=lambda x: x["study_id"]):
        sid = st["study_id"]
        participants = [
            {"entity_id": r["from_ref"], "entity_role": r["entity_role"], "attribution_status": r["attribution_status"]}
            for r in relations if r["to_ref"] == sid and r["relation_type"] == "participates_in_study"
        ]
        study_conflicts = [cf["conflict_id"] for cf in conflicts if cf["target_ref"] == sid]
        projected_ss, ss_states, ss_fact_refs, ss_candidates = project_study_sample_size(st, facts_by_id)
        study_rows.append({
            "study_id": sid,
            "study_type": st["study_type"],
            "title": st["title"],
            "external_ids": st["external_ids"],
            "identity_status": st["identity_status"],
            "phase": st["design"]["phase"],
            "sample_size": projected_ss,
            "sample_size_states": ss_states,
            "sample_size_fact_refs": ss_fact_refs,
            "candidate_sample_size": ss_candidates,
            "fact_ids": sorted(st.get("fact_ids", [])),
            "participants": sorted(participants, key=lambda x: x["entity_id"]),
            "conflict_ids": sorted(study_conflicts),
            "status": st["status"],
        })

    # Cases index (1 record per unique case_id, follow_up & ae_sae deterministically projected from Facts)
    case_rows = []
    for cs in sorted(cases, key=lambda x: x["case_id"]):
        proj_fu, proj_ae = project_case_clinical_fields(cs, facts_by_id)
        case_rows.append({
            "case_id": cs["case_id"],
            "aliases": cs["aliases"],
            "study_id": cs["study_id"],
            "entity_ids": sorted(cs["entity_ids"]),
            "unique_case_count": 1,
            "neurological_level": cs["neurological_level"],
            "ais_grade": cs["ais_grade"],
            "identity_status": cs["identity_status"],
            "fact_ids": sorted(cs.get("fact_ids", [])),
            "follow_up": proj_fu,
            "ae_sae": proj_ae,
            "evidence_ids": sorted(cs["evidence_ids"]),
        })

    # Evidence index
    ev_rows = []
    for ev in sorted(evidences, key=lambda x: x["evidence_id"]):
        linked_facts = sorted({f["fact_id"] for f in facts for fe in f.get("fact_evidences", []) if fe["evidence_id"] == ev["evidence_id"]})
        ev_rows.append({
            "evidence_id": ev["evidence_id"],
            "source_type": ev["source_type"],
            "source_authority": ev["source_authority"],
            "source_url": ev["source_url"],
            "source_date": ev["source_date"],
            "raw_availability": ev["raw_availability"],
            "access_status": ev["access_status"],
            "locator": ev["locator"],
            "linked_fact_ids": linked_facts,
        })

    # Pending index
    pending_rows = []
    for f in sorted(facts, key=lambda x: x["fact_id"]):
        if f["verification_status"] in ("pending", "partially_verified"):
            pending_rows.append({
                "item_type": "fact",
                "target_id": f["fact_id"],
                "subject_ref": f["subject_ref"],
                "verification_status": f["verification_status"],
                "predicate": f["predicate"],
                "value": f["value"],
            })
    for cf in sorted(conflicts, key=lambda x: x["conflict_id"]):
        if cf["status"] == "open":
            pending_rows.append({
                "item_type": "conflict",
                "target_id": cf["conflict_id"],
                "subject_ref": cf["target_ref"],
                "verification_status": "conflict_open",
                "predicate": cf["conflict_field"],
                "value": [c["claim_value"] for c in cf["claims"]],
            })

    write_jsonl(os.path.join(idx_dir, "entities.jsonl"), ent_rows)
    write_jsonl(os.path.join(idx_dir, "studies.jsonl"), study_rows)
    write_jsonl(os.path.join(idx_dir, "cases.jsonl"), case_rows)
    write_jsonl(os.path.join(idx_dir, "evidence.jsonl"), ev_rows)
    write_jsonl(os.path.join(idx_dir, "pending.jsonl"), pending_rows)

    return {
        "entities": len(ent_rows),
        "studies": len(study_rows),
        "cases": len(case_rows),
        "evidence": len(ev_rows),
        "pending": len(pending_rows),
    }


def partition_study_index_rows(rows, studies):
    """Classify search results using authoritative Store records, without changing index format."""
    eligible, pending, excluded = partition_studies([row["study_id"] for row in rows], studies)
    return {"eligible": eligible, "pending": pending, "excluded": excluded}
