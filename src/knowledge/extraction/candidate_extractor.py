import hashlib
import re
import time


def _short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8].upper()


def _normalize_ext_entry(scheme: str, value: str, match_status: str = "confirmed") -> dict:
    sch = str(scheme or "").strip().upper()
    val = str(value or "").strip()
    if not sch or not val:
        return None
    if sch == "NCT":
        val = val.upper()
    elif sch == "PMCID":
        val = val.upper()
    elif sch == "PMID":
        val = re.sub(r"^PMID:\s*", "", val, flags=re.IGNORECASE)
    elif sch == "DOI":
        val = re.sub(r"^https?://(dx\.)?doi\.org/", "", val, flags=re.IGNORECASE)
        val = re.sub(r"^doi:\s*", "", val, flags=re.IGNORECASE).lower()
    elif sch == "ORPHANET":
        val = re.sub(r"^ORPHA(NET)?:\s*", "", val, flags=re.IGNORECASE)
    return {"scheme": sch, "value": val, "match_status": match_status or "confirmed"}


def normalize_study_external_ids(st: dict) -> list:
    """Normalize both nested external_ids and flat nct_id/pmid/pmcid/doi/etc. fields into standard external_ids."""
    entries = []
    seen = set()

    def _add(sch: str, val: str, ms: str = "confirmed"):
        norm = _normalize_ext_entry(sch, val, ms)
        if not norm:
            return
        k = (norm["scheme"], norm["value"])
        if k not in seen:
            seen.add(k)
            entries.append(norm)

    for ext in st.get("external_ids") or []:
        if isinstance(ext, dict):
            _add(ext.get("scheme"), ext.get("value"), ext.get("match_status", "confirmed"))

    flat_single = [
        ("nct_id", "NCT"),
        ("nct", "NCT"),
        ("chictr_id", "CHICTR"),
        ("chictr", "CHICTR"),
        ("pmid", "PMID"),
        ("pmcid", "PMCID"),
        ("pmc", "PMCID"),
        ("doi", "DOI"),
        ("eudract_id", "EUDRACT"),
        ("eudract", "EUDRACT"),
        ("orphanet_id", "ORPHANET"),
        ("orphanet", "ORPHANET"),
    ]
    for field, scheme in flat_single:
        if st.get(field):
            _add(scheme, st[field], "confirmed")

    flat_multi = [
        ("nct_ids", "NCT"),
        ("chictr_ids", "CHICTR"),
        ("pmids", "PMID"),
        ("pmcids", "PMCID"),
        ("dois", "DOI"),
        ("eudract_ids", "EUDRACT"),
        ("orphanet_ids", "ORPHANET"),
    ]
    for field, scheme in flat_multi:
        for v in st.get(field) or []:
            _add(scheme, v, "confirmed")

    return entries


