"""Interpret explicitly reviewed regulatory decisions without title inference."""
from datetime import date

DECISIONS = frozenset({"unknown", "submitted", "under_review", "approved", "cleared",
                       "rejected", "withdrawn", "revoked"})
MARKETING_KINDS = frozenset({"marketing_approval", "pma_approval", "510k_clearance"})
FIELDS = ("authority", "product_id", "indication", "region", "decision",
          "decision_kind", "decided_at")


def regulatory_status(events, evidence, as_of=None):
    """Return latest verified decision per product, indication, region and authority.

    The evidence assertion must independently match the event assertion. A news
    title or a legacy verification label cannot establish a marketing decision.
    """
    as_of = as_of or date.today().isoformat()
    latest = {}
    for event in events:
        record = event.get("regulatory_decision")
        if (not isinstance(record, dict) or event.get("event_type") != "regulatory_event"
                or event.get("verification_status") != "verified"):
            continue
        if any(not isinstance(record.get(k), str) or not record[k].strip() for k in FIELDS):
            continue
        if (record["decision"] not in DECISIONS or record.get("verification_status") != "verified"
                or not isinstance(record.get("authorization_id", ""), str)):
            continue
        try:
            decided = date.fromisoformat(record["decided_at"])
            if decided > date.fromisoformat(as_of):
                continue
        except ValueError:
            continue
        ids = record.get("evidence_ids", [])
        if not ids or not set(ids) <= set(event.get("evidence_ids", [])):
            continue
        def supports(eid):
            ev = evidence.get(eid, {})
            assertion = ev.get("regulatory_assertion", {})
            return (ev.get("source_type") == "regulatory_file"
                    and ev.get("verification_status") == "verified"
                    and bool(ev.get("source_url"))
                    and all(assertion.get(k) == record[k] for k in FIELDS)
                    and assertion.get("authorization_id", "") == record.get("authorization_id", ""))
        if not all(supports(eid) for eid in ids):
            continue
        key = tuple(record[k] for k in ("authority", "product_id", "indication", "region", "decision_kind")) + (record.get("authorization_id", ""),)
        item = dict(record, event_id=event.get("event_id"), evidence_ids=list(ids))
        old = latest.get(key)
        if old and old["decided_at"] == record["decided_at"] and (
            old["decision"], old["decision_kind"]) != (record["decision"], record["decision_kind"]):
            # Conflicting decisions on the same date require review.
            item["decision"] = "unknown"
            item["conflict"] = True
        elif old and old["decided_at"] >= record["decided_at"]:
            continue
        latest[key] = item
    return list(latest.values())


def sci_marketing_decisions(events, evidence, as_of=None):
    return [r for r in regulatory_status(events, evidence, as_of)
            if r["decision_kind"] in MARKETING_KINDS
            and ((r["decision_kind"] == "510k_clearance" and r["decision"] == "cleared")
                 or (r["decision_kind"] in ("marketing_approval", "pma_approval") and r["decision"] == "approved"))
            and r["indication"] == "spinal_cord_injury"]
