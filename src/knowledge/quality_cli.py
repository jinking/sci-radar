"""Read-only screening. Write reports outside the Store."""
import argparse
import json
from pathlib import Path
import sys
import yaml

from knowledge.quality import scan_records, RULES

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--store", required=True, type=Path)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--stage", choices=("ingestion", "k3", "k4", "audit"), default="audit")
    a = p.parse_args()
    store, output = a.store.resolve(), a.output.resolve()
    if output == store or output.is_relative_to(store) or output.exists():
        raise SystemExit("Output must be a new file outside the Store")
    records = {k: [yaml.safe_load(f.read_bytes()) for f in sorted((store/k).glob("*.yaml"))]
               for k in ("studies", "facts", "events", "evidence")}
    findings = scan_records(records, a.stage)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as f:
        json.dump({"rules": RULES, "findings": findings}, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print("Findings:", len(findings))

if __name__ == "__main__":
    main()
