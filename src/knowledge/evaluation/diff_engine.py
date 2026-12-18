import glob
import hashlib
import os
import yaml


HIGH_RISK_PREDICATES = {
    "efficacy_outcome",
    "safety_ae_sae",
    "clinical_followup_result",
    "regulatory_approval",
    "ae_sae",
    "clinical_stage",
    "clinical_trial_sponsor",
}

HIGH_RISK_KEYWORDS = (
    "efficacy",
    "safety",
    "ae_sae",
    "followup",
    "approval",
    "regulatory",
    "sponsor",
    "疗效",
    "安全",
    "不良事件",
    "随访",
    "批准",
    "注册证",
    "申办",
)


def _short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8].upper()


def _load_dir_map(store_dir: str, sub: str, pk: str) -> dict:
    out = {}
    d = os.path.join(store_dir, sub)
    if not os.path.isdir(d):
        return out
    for fp in sorted(glob.glob(os.path.join(d, "*.yaml"))):
        with open(fp, "r", encoding="utf-8") as f:
            obj = yaml.safe_load(f)
            out[obj[pk]] = obj
    return out


def _is_high_risk_fact(predicate: str, support_note: str = "", value=None) -> str:
    pred_l = (predicate or "").lower()
    note_l = (support_note or "").lower()
    if pred_l in HIGH_RISK_PREDICATES:
        return "clinical_efficacy_or_safety"
    if any(kw in pred_l or kw in note_l for kw in HIGH_RISK_KEYWORDS):
        return "clinical_efficacy_or_safety"
    return ""



def evaluate_operations_risk(operations: list) -> list:
    """S01: Deterministic, operation-level high-risk evaluation. Never trusts ChangeSet.review_required or status."""
    reasons = []
    for op in operations:
        kind = op.get("operation")
        model = op.get("model")
        tid = op.get("target_id", "")
        if kind == "no_op":
            continue
        if model == "Fact":
            pl = op.get("payload") or {}
            if kind in ("revise", "promote_candidate"):
                reasons.append(f"fact_{kind}:{tid}")
            elif kind == "insert":
                hr = _is_high_risk_fact(pl.get("predicate"), pl.get("support_note", ""), pl.get("value"))
                if hr:
                    reasons.append(f"{hr}:{tid}")
                if pl.get("declared_verification_status") == "verified":
                    reasons.append(f"candidate_verification_promotion:{tid}")
        elif model == "Candidate":
            reasons.append(f"candidate_{kind}:{tid}")
        elif model == "Entity" and kind in ("insert", "promote"):
            reasons.append(f"entity_{kind}:{tid}")
        elif model == "Study" and kind == "link_m003_stimo_lineage":
            reasons.append(f"study_lineage_link:{tid}")
        elif model == "Study" and kind == "correct_parkinson_condition":
            reasons.append(f"study_indication_correction:{tid}")
        elif model == "Study" and kind == "quarantine_identity":
            reasons.append(f"study_identity_quarantine:{tid}")
        elif model == "Study" and kind == "correct_mouse_42740831":
            reasons.append(f"study_species_and_type_correction:{tid}")
        elif model == "Study" and kind == "correct_sprout2_phase":
            reasons.append(f"clinical_stage_correction:{tid}")
        elif model == "Study" and kind in ("insert", "promote"):
            reasons.append(f"study_{kind}:{tid}")
        elif model == "Relation" and kind == "link":
            reasons.append(f"identity_merge:{tid}")
        elif model == "Relation" and kind == "insert":
            reasons.append(f"relation_insert:{tid}")
        elif model == "Study" and kind == "update_status":
            field = op.get("field")
            new_val = op.get("new_value")
            if field in ("results", "registered") or new_val in ("Completed", "Completed_SIMULATED", "Terminated", "Suspended"):
                reasons.append(f"recruitment_or_stage_status_change:{tid}")
        elif model == "Event" and kind == "insert":
            pl = op.get("payload") or {}
            if pl.get("event_type") in ("clinical_followup", "regulatory_approval", "regulatory_event", "safety_signal", "recruitment_status_change"):
                reasons.append(f"high_risk_event:{tid}")
    return sorted(set(reasons))


