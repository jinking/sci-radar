"""Read-only knowledge quality screening. A finding is not a medical verdict."""
from collections import defaultdict
import re

RULES = {
    "DQ01": ("Study", "ERROR", "species contradicts study type", "Review study design and population."),
    "DQ02": ("Study", "WARNING", "title contains a competing disease term", "Check the complete study population."),
    "DQ03": ("Study", "WARNING", "confirmed identity lacks confirmed external identifiers", "Verify registry identity and cross references."),
    "DQ04": ("Study", "WARNING", "external identifier appears on multiple studies", "Review identity before merging."),
    "DQ05": ("Fact", "ERROR", "unknown state contains a numeric value", "Preserve unknown state and review the source."),
    "DQ06": ("Fact", "WARNING", "planned count cites a subset or follow-up", "Check the registered target and source version."),
    "DQ07": ("Study", "WARNING", "zero count needs source confirmation", "Verify whether zero is reported or a missing value."),
    "DQ08": ("Study", "WARNING", "preclinical study has a clinical phase label", "Verify the study design."),
    "DQ09": ("Event", "WARNING", "verified regulatory event lacks decision or indication", "Check the regulatory decision and indication."),
    "DQ10": ("Event", "WARNING", "approval claim lacks structured regulatory evidence", "Verify authorization and indication."),
    "DQ11": ("Fact", "ERROR", "authoritative fact is not linked to its study", "Check the study projection and fact link."),
    "DQ12": ("Evidence", "INFO", "available local evidence lacks a hash or version", "Review provenance before relying on the evidence."),
    "DQ13": ("Study", "WARNING", "title mentions an animal while study is classified as human clinical", "Review the original population and study design."),
}
COUNT_FIELDS = ("planned", "enrolled", "treated", "completed", "efficacy_analysis", "safety_analysis")
DISEASE = re.compile(r"Parkinson|Alzheimer|帕金森|阿尔茨海默|脑卒中|stroke|multiple sclerosis", re.I)
ANIMAL_TITLE = re.compile(r"\b(mice|mouse|murine|rats?|rodents?|zebrafish)\b|小鼠|大鼠|啮齿|斑马鱼", re.I)
ANIMAL = {"mouse", "rat", "mice", "zebrafish", "非人灵长类", "小鼠", "大鼠"}
SCI = {"spinal_cord_injury", "traumatic_sci", "chronic_cervical_sci", "subacute_traumatic_sci"}


def scan_records(records, stage="audit"):
    """Return deterministic findings without modifying input. Stage is informational."""
    if stage not in ("ingestion", "k3", "k4", "audit"):
        raise ValueError("Unknown stage")
    out = []
    def add(rule, oid, value, refs=(), related=()):
        typ, severity, reason, action = RULES[rule]
        out.append(dict(rule_id=rule, object_type=typ, object_id=oid, severity=severity,
                        value=value, evidence_ids=sorted(set(refs)), related_ids=sorted(set(related)),
                        reason=reason, recommendation=action, stage=stage,
                        blocks_submission=False))
    studies = records.get("studies", [])
    facts = records.get("facts", [])
    by_id = {s["study_id"]: s for s in studies}
    external = defaultdict(set)
    for s in studies:
        sid = s["study_id"]
        typ = s.get("study_type")
        species = (s.get("population") or {}).get("species")
        if (typ == "clinical_trial" and species in ANIMAL) or (typ == "animal_study" and species == "human"):
            add("DQ01", sid, [typ, species])
        if ANIMAL_TITLE.search(s.get("title") or "") and (typ == "clinical_trial" or species == "human"):
            add("DQ13", sid, s.get("title"))
        if s.get("condition") in SCI and DISEASE.search(s.get("title") or ""):
            add("DQ02", sid, s.get("title"))
        ids = s.get("external_ids") or []
        if s.get("identity_status") == "confirmed" and (not ids or any(x.get("match_status") not in ("confirmed", "verified") for x in ids)):
            add("DQ03", sid, ids)
        for x in ids:
            if x.get("value"):
                external[(x.get("scheme"), x["value"])].add(sid)
        phase = str((s.get("design") or {}).get("phase", ""))
        if typ in ("animal_study", "preclinical") and re.search(r"phase\s*[1-4]|临床[一二三四]期|pivotal", phase, re.I):
            add("DQ08", sid, phase)
        for field in COUNT_FIELDS:
            value = (s.get("sample_size") or {}).get(field)
            if type(value) is int and value == 0:
                add("DQ07", sid, field)
    for key, ids in external.items():
        if len(ids) > 1:
            for sid in sorted(ids):
                add("DQ04", sid, list(key), related=ids - {sid})
    for f in facts:
        fid = f["fact_id"]
        state, value = f.get("value_state"), f.get("value")
        refs = [e["evidence_id"] for e in f.get("fact_evidences", []) if e.get("evidence_id")]
        if state in ("Pending", "Unknown", "NR") and type(value) in (int, float):
            add("DQ05", fid, [state, value], refs)
        if f.get("predicate") == "planned_enrollment" and any(
                re.search(r"cohort|follow.up|actual|实际|随访|首批", str(e.get("support_note", "")), re.I)
                for e in f.get("fact_evidences", [])):
            add("DQ06", fid, value, refs)
        study = by_id.get(f.get("subject_ref"))
        if study and fid not in study.get("fact_ids", []):
            add("DQ11", fid, f.get("subject_ref"), refs)
    for e in records.get("events", []):
        d = e.get("regulatory_decision") or {}
        if e.get("event_type") == "regulatory_event" and e.get("verification_status") == "verified" and (
                not d or not d.get("indication") or not d.get("decision_kind")):
            add("DQ09", e["event_id"], d)
        text = " ".join(str(e.get(k, "")) for k in ("title", "description", "summary"))
        if (re.search(r"器械|设备|系统|device", text, re.I)
                and re.search(r"获批|批准上市|注册批准|marketing approval|FDA.approved|NMPA.approved", text, re.I)
                and not d):
            add("DQ10", e["event_id"], text[:200])
    for e in records.get("evidence", []):
        if e.get("access_status") == "local_raw_snapshot" and (
                not e.get("source_sha256") or not e.get("raw_version_id")):
            add("DQ12", e["evidence_id"], "missing hash or version")
    return sorted(out, key=lambda x: (x["rule_id"], x["object_id"], str(x["value"])))
