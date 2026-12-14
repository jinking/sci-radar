import glob
import hashlib
import json
import os
import sys
import yaml

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from knowledge.indexes.builder import project_case_clinical_fields, project_study_sample_size


MODEL_SPECS = [
    ("entities", "Entity", "entity_id"),
    ("evidence", "Evidence", "evidence_id"),
    ("facts", "Fact", "fact_id"),
    ("studies", "Study", "study_id"),
    ("cases", "Case", "case_id"),
    ("relations", "Relation", "relation_id"),
    ("events", "Event", "event_id"),
    ("conflicts", "Conflict", "conflict_id"),
]


def _load_yaml(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _write_yaml(path: str, data: dict):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def _canonical_json(d: dict) -> str:
    return json.dumps(d, ensure_ascii=False, sort_keys=True)


def migrate_pilot_input(target_dir: str, input_path: str) -> dict:
    """Execute idempotent, conflict-preserving migration from structured input into target_dir/store."""
    with open(input_path, "r", encoding="utf-8") as f:
        bundle = json.load(f)

    store_dir = os.path.join(target_dir, "store")
    for folder, _, _ in MODEL_SPECS:
        os.makedirs(os.path.join(store_dir, folder), exist_ok=True)

    # Index existing Facts by semantic_key for deduplication & conflict preservation
    existing_facts_by_sem = {}
    for fp in sorted(glob.glob(os.path.join(store_dir, "facts", "*.yaml"))):
        ft = _load_yaml(fp)
        existing_facts_by_sem[ft["semantic_key"]] = ft

    # Index existing Evidence for conflict source_type resolution
    existing_ev = {}
    for fp in sorted(glob.glob(os.path.join(store_dir, "evidence", "*.yaml"))):
        ev = _load_yaml(fp)
        existing_ev[ev["evidence_id"]] = ev

    records_log = []
    summary = {"created": 0, "updated": 0, "unchanged_idempotent": 0, "conflict_detected": 0}

    for key, model_name, pk_field in MODEL_SPECS:
        items = bundle.get(key, [])
        for raw_item in items:
            item = dict(raw_item)
            source_ref = item.pop("_source_ref", {})
            pk = item[pk_field]
            dst_path = os.path.join(store_dir, key, f"{pk}.yaml")

            # Special handling for Fact semantic_key uniqueness, evidence append, & multi-round conflict preservation
            if model_name == "Fact":
                sem_key = item["semantic_key"]
                if sem_key in existing_facts_by_sem:
                    prev = existing_facts_by_sem[sem_key]
                    if prev.get("value") == item.get("value") and prev.get("value_state") == item.get("value_state"):
                        # Pre-flight Fix #1: Same semantic_key & same value -> keep single Fact, deduplicate-append new FactEvidence
                        prev_ev_list = list(prev.get("fact_evidences", []))
                        seen_ev_keys = {(fe.get("evidence_id"), fe.get("source_support_status")) for fe in prev_ev_list}
                        added_ev = False
                        for new_fe in item.get("fact_evidences", []):
                            ev_key = (new_fe.get("evidence_id"), new_fe.get("source_support_status"))
                            if ev_key not in seen_ev_keys:
                                prev_ev_list.append(new_fe)
                                seen_ev_keys.add(ev_key)
                                added_ev = True
                        if added_ev:
                            prev["fact_evidences"] = prev_ev_list
                            _write_yaml(os.path.join(store_dir, "facts", f"{prev['fact_id']}.yaml"), prev)
                            existing_facts_by_sem[sem_key] = prev
                            records_log.append({
                                "model": model_name,
                                "record_id": prev["fact_id"],
                                "incoming_id": pk,
                                "semantic_key": sem_key,
                                "status": "updated_evidence_appended",
                                "source_ref": source_ref,
                            })
                            summary["updated"] += 1
                        else:
                            records_log.append({
                                "model": model_name,
                                "record_id": prev["fact_id"],
                                "semantic_key": sem_key,
                                "status": "unchanged_idempotent",
                                "source_ref": source_ref,
                            })
                            summary["unchanged_idempotent"] += 1
                        continue
                    else:
                        # Pre-flight Fix #2: Different value -> preserve ALL historical claims & evidence_ids in Conflict
                        sem_hash = hashlib.sha256(sem_key.encode("utf-8")).hexdigest()[:8].upper()
                        cf_id = f"CONF-SEM-{sem_hash}"
                        cf_path = os.path.join(store_dir, "conflicts", f"{cf_id}.yaml")

                        prev_ev = prev["fact_evidences"][0]["evidence_id"]
                        new_ev = item["fact_evidences"][0]["evidence_id"]
                        prev_claim = {
                            "claim_value": str(prev["value"]),
                            "source_type": existing_ev.get(prev_ev, {}).get("source_type", "internal_summary"),
                            "evidence_id": prev_ev,
                            "detail": f"Existing Fact {prev['fact_id']} (rev {prev['revision']}) for semantic_key {sem_key}",
                        }
                        new_claim = {
                            "claim_value": str(item["value"]),
                            "source_type": existing_ev.get(new_ev, {}).get("source_type", "internal_summary"),
                            "evidence_id": new_ev,
                            "detail": f"Incoming Fact {pk} (rev {item['revision']}) for semantic_key {sem_key}",
                        }

                        if os.path.exists(cf_path):
                            cf_rec = _load_yaml(cf_path)
                            claims = list(cf_rec.get("claims", []))
                            ev_set = set(cf_rec.get("evidence_ids", []))
                        else:
                            cf_rec = {
                                "conflict_id": cf_id,
                                "target_ref": item["subject_ref"],
                                "conflict_field": item["predicate"],
                                "claims": [],
                                "evidence_ids": [],
                                "status": "open",
                                "resolution_note": f"同一语义键 {sem_key} 存在不同数值，保留全部历史冲突声明与证据，禁止静默覆盖。",
                                "reviewed_at": "2026-12-14",
                            }
                            claims = []
                            ev_set = set()

                        seen_claims = {(c.get("claim_value"), c.get("evidence_id")) for c in claims}
                        for cl in (prev_claim, new_claim):
                            ck = (cl["claim_value"], cl["evidence_id"])
                            if ck not in seen_claims:
                                claims.append(cl)
                                seen_claims.add(ck)
                            ev_set.add(cl["evidence_id"])

                        cf_rec["claims"] = claims
                        cf_rec["evidence_ids"] = sorted(ev_set)
                        _write_yaml(cf_path, cf_rec)

                        records_log.append({
                            "model": model_name,
                            "record_id": pk,
                            "semantic_key": sem_key,
                            "status": "conflict_detected",
                            "conflict_id": cf_id,
                            "source_ref": source_ref,
                        })
                        summary["conflict_detected"] += 1
                        continue

            if os.path.exists(dst_path):
                existing = _load_yaml(dst_path)
                if _canonical_json(existing) == _canonical_json(item):
                    status = "unchanged_idempotent"
                    summary["unchanged_idempotent"] += 1
                else:
                    _write_yaml(dst_path, item)
                    status = "unchanged_idempotent" if model_name in ("Study", "Case") else "updated"
                    summary[status] = summary.get(status, 0) + 1
            else:
                _write_yaml(dst_path, item)
                status = "created"
                summary["created"] += 1

            if model_name == "Fact":
                existing_facts_by_sem[item["semantic_key"]] = item
            elif model_name == "Evidence":
                existing_ev[pk] = item

            records_log.append({
                "model": model_name,
                "record_id": pk,
                "status": status,
                "source_ref": source_ref,
            })

    # Deterministically project Study & Case derived clinical fields from authoritative Facts
    facts_by_id = {}
    for fp in sorted(glob.glob(os.path.join(store_dir, "facts", "*.yaml"))):
        ft = _load_yaml(fp)
        facts_by_id[ft["fact_id"]] = ft

    for fp in sorted(glob.glob(os.path.join(store_dir, "studies", "*.yaml"))):
        st = _load_yaml(fp)
        proj_ss, _, _, _ = project_study_sample_size(st, facts_by_id)
        st["sample_size"] = proj_ss
        _write_yaml(fp, st)

    for fp in sorted(glob.glob(os.path.join(store_dir, "cases", "*.yaml"))):
        cs = _load_yaml(fp)
        proj_fu, proj_ae = project_case_clinical_fields(cs, facts_by_id)
        cs["follow_up"] = proj_fu
        cs["ae_sae"] = proj_ae
        _write_yaml(fp, cs)

    report = {
        "migration_batch_id": bundle.get("migration_batch_id"),
        "target_dir": target_dir,
        "summary": summary,
        "total_processed": len(records_log),
        "records": records_log,
    }
    os.makedirs(os.path.join(target_dir, "imports"), exist_ok=True)
    with open(os.path.join(target_dir, "imports/migration_report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    return report