def compute_knowledge_diff(base_dir: str, raw_pkg: dict, extraction: dict, resolved: dict) -> dict:
    """
    K3-04 / K3-F01 / K3-F03 Knowledge Diff Identification.
    - Programmatically determines high-risk triggers (never trusts candidate-declared risk_category).
    - Registers unmatched Entity, Study, Case into Candidate queue (never returns NO_CHANGE).
    - Flags unsupported operations explicitly instead of silent skip.
    """
    store_dir = os.path.join(base_dir, "store")
    studies = _load_dir_map(store_dir, "studies", "study_id")
    evidence_map = _load_dir_map(store_dir, "evidence", "evidence_id")

    operations = []
    diff_summary = {
        "duplicate": 0,
        "evidence_added": 0,
        "new_fact": 0,
        "correction": 0,
        "conflict": 0,
        "status_changed": 0,
        "new_candidate_object": 0,
        "no_change": 0,
    }
    high_risk_reasons = []
    unsupported_errors = []
    affected_entities = set()
    affected_studies = set()
    affected_cases = set()

    cand_ev = extraction["candidates"]["evidence"][0]
    ev_id = cand_ev["evidence_id"]
    incoming_raw_id = raw_pkg.get("raw_id")
    existing_raw_match = any(
        (ev.get("raw_id") == incoming_raw_id and ev.get("raw_version_id") == raw_pkg.get("raw_version_id"))
        for ev in evidence_map.values()
    )

    # 1. Process Entities (matched -> track; unmatched -> register_candidate!)
    for em in resolved.get("entities", []):
        if em.get("matched_id"):
            affected_entities.add(em["matched_id"])
        elif em.get("match_type") == "unmatched_candidate":
            inp = em["input"]
            cid = f"CAND-ENT-{_short_hash(str(inp.get('name')) + ':' + incoming_raw_id)}"
            diff_summary["new_candidate_object"] += 1
            high_risk_reasons.append(f"new_entity_candidate:{cid}")
            operations.append({
                "diff_type": "new_fact",
                "operation": "register_candidate",
                "model": "Candidate",
                "target_id": cid,
                "candidate_type": "Entity",
                "payload": {
                    "candidate_id": cid,
                    "candidate_type": "Entity",
                    "source_raw_id": incoming_raw_id,
                    "evidence_id": ev_id,
                    "identity_clues": inp,
                    "related_refs": [],
                    "verification_status": "pending",
                    "review_status": "pending_id_allocation",
                },
                "evidence": cand_ev,
            })

    # Load existing Study candidates to aggregate cross-package mentions of the same Study (e.g., STIMO / NISCI)
    existing_study_cands = _load_dir_map(store_dir, "candidates", "candidate_id")

    def _canonical_study_key(st_inp: dict) -> str:
        exts = [
            (str(e.get("scheme", "")).upper(), str(e.get("value", "")).strip().upper())
            for e in (st_inp.get("external_ids") or [])
            if e.get("value") and not str(e.get("value", "")).strip().upper().startswith("PENDING")
        ]
        for pref in ("NCT", "CHICTR", "EUDRACT", "ORPHANET", "PMID", "PMCID", "DOI"):
            hits = sorted(f"{s}:{v}" for s, v in exts if s == pref)
            if hits:
                return hits[0]
        return f"TITLE:{(st_inp.get('title') or '').strip().lower()}"

    # 2. Process unmatched Studies -> register_candidate (aggregated across sources)!
    for st in resolved.get("studies", []):
        if st.get("matched_id"):
            affected_studies.add(st["matched_id"])
        elif st.get("match_type") == "unmatched_candidate":
            inp = st["input"]
            inp_keys = {
                (str(e.get("scheme", "")).upper(), str(e.get("value", "")).strip().upper())
                for e in (inp.get("external_ids") or [])
                if e.get("value") and not str(e.get("value", "")).strip().upper().startswith("PENDING")
            }
            matched_cand = None
            for ec_id, ec_obj in existing_study_cands.items():
                ec_pl = ec_obj.get("payload") or {}
                if ec_pl.get("candidate_type") != "Study":
                    continue
                ec_clues = ec_pl.get("identity_clues") or {}
                ec_keys = {
                    (str(e.get("scheme", "")).upper(), str(e.get("value", "")).strip().upper())
                    for e in (ec_clues.get("external_ids") or [])
                    if e.get("value") and not str(e.get("value", "")).strip().upper().startswith("PENDING")
                }
                if inp_keys and (inp_keys & ec_keys):
                    matched_cand = ec_obj
                    break
            cid = matched_cand["candidate_id"] if matched_cand else f"CAND-STD-{_short_hash(_canonical_study_key(inp))}"
            prev_pl = (matched_cand.get("payload") or {}) if matched_cand else {}
            prev_raws = list(prev_pl.get("source_raw_ids") or ([prev_pl["source_raw_id"]] if prev_pl.get("source_raw_id") else []))
            if incoming_raw_id not in prev_raws:
                prev_raws.append(incoming_raw_id)
            prev_evs = list(prev_pl.get("evidence_ids") or ([prev_pl["evidence_id"]] if prev_pl.get("evidence_id") else []))
            if ev_id not in prev_evs:
                prev_evs.append(ev_id)
            merged_refs = sorted(set(prev_pl.get("related_refs") or []) | affected_entities)
            merged_clues = dict(inp)
            if matched_cand:
                prev_exts = (prev_pl.get("identity_clues") or {}).get("external_ids") or []
                seen_ex = {(e.get("scheme"), e.get("value")) for e in prev_exts}
                comb_exts = list(prev_exts)
                for e in inp.get("external_ids") or []:
                    if (e.get("scheme"), e.get("value")) not in seen_ex:
                        comb_exts.append(e)
                        seen_ex.add((e.get("scheme"), e.get("value")))
                merged_clues["external_ids"] = comb_exts

            diff_summary["new_candidate_object"] += 1
            high_risk_reasons.append(f"new_study_candidate:{cid}")
            operations.append({
                "diff_type": "new_fact",
                "operation": "register_candidate",
                "model": "Candidate",
                "target_id": cid,
                "candidate_type": "Study",
                "payload": {
                    "candidate_id": cid,
                    "candidate_type": "Study",
                    "source_raw_id": incoming_raw_id,
                    "source_raw_ids": prev_raws,
                    "evidence_id": ev_id,
                    "evidence_ids": prev_evs,
                    "identity_clues": merged_clues,
                    "related_refs": merged_refs,
                    "verification_status": "pending",
                    "review_status": prev_pl.get("review_status", "pending_id_allocation"),
                },
                "evidence": cand_ev,
            })

    # 3. Process unmatched Cases -> register_candidate!
    for cs in resolved.get("cases", []):
        if cs.get("matched_id"):
            affected_cases.add(cs["matched_id"])
        elif cs.get("match_type") == "unmatched_candidate":
            inp = cs["input"]
            cid = f"CAND-CASE-{_short_hash(str(inp) + ':' + incoming_raw_id)}"
            diff_summary["new_candidate_object"] += 1
            high_risk_reasons.append(f"new_case_candidate:{cid}")
            operations.append({
                "diff_type": "new_fact",
                "operation": "register_candidate",
                "model": "Candidate",
                "target_id": cid,
                "candidate_type": "Case",
                "payload": {
                    "candidate_id": cid,
                    "candidate_type": "Case",
                    "source_raw_id": incoming_raw_id,
                    "evidence_id": ev_id,
                    "identity_clues": inp,
                    "related_refs": sorted(affected_entities | affected_studies),
                    "verification_status": "pending",
                    "review_status": "pending_id_allocation",
                },
                "evidence": cand_ev,
            })

    # 4. Process Fact candidates
    for rf in resolved.get("facts", []):
        ft = rf["input"]
        prev = rf["matched_fact"]
        subj = ft.get("subject_ref") or (prev.get("subject_ref") if prev else None)
        if subj and subj.startswith("STD-"):
            affected_studies.add(subj)
        elif subj and subj.startswith("CASE-"):
            affected_cases.add(subj)
        elif subj and subj.startswith("SCI-"):
            affected_entities.add(subj)

        op_hint = ft.get("operation_hint")
        if op_hint not in (None, "correction", "promote_candidate"):
            unsupported_errors.append(f"[UNSUPPORTED_OPERATION] Unsupported Fact operation_hint: {op_hint}")
            continue

        # Programmatic high-risk classification (ignore candidate-declared risk_category)
        hr_reason = _is_high_risk_fact(ft.get("predicate"), ft.get("support_note", ""), ft.get("value"))

        if prev is None:
            new_fid = ft.get("target_fact_id") or f"FACT-K3-{_short_hash(ft['semantic_key'])}"
            diff_summary["new_fact"] += 1
            if hr_reason:
                high_risk_reasons.append(f"{hr_reason}:{new_fid}")
            # Also if candidate claimed 'verified', require review before promoting to verified
            if ft.get("declared_verification_status") == "verified":
                high_risk_reasons.append(f"candidate_verification_promotion:{new_fid}")
            operations.append({
                "diff_type": "new_fact",
                "operation": "insert",
                "model": "Fact",
                "target_id": new_fid,
                "semantic_key": ft["semantic_key"],
                "subject_ref": subj,
                "payload": ft,
                "evidence": cand_ev,
            })
        elif op_hint == "correction":
            diff_summary["correction"] += 1
            high_risk_reasons.append(f"fact_correction:{prev['fact_id']}")
            operations.append({
                "diff_type": "correction",
                "operation": "revise",
                "model": "Fact",
                "target_id": prev["fact_id"],
                "semantic_key": prev["semantic_key"],
                "subject_ref": prev["subject_ref"],
                "previous_revision": prev.get("revision", 1),
                "previous_value": prev.get("value"),
                "new_value": ft["value"],
                "payload": ft,
                "evidence": cand_ev,
            })
        elif prev.get("value") == ft.get("value") and prev.get("value_state") == ft.get("value_state") and prev.get("predicate") != "unsplit_candidate_metric":
            existing_ev_ids = {fe.get("evidence_id") for fe in prev.get("fact_evidences", [])}
            existing_urls = {
                evidence_map[eid].get("source_url")
                for eid in existing_ev_ids
                if eid in evidence_map and evidence_map[eid].get("source_url")
            }
            is_dup_ev = (ev_id in existing_ev_ids) or existing_raw_match or (
                cand_ev.get("source_url") and cand_ev["source_url"] in existing_urls and cand_ev.get("raw_id") == incoming_raw_id
            )
            if is_dup_ev:
                diff_summary["duplicate"] += 1
                operations.append({
                    "diff_type": "duplicate",
                    "operation": "no_op",
                    "model": "Fact",
                    "target_id": prev["fact_id"],
                    "semantic_key": prev["semantic_key"],
                    "reason": "同一来源或相同证据重复输入，不新增 Fact 或 FactEvidence",
                })
            else:
                diff_summary["evidence_added"] += 1
                operations.append({
                    "diff_type": "evidence_added",
                    "operation": "add_evidence",
                    "model": "Fact",
                    "target_id": prev["fact_id"],
                    "semantic_key": prev["semantic_key"],
                    "subject_ref": prev["subject_ref"],
                    "payload": ft,
                    "evidence": cand_ev,
                })
        elif prev.get("predicate") == "unsplit_candidate_metric" and op_hint == "promote_candidate":
            diff_summary["correction"] += 1
            # Promoting an unverified candidate to verified ALWAYS requires human approval
            high_risk_reasons.append(f"candidate_promotion:{prev['fact_id']}")
            operations.append({
                "diff_type": "correction",
                "operation": "promote_candidate",
                "model": "Fact",
                "target_id": prev["fact_id"],
                "semantic_key": prev["semantic_key"],
                "subject_ref": prev["subject_ref"],
                "payload": ft,
                "evidence": cand_ev,
            })
        else:
            diff_summary["conflict"] += 1
            sem_hash = _short_hash(prev["semantic_key"])
            cf_id = f"CONF-SEM-{sem_hash}"
            operations.append({
                "diff_type": "conflict",
                "operation": "raise_conflict",
                "model": "Conflict",
                "target_id": cf_id,
                "fact_id": prev["fact_id"],
                "semantic_key": prev["semantic_key"],
                "subject_ref": prev["subject_ref"],
                "existing_value": prev.get("value"),
                "incoming_value": ft.get("value"),
                "payload": ft,
                "evidence": cand_ev,
            })

    # 5. Process Study status changes
    for sc in extraction.get("status_changes", []):
        sid = sc.get("study_id")
        if sid and sid in studies:
            st = studies[sid]
            affected_studies.add(sid)
            field = sc.get("field", "recruitment")
            old_val = (st.get("status") or {}).get(field)
            new_val = sc.get("new_value")
            if old_val == new_val:
                diff_summary["duplicate"] += 1
                operations.append({
                    "diff_type": "duplicate",
                    "operation": "no_op",
                    "model": "Study",
                    "target_id": sid,
                    "reason": f"Study {sid} status.{field} 已为 {new_val}",
                })
            else:
                diff_summary["status_changed"] += 1
                # Programmatic high-risk check for status changes
                if field in ("results", "registered") or sc.get("is_conflict") or new_val in ("Completed", "Completed_SIMULATED", "Terminated", "Suspended"):
                    high_risk_reasons.append(f"recruitment_or_stage_status_change:{sid}")
                operations.append({
                    "diff_type": "status_changed",
                    "operation": "update_status",
                    "model": "Study",
                    "target_id": sid,
                    "field": field,
                    "old_value": old_val,
                    "new_value": new_val,
                    "evidence": cand_ev,
                })
        elif sid:
            unsupported_errors.append(f"[UNKNOWN_STUDY] Status change references non-existent Study: {sid}")

    # 5b. Process explicit relation_mentions (Relation.insert)
    existing_relations = _load_dir_map(store_dir, "relations", "relation_id")
    for rm in extraction["candidates"].get("relations", []):
        rid = rm.get("relation_id") or f"REL-K3-{_short_hash(str(rm.get('from_ref')) + '|' + str(rm.get('to_ref')) + '|' + str(rm.get('relation_type')) + '|' + str(rm.get('entity_role')))}"
        if rid in existing_relations:
            diff_summary["duplicate"] += 1
            operations.append({
                "diff_type": "duplicate",
                "operation": "no_op",
                "model": "Relation",
                "target_id": rid,
                "reason": f"Relation {rid} 已存在",
            })
            continue
        rel_payload = dict(rm)
        rel_payload["relation_id"] = rid
        rel_payload.setdefault("evidence_ids", [ev_id])
        if ev_id not in rel_payload["evidence_ids"]:
            rel_payload["evidence_ids"].append(ev_id)
        diff_summary["new_fact"] += 1
        high_risk_reasons.append(f"relation_insert:{rid}")
        operations.append({
            "diff_type": "new_fact",
            "operation": "insert",
            "model": "Relation",
            "target_id": rid,
            "payload": rel_payload,
            "evidence": cand_ev,
        })

    # 6. Process explicit merge proposals (always high-risk!)
    for mp in extraction.get("merge_proposals", []):
        kind = mp.get("kind", "study_identity_merge")
        high_risk_reasons.append(f"{kind}:{mp.get('source_id')}->{mp.get('target_id')}")
        operations.append({
            "diff_type": "status_changed",
            "operation": "link",
            "model": "Relation",
            "target_id": f"REL-MERGE-{_short_hash(str(mp))}",
            "payload": mp,
            "evidence": cand_ev,
        })

    # 7. Weak matches also require human review
    for wm in resolved.get("weak_matches", []):
        high_risk_reasons.append(f"weak_match:{wm['kind']}")
        operations.append({
            "diff_type": "no_change",
            "operation": "queue_candidate",
            "model": "Candidate",
            "target_id": f"CAND-{_short_hash(str(wm['input']))}",
            "payload": wm,
            "evidence": cand_ev,
        })

    # 8. Process Event mentions
    has_substantive_change = any(op["operation"] not in ("no_op",) for op in operations)
    if has_substantive_change:
        for evm in extraction["candidates"].get("events", []):
            ev_id_new = evm.get("event_id") or f"EVT-K3-{_short_hash(raw_pkg['raw_id'] + ':' + evm['title'])}"
            if evm.get("event_type") in ("clinical_followup", "regulatory_approval", "safety_signal", "recruitment_status_change"):
                high_risk_reasons.append(f"high_risk_event:{ev_id_new}")
            operations.append({
                "diff_type": "status_changed",
                "operation": "insert",
                "model": "Event",
                "target_id": ev_id_new,
                "payload": evm,
                "evidence": cand_ev,
            })

    if not operations or all(op["operation"] == "no_op" for op in operations):
        diff_summary["no_change"] += 1

    return {
        "diff_summary": diff_summary,
        "operations": operations,
        "has_substantive_change": has_substantive_change,
        "high_risk_reasons": sorted(set(high_risk_reasons)),
        "unsupported_errors": unsupported_errors,
        "review_required": len(high_risk_reasons) > 0,
        "affected_entity_ids": sorted(affected_entities),
        "affected_study_ids": sorted(affected_studies),
        "affected_case_ids": sorted(affected_cases),
    }
