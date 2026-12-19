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


# These roles establish a research relationship. Licensing and external
# references remain visible as context and do not establish clinical ownership.
PARTICIPATING_ROLES = frozenset({
    "研究主导方", "临床试验申办方", "研究负责人", "第一作者所属团队",
    "通讯作者所属团队", "联合研究方", "临床试验参与中心", "产品研发方",
})
CONTEXT_ROLES = frozenset({"技术授权方", "外部参考研究"})


def _verified_study_roles(entity_id, ctx):
    roles = {}
    for r in ctx.get("entity_to_relations", {}).get(entity_id, []):
        if (r.get("from_ref") != entity_id or r.get("attribution_status") != "verified"
                or r.get("relation_type") != "participates_in_study"):
            continue
        roles.setdefault(r.get("to_ref"), set()).add(r.get("entity_role") or r.get("role"))
    return roles


def confirmed_entity_study_ids(entity_id, ctx):
    return {sid for sid, roles in _verified_study_roles(entity_id, ctx).items()
            if roles & PARTICIPATING_ROLES}


def partition_entity_studies(entity_id, ctx):
    ids = ctx.get("entity_to_studies", {}).get(entity_id, [])
    eligible, pending, excluded = partition_studies(ids, ctx["studies"])
    roles = _verified_study_roles(entity_id, ctx)
    confirmed = {sid for sid, values in roles.items() if values & PARTICIPATING_ROLES}
    contextual = {sid for sid, values in roles.items() if values & CONTEXT_ROLES} - confirmed
    pending = list(dict.fromkeys(pending + [sid for sid in eligible
                                           if sid not in confirmed and sid not in contextual]))
    excluded = list(dict.fromkeys(excluded + [sid for sid in eligible if sid in contextual]))
    return [sid for sid in eligible if sid in confirmed], pending, excluded


def eligible_entity_cases(entity_id, ctx):
    """Require an independently verified direct case relationship for staging."""
    ids = ctx.get("entity_to_cases", {}).get(entity_id, [])
    direct = {r.get("to_ref") for r in ctx.get("entity_to_relations", {}).get(entity_id, [])
              if r.get("from_ref") == entity_id and r.get("attribution_status") == "verified"
              and r.get("relation_type") == "references_case"
              and (r.get("entity_role") or r.get("role")) in PARTICIPATING_ROLES}
    return [cid for cid in eligible_cases(ids, ctx) if cid in direct]
