"""Shared K4 study eligibility. Missing or unrecognized identity fails closed."""
SCI_CONDITIONS = frozenset({
    "spinal_cord_injury", "traumatic_sci", "subacute_traumatic_sci",
    "chronic_cervical_sci", "thoracolumbar_sci",
})


def study_eligibility(study):
    identity = study.get("identity_status")
    condition = study.get("condition")
    evidence = study.get("evidence_status") if "evidence_status" in study else "legacy_record"
    identity_confirmed = identity == "confirmed"
    sci = condition in SCI_CONDITIONS
    evidence_eligible = ("evidence_status" not in study or evidence in ("verified", "partially_verified"))
    return {
        "identity_confirmed": identity_confirmed,
        "sci": sci,
        "evidence_eligible": evidence_eligible,
        "eligible": identity_confirmed and sci and evidence_eligible,
        "pending": not identity_confirmed or not evidence_eligible,
    }


def partition_studies(ids, studies):
    eligible, pending, excluded = [], [], []
    for sid in ids:
        decision = study_eligibility(studies.get(sid, {}))
        if decision["eligible"]:
            eligible.append(sid)
        elif decision["pending"]:
            pending.append(sid)
        else:
            excluded.append(sid)
    return eligible, pending, excluded


def eligible_cases(ids, ctx):
    studies = ctx.get("studies", {})
    cases = ctx.get("cases", {})
    return [cid for cid in ids if cases.get(cid, {}).get("identity_status") == "confirmed"
            and study_eligibility(studies.get(cases[cid].get("study_id"), {}))["eligible"]]
