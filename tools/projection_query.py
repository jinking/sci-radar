"""Verify and query a read-only SCI Radar projection. Never opens a production Store."""
import argparse
import hashlib
import json
from pathlib import Path

KINDS = ("facts", "evidence", "relations", "events", "conflicts", "studies", "entities")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def load_manifest(root, expected):
    root = Path(root).resolve()
    path = root / "manifest.yaml"
    raw = path.read_bytes()
    if len(expected) != 64 or digest(raw) != expected:
        raise ValueError("manifest hash mismatch")
    manifest = json.loads(raw)
    if manifest.get("authority") != "read_only_safe_projection":
        raise ValueError("not a read-only projection")
    files = manifest["file_hashes"]
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*")
              if p.is_file() and p != path}
    if any(p.is_symlink() for p in root.rglob("*")) or actual != set(files):
        raise ValueError("projection inventory mismatch")
    for name, expected_hash in files.items():
        p = (root / name).resolve()
        if not p.is_relative_to(root) or digest(p.read_bytes()) != expected_hash:
            raise ValueError("projection file mismatch: " + name)
    return root, manifest


def query(root, term=None, hidden=False, limit=20):
    if not term and not hidden:
        raise ValueError("a query or hidden filter is required")
    results = []
    for kind in KINDS:
        for path in sorted((root / kind).glob("*")):
            if path.suffix not in (".json", ".md"):
                continue
            text = path.read_text(encoding="utf-8")
            if term and term.casefold() not in (path.name + " " + text).casefold():
                continue
            obj = json.loads(text) if path.suffix == ".json" else {}
            if hidden and (kind != "facts" or "value" in obj):
                continue
            result = {"id": path.stem, "kind": kind, "path": path.relative_to(root).as_posix()}
            for field in ("predicate", "subject_ref", "value", "value_access", "source_url", "evidence"):
                if field in obj:
                    result[field] = obj[field]
            if not obj:
                result["title"] = text.splitlines()[0].lstrip("# ") if text else ""
            results.append(result)
            if len(results) >= limit:
                return results
    return results



def trace_fact(root, fact_id):
    if not fact_id.startswith("FACT-") or any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for c in fact_id):
        raise ValueError("invalid fact ID")
    fact = json.loads((root / "facts" / (fact_id + ".json")).read_text())
    sources = []
    for ref in fact.get("evidence", []):
        eid = ref["evidence_id"]
        if any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for c in eid):
            raise ValueError("invalid evidence ID")
        evidence = json.loads((root / "evidence" / (eid + ".json")).read_text())
        sources.append({"evidence_id": eid, "source_url": evidence.get("source_url"),
                        "source_type": evidence.get("source_type"), "support": ref.get("source_support_status")})
    return {"fact": fact, "sources": sources}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--view", required=True)
    p.add_argument("--manifest-sha256", required=True)
    p.add_argument("--query")
    p.add_argument("--hidden", action="store_true")
    p.add_argument("--trace", help="Trace one Fact ID to source metadata")
    p.add_argument("--limit", type=int, default=20)
    args = p.parse_args()
    if args.limit < 1:
        p.error("--limit must be positive")
    root, _ = load_manifest(args.view, args.manifest_sha256)
    result = trace_fact(root, args.trace) if args.trace else query(root, args.query, args.hidden, args.limit)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
