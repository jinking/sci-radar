"""Read-only, separately identified projection. Never a production Store or K3 input."""
import argparse
import hashlib
import json
import re
from pathlib import Path

CONDITIONS = frozenset({"spinal_cord_injury", "traumatic_sci", "subacute_traumatic_sci",
                        "chronic_cervical_sci", "thoracolumbar_sci"})
FILES = ("studies.json", "index.json", "wiki.md")

def digest(data):
    return hashlib.sha256(data).hexdigest()

def read_regular(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular, non-symlink file")
    return path.read_bytes()

def load_view(directory, expected_manifest_sha256):
    root = Path(directory)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Invalid view directory")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_manifest_sha256 or ""):
        raise ValueError("An independently supplied manifest hash is required")
    raw = read_regular(root / "manifest.json")
    if digest(raw) != expected_manifest_sha256:
        raise ValueError("Manifest hash mismatch")
    manifest = json.loads(raw)
    schema = manifest.get("schema")
    names = FILES + (("sources.json",) if schema == "sci-radar-standard-view-v2" else ())
    if schema not in ("sci-radar-standard-view-v1", "sci-radar-standard-view-v2") or set(manifest.get("files", {})) != set(names):
        raise ValueError("Unsupported manifest")
    contents = {}
    for name in names:
        data = read_regular(root / name)
        if digest(data) != manifest["files"][name]:
            raise ValueError("View file hash mismatch: " + name)
        contents[name] = data
    rows = json.loads(contents["studies.json"])
    if not isinstance(rows, list):
        raise ValueError("Invalid study list")
    ids = []
    for r in rows:
        if not isinstance(r, dict) or set(r) != {"study_id", "registry_id", "condition", "source_url"}:
            raise ValueError("Unexpected study fields")
        if not isinstance(r["registry_id"], str) or not re.fullmatch(r"NCT\d{8}", r["registry_id"]):
            raise ValueError("Invalid registry ID")
        if r["study_id"] != "STD-" + r["registry_id"] or r["condition"] not in CONDITIONS:
            raise ValueError("Invalid study identity or condition")
        if r["source_url"] != "https://clinicaltrials.gov/study/" + r["registry_id"]:
            raise ValueError("Invalid source URL")
        ids.append(r["study_id"])
    if ids != sorted(set(ids)) or manifest.get("study_count") != len(ids):
        raise ValueError("Duplicate, unsorted or mismatched studies")
    if json.loads(contents["index.json"]) != ids:
        raise ValueError("Index inconsistent with study list")
    sources = None
    if schema == "sci-radar-standard-view-v2":
        sources = json.loads(contents["sources.json"])
        if not isinstance(sources, list) or len(sources) != len(rows):
            raise ValueError("Source coverage mismatch")
        for row, source in zip(rows, sources):
            if (not isinstance(source, dict) or set(source) != {"registry_id", "source_url", "checked_on", "scope"}
                    or source["registry_id"] != row["registry_id"]
                    or not re.fullmatch(r"https://pubmed\.ncbi\.nlm\.nih\.gov/[0-9]{4,9}/", source["source_url"])
                    or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", source["checked_on"])
                    or source["scope"] != "bibliographic_identifiers_and_derived_category"):
                raise ValueError("Invalid source metadata")
    if contents["wiki.md"].decode() != render_wiki(rows, sources):
        raise ValueError("Wiki inconsistent with study list")
    return manifest, rows, sources

def render_wiki(rows, sources=None):
    lines = ["# 标准只读研究索引", "", "此视图仅包含筛选后的登记编号与分类。研究内容需要独立核验。", ""]
    lines += [f"- [{r['registry_id']}]({r['source_url']}) · {r['condition']}" for r in rows]
    if sources is not None:
        lines += ["", "分类依据仅为论文索引摘要，未核验全文或疗效。", ""]
        lines += [f"- {s['registry_id']} · [PubMed]({s['source_url']}) · 核对日期 {s['checked_on']}" for s in sources]
    return "\n".join(lines) + "\n"

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--view", required=True)
    p.add_argument("--manifest-sha256", required=True)
    p.add_argument("--query")
    p.add_argument("--wiki", action="store_true")
    p.add_argument("--sources", action="store_true")
    a = p.parse_args()
    manifest, rows, sources = load_view(a.view, a.manifest_sha256)
    if a.sources:
        if manifest["schema"] != "sci-radar-standard-view-v2":
            raise SystemExit("Source metadata unavailable")
        print(json.dumps(sources, ensure_ascii=False, indent=2))
    elif a.wiki:
        print(render_wiki(rows, sources), end="")
    elif a.query:
        print(json.dumps([r for r in rows if r["study_id"] == a.query or r["registry_id"] == a.query], ensure_ascii=False, indent=2))
    else:
        print(json.dumps({"status": "VIEW_INTEGRITY_PASSED", "study_count": len(rows),
                          "full_production_audit": False}, ensure_ascii=False))

if __name__ == "__main__":
    main()