def extract_candidates(raw_pkg: dict, extracted_by: str = "deterministic_parser") -> dict:
    """
    K3-02 / K3-F01 / K3-F04 Knowledge Extraction Interface.
    Produces structured CandidateExtractionOutput (Fact, Event, Entity, Study, Case, Evidence).
    All outputs carry authority_level='candidate_only' and CANNOT write directly to store/.
    Never trusts candidate-declared verification_status='verified' or fabricates missing dates/entities.
    """
    raw_id = raw_pkg["raw_id"]
    raw_ver = raw_pkg["raw_version_id"]
    src_meta = raw_pkg["source_meta"]
    time_meta = raw_pkg["time_meta"]
    doc = raw_pkg["document"]
    identifiers = raw_pkg.get("identifiers", {})

    ev_id = raw_pkg.get("evidence_id") or f"EVID-K3-{_short_hash(raw_id + ':' + raw_ver)}"
    candidate_evidence = {
        "evidence_id": ev_id,
        "raw_id": raw_id,
        "raw_version_id": raw_ver,
        "raw_availability": "available",
        "source_url": src_meta.get("source_url"),
        "source_type": src_meta.get("source_type", "institutional_announcement"),
        "source_authority": src_meta.get("source_authority", "primary"),
        "content_evidence_type": raw_pkg.get("content_evidence_type", "text_markdown"),
        "source_date": time_meta.get("published_at") or "unknown",
        "locator": doc.get("locator") or {"section": "unknown", "paragraph": "unknown"},
        "excerpt": (doc.get("content") or "")[:300],
        "provenance_group_id": src_meta.get("provenance_group_id", raw_id),
        "access_status": "accessible",
        "verified_at": time_meta.get("detected_at") or time_meta.get("published_at") or "Pending",
    }

    cand_entities = []
    for em in raw_pkg.get("entity_mentions", []):
        cand_entities.append({
            "entity_id": em.get("entity_id"),
            "name": em.get("name"),
            "canonical_name_zh": em.get("canonical_name_zh"),
            "canonical_name_en": em.get("canonical_name_en"),
            "aliases": em.get("aliases", []),
            "historical_ids": em.get("historical_ids"),
            "entity_type": em.get("entity_type", "company"),
            "external_ids": em.get("external_ids"),
            "country_region": em.get("country_region") or "Pending",
            "priority": em.get("priority"),
            "technology_tags": em.get("technology_tags"),
            "baseline_ref": em.get("baseline_ref"),
            "authority_level": "candidate_only",
        })

    cand_studies = []
    for st in raw_pkg.get("study_mentions", []):
        st_copy = dict(st, authority_level="candidate_only")
        st_copy["external_ids"] = normalize_study_external_ids(st_copy)
        cand_studies.append(st_copy)
    if not cand_studies and identifiers.get("nct_ids"):
        for nct in identifiers["nct_ids"]:
            cand_studies.append({
                "study_id": None,
                "external_ids": normalize_study_external_ids({"nct_id": nct}),
                "title": doc.get("title", ""),
                "authority_level": "candidate_only",
            })

    # Deduplicate study mentions within the same package if they share study_id or confirmed external_id
    dedup_studies = []
    for st in cand_studies:
        st_keys = {(e["scheme"], e["value"]) for e in st.get("external_ids", []) if not e["value"].startswith("PENDING")}
        merged = False
        for prev in dedup_studies:
            prev_keys = {(e["scheme"], e["value"]) for e in prev.get("external_ids", []) if not e["value"].startswith("PENDING")}
            same_sid = st.get("study_id") and prev.get("study_id") and st["study_id"] == prev["study_id"]
            if same_sid or (st_keys & prev_keys):
                prev["external_ids"] = normalize_study_external_ids({
                    "external_ids": prev.get("external_ids", []) + st.get("external_ids", [])
                })
                if not prev.get("title") and st.get("title"):
                    prev["title"] = st["title"]
                merged = True
                break
        if not merged:
            dedup_studies.append(st)
    cand_studies = dedup_studies

    cand_cases = [dict(cs, authority_level="candidate_only") for cs in raw_pkg.get("case_mentions", [])]

    cand_facts = []
    for idx, cl in enumerate(raw_pkg.get("claims", []), start=1):
        eff_at = cl.get("effective_at") or time_meta.get("event_at") or time_meta.get("published_at") or "Pending"
        fact_item = {
            "candidate_claim_id": cl.get("claim_id") or f"CLM-{_short_hash(raw_id)}-{idx:02d}",
            "target_fact_id": cl.get("target_fact_id"),
            "subject_ref": cl.get("subject_ref"),
            "study_external_id": cl.get("study_external_id"),
            "predicate": cl["predicate"],
            "value": cl["value"],
            "value_state": cl.get("value_state", "numeric_or_text"),
            "unit": cl.get("unit", "unitless"),
            "context": cl.get("context", {}),
            "effective_at": eff_at,
            # K3-F01: Candidate cannot self-promote to verified; always starts pending
            "declared_verification_status": cl.get("verification_status", "pending"),
            "verification_status": "pending",
            "semantic_key": cl.get("semantic_key"),
            "source_support_status": cl.get("source_support_status", "Pending"),
            "support_note": cl.get("support_note") or cl.get("excerpt") or doc.get("title", ""),
            "operation_hint": cl.get("operation_hint"),
            "evidence_id": ev_id,
            "authority_level": "candidate_only",
        }
        cand_facts.append(fact_item)

    cand_events = []
    for idx, ev in enumerate(raw_pkg.get("event_mentions", []), start=1):
        occ_at = ev.get("occurred_at") or time_meta.get("event_at")
        t_prec = ev.get("time_precision") or time_meta.get("time_precision") or ("day" if occ_at else "unknown")
        cand_events.append({
            "event_id": ev.get("event_id"),
            "event_type": ev.get("event_type", "clinical_update"),
            "title": ev.get("title") or doc.get("title", ""),
            "occurred_at": occ_at or "Pending",
            "time_precision": t_prec,
            "detected_at": time_meta.get("detected_at") or "Pending",
            "primary_entity_id": ev.get("primary_entity_id"),
            "related_entity_ids": ev.get("related_entity_ids", []),
            "study_id": ev.get("study_id"),
            "case_id": ev.get("case_id"),
            "evidence_ids": [ev_id],
            "verification_status": "pending",
            "authority_level": "candidate_only",
        })

    cand_relations = [dict(r, authority_level="candidate_only") for r in raw_pkg.get("relation_mentions", [])]

    return {
        "protocol_version": "1.0",
        "authority_level": "candidate_only",
        "direct_store_write_allowed": False,
        "raw_id": raw_id,
        "raw_version_id": raw_ver,
        "content_sha256": raw_pkg["content_sha256"],
        "is_simulated": raw_pkg.get("is_simulated", False),
        "extracted_by": extracted_by,
        "extracted_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "candidates": {
            "entities": cand_entities,
            "studies": cand_studies,
            "cases": cand_cases,
            "evidence": [candidate_evidence],
            "facts": cand_facts,
            "events": cand_events,
            "relations": cand_relations,
        },
        "status_changes": raw_pkg.get("status_changes", []),
        "merge_proposals": raw_pkg.get("merge_proposals", []),
    }
