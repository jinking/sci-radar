"""Read-only batch evidence review. No production writes or automatic medical approvals."""
import argparse
import csv
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlsplit

SHA = re.compile(r"[0-9a-f]{64}")
REQUIRED = ("fact_id", "study_id", "predicate", "evidence_id", "source_url", "source_version",
            "source_sha256", "source_locator", "population_scope", "analysis_population",
            "timepoint", "unit", "verification_status", "license_status",
            "redistribution_scope", "reviewer", "reviewed_at", "decision_reason")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def regular(root, name):
    """Read only a regular file beneath root, rejecting symlinks and traversal."""
    root = Path(root).absolute()
    rel = Path(name)
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError("unsafe path")
    path = root / rel
    if any(p.is_symlink() for p in (path, *path.parents)) or not path.is_file():
        raise ValueError("missing or unsafe file")
    return path.read_bytes()


def inventory(projection):
    root = Path(projection)
    facts = {}
    groups = defaultdict(list)
    for path in sorted((root / "facts").glob("*.json")):
        fact = json.loads(regular(root, "facts/" + path.name))
        fid = fact["fact_id"]
        if fid in facts or path.stem != fid:
            raise ValueError("duplicate or mismatched fact ID")
        facts[fid] = fact
        for evidence in fact.get("evidence", []):
            eid = evidence["evidence_id"]
            meta = json.loads(regular(root, "evidence/" + eid + ".json"))
            if meta.get("evidence_id") != eid:
                raise ValueError("evidence identity mismatch")
            groups[eid].append({"fact_id": fid, "study_id": (fact.get("publication_context") or {}).get("study_ref") or fact.get("subject_ref"),
                                "subject_ref": fact.get("subject_ref"), "predicate": fact.get("predicate"), "source_url": meta.get("source_url")})
    return facts, dict(groups)


def check_decisions(path, expected_sha256, source_root, facts, groups):
    if not SHA.fullmatch(expected_sha256 or ""):
        raise ValueError("independent decision hash required")
    raw = Path(path).read_bytes()
    if digest(raw) != expected_sha256:
        raise ValueError("decision hash mismatch")
    rows = json.loads(raw)
    if not isinstance(rows, list):
        raise ValueError("decisions must be a list")
    seen, results = set(), []
    for row in rows:
        if not all(isinstance(row.get(k), str) and row[k].strip() for k in REQUIRED):
            raise ValueError("incomplete decision")
        fid, eid = row["fact_id"], row["evidence_id"]
        if fid in seen or fid not in facts or eid not in groups:
            raise ValueError("duplicate or unknown fact/evidence")
        seen.add(fid)
        fact = facts[fid]
        match = next((x for x in groups[eid] if x["fact_id"] == fid), None)
        if not match or match["study_id"] != row["study_id"] or fact.get("predicate") != row["predicate"] or match["source_url"] != row["source_url"]:
            raise ValueError("fact, study or evidence identity mismatch")
        url = urlsplit(row["source_url"])
        if url.scheme != "https" or not url.hostname or url.username or url.password:
            raise ValueError("invalid source URL")
        if not SHA.fullmatch(row["source_sha256"]):
            raise ValueError("invalid source hash")
        source = regular(source_root, row.get("snapshot_path", ""))
        if digest(source) != row["source_sha256"] or not source:
            raise ValueError("source hash mismatch or empty source")
        eligible = (row["verification_status"] == "supported_scoped"
                    and row["license_status"] == "reviewed"
                    and row["redistribution_scope"] == "structured_facts_allowed"
                    and "value" in row and row["value"] is not None
                    and not isinstance(row["value"], bool))
        results.append({"fact_id": fid, "eligible_for_projection": eligible,
                        "decision_reason": row["decision_reason"],
                        **({"value": row["value"], "source_sha256": row["source_sha256"]} if eligible else {})})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--projection", required=True, help="knowledge directory")
    parser.add_argument("--output", required=True, help="new JSON report path")
    parser.add_argument("--decisions")
    parser.add_argument("--decisions-sha256")
    parser.add_argument("--source-root")
    args = parser.parse_args()
    facts, groups = inventory(args.projection)
    report = {"authority": "read_only_review", "fact_count": len(facts),
              "evidence_groups": groups, "decisions": []}
    if args.decisions:
        if not args.source_root:
            parser.error("--source-root is required with --decisions")
        report["decisions"] = check_decisions(args.decisions, args.decisions_sha256,
                                                args.source_root, facts, groups)
    elif args.decisions_sha256 or args.source_root:
        parser.error("decision options require --decisions")
    eligible = {r["fact_id"] for r in report["decisions"] if r["eligible_for_projection"]}
    report["candidate_fact_ids"] = sorted(eligible)
    report["held_fact_ids"] = sorted(fid for fid, f in facts.items() if "value" not in f and fid not in eligible)
    report["counts"] = {"evidence_groups": len(groups), "candidates": len(eligible),
                        "held": len(report["held_fact_ids"])}
    with Path(args.output).open("x", encoding="utf-8") as out:
        json.dump(report, out, ensure_ascii=False, indent=2)
        out.write("\n")


if __name__ == "__main__":
    main()
