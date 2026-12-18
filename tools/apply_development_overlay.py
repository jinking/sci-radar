"""Apply verified source and test changes to a separately restored baseline."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import yaml

ROOT = Path(__file__).resolve().parents[1]

def sha(data):
    return hashlib.sha256(data).hexdigest()

def store_digest(store):
    h = hashlib.sha256()
    for p in sorted(store.rglob("*.yaml"), key=lambda p: p.relative_to(store).as_posix()):
        rel = p.relative_to(store).as_posix()
        if rel != "manifest.yaml":
            h.update(rel.encode())
            h.update(p.read_bytes())
    return h.hexdigest()

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    args = parser.parse_args()
    baseline = args.baseline.resolve()
    if baseline.name != "baseline" or baseline.is_relative_to(ROOT) or ROOT.is_relative_to(baseline):
        raise SystemExit("Use a separately restored baseline outside the checkout.")
    overlay = json.loads((ROOT / "development-overlay.json").read_text())
    lock = json.loads((ROOT / "production-lock.json").read_text())
    if (overlay["base_archive_sha256"] != lock["archive_sha256"] or
        overlay["store_digest"] != lock["store_digest"] or
        store_digest(baseline / "store") != lock["store_digest"]):
        raise SystemExit("Baseline or overlay does not match the locked release.")
    todo = []
    for name, hashes in overlay["files"].items():
        parts = name.split("/")
        if parts[0] not in ("src", "tests") or any(p in ("", ".", "..", ".git") for p in parts) or "\\" in name:
            raise SystemExit("Unsafe overlay path.")
        src, dst = ROOT / name, baseline / name
        if any(p.is_symlink() for p in (src, *src.parents, dst, *dst.parents)):
            raise SystemExit("Symlinks are not allowed.")
        if sha(src.read_bytes()) != hashes["development_sha256"]:
            raise SystemExit("Development hash mismatch: " + name)
        actual = sha(dst.read_bytes()) if dst.exists() else None
        if actual != hashes["original_sha256"]:
            raise SystemExit("Baseline file mismatch: " + name)
        todo.append((src, dst))
    for src, dst in todo:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    if store_digest(baseline / "store") != lock["store_digest"]:
        raise SystemExit("Unexpected Store change.")
    print("Development overlay applied to isolated baseline. Store unchanged.")

if __name__ == "__main__":
    main()
