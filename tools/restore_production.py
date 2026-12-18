#!/usr/bin/env python3
"""Restore the exact private SCI Radar release to a new, separate directory."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
import yaml

ROOT = Path(__file__).resolve().parents[1]
def sha_bytes(data):
    return hashlib.sha256(data).hexdigest()

def digest(store):
    h = hashlib.sha256()
    for p in sorted(store.rglob("*.yaml"), key=lambda x: x.relative_to(store).as_posix()):
        rel = p.relative_to(store).as_posix()
        if rel != "manifest.yaml":
            h.update(rel.encode("utf-8"))
            h.update(p.read_bytes())
    return h.hexdigest()

def verify_full_audit(root):
    baseline = root / "baseline"
    run = subprocess.run(
        [sys.executable, "-I", "-B", str(baseline / "src/knowledge/cli.py"),
         "audit", "--scope", "full"],
        cwd=baseline, capture_output=True, text=True, check=False,
    )
    # Do not dump raw output: it may contain restricted records if an audit fails.
    if run.returncode:
        raise SystemExit("Full production audit failed; nothing restored.")
    try:
        report = json.loads(run.stdout)
        checks = report["checks"]
        names = [row["check"] for row in checks]
        passed = all(row["passed"] is True for row in checks)
    except (KeyError, TypeError, ValueError):
        raise SystemExit("Invalid full audit result; nothing restored.")
    if report.get("status") != "PASSED" or len(names) != 11 or len(set(names)) != 11 or not passed:
        raise SystemExit("Expected 11/11 full production checks; nothing restored.")
    return {"scope": "full", "status": "PASSED", "passed_checks": len(names),
            "check_names": names}

def verify_development_overlay(archive, lock):
    """Verify declared development files against the locked archive and checkout."""
    manifest_path = ROOT / "development-overlay.json"
    if manifest_path.is_symlink():
        raise SystemExit("Unsafe development overlay manifest.")
    overlay = json.loads(manifest_path.read_text())
    if overlay["base_archive_sha256"] != lock["archive_sha256"] or overlay["store_digest"] != lock["store_digest"]:
        raise SystemExit("Development overlay base mismatch.")
    files = overlay["files"]
    if not files:
        raise SystemExit("Empty development overlay.")
    for name, hashes in files.items():
        parts = name.split("/")
        if parts[0] not in ("src", "tests") or any(p in ("", ".", "..", ".git") for p in parts) or "\\" in name:
            raise SystemExit("Unsafe development overlay path.")
        path = ROOT / name
        if any(p.is_symlink() for p in [path, *path.parents] if p != ROOT.parent) or not path.is_file():
            raise SystemExit("Missing or unsafe development overlay file: " + name)
        try:
            original = sha_bytes(archive.read("baseline/" + name))
        except KeyError:
            original = None
        if original != hashes["original_sha256"] or sha_bytes(path.read_bytes()) != hashes["development_sha256"]:
            raise SystemExit("Development overlay hash mismatch: " + name)
    return files

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path, help="Locked local production ZIP, never a URL or credential")
    p.add_argument("--output", type=Path, required=True, help="New directory outside the Git checkout")
    p.add_argument("--development-overlay", action="store_true", help="Require a development overlay manifest")
    a = p.parse_args()
    supplied = a.output.absolute()
    if any(p.is_symlink() for p in (supplied, *supplied.parents)):
        p.error("Output must not contain symlinks.")
    out = a.output.resolve()
    if out.is_relative_to(ROOT) or ROOT.is_relative_to(out) or a.output.exists() or a.output.is_symlink():
        p.error("Output must be a new directory outside the Git checkout.")
    out.parent.mkdir(parents=True, exist_ok=True)
    lock = json.loads((ROOT / "production-lock.json").read_text())
    with a.archive.open("rb") as archive:
        if archive.seek(0, 2) != lock["archive_size_bytes"]:
            raise SystemExit("Archive size mismatch; nothing restored.")
        archive.seek(0)
        if hashlib.file_digest(archive, "sha256").hexdigest() != lock["archive_sha256"]:
            raise SystemExit("Archive SHA-256 mismatch; nothing restored.")
        archive.seek(0)
        with zipfile.ZipFile(archive) as z:
            m = z.read("baseline/store/manifest.yaml")
            if sha_bytes(m) != lock["manifest_sha256"]:
                raise SystemExit("Archive manifest SHA-256 mismatch; nothing restored.")
            meta = yaml.safe_load(m)
            pointer = yaml.safe_load((ROOT/"PRODUCTION_MANIFEST.yaml").read_bytes())
            fields = ("manifest_id", "parent_manifest_id", "store_environment", "committed_at", "store_digest")
            if pointer != {k: meta[k] for k in fields}:
                raise SystemExit("Track only the safe production pointer and match all its fields.")
            expected_release_files = {"tools/knowledge_release/" + k for k in ("project.py", "g11_policy.py", "background.tsv")}
            release_files = lock["archive_bound_release_files"]
            if set(release_files) != expected_release_files:
                raise SystemExit("Unexpected release policy file set.")
            for name, expected in release_files.items():
                f = ROOT / name
                if f.is_symlink() or sha_bytes(f.read_bytes()) != expected :
                    raise SystemExit("Release policy differs from locked archive.")
            if (meta["manifest_id"], meta["store_digest"], meta["store_environment"]) != (lock["manifest_id"], lock["store_digest"], "production"):
                raise SystemExit("Not the locked production release.")
            seen = set()
            files = []
            for info in z.infolist():
                n = info.filename
                parts = n.rstrip("/").split("/")
                if "\\" in n or ":" in n or any(part in ("", ".", "..", ".git") for part in parts) or stat.S_ISLNK(info.external_attr >> 16):
                    raise SystemExit("Unsafe ZIP path; nothing restored.")
                key = n.rstrip("/").casefold()
                if key in seen:
                    raise SystemExit("Duplicate ZIP path; nothing restored.")
                seen.add(key)
                if not info.is_dir():
                    files.append(info)
            baseline_count = sum(row.filename.startswith("baseline/") for row in files)
            if (len(files), baseline_count) != (lock["archive_file_count"], lock["baseline_file_count"]):
                raise SystemExit("Archive inventory differs from the production lock; nothing restored.")
            # A declared overlay permits verification of development source files.
            # Restoration still extracts the exact locked production archive.
            overlay = (verify_development_overlay(z, lock)
                       if a.development_overlay or (ROOT / "development-overlay.json").exists()
                       else {})
            compared = 0
            for section in ("src", "config"):
                for f in sorted((ROOT/section).rglob("*")):
                    if not f.is_file() or "__pycache__" in f.parts or f.suffix == ".pyc":
                        continue
                    logical = f.relative_to(ROOT).as_posix()
                    if f.is_symlink() or (logical not in overlay and f.read_bytes() != z.read("baseline/" + logical)):
                        raise SystemExit("Git code/config differs from exact archive: " + logical)
                    compared += 1
            if not compared:
                raise SystemExit("Missing repository code/config to verify; nothing restored.")
            stage = Path(tempfile.mkdtemp(prefix=".sci-restore-", dir=out.parent))
            try:
                stage.chmod(0o700)
                for info in files:
                    f = stage / info.filename
                    f.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(info) as inp, f.open("xb") as dst:
                        shutil.copyfileobj(inp, dst)
                    f.chmod(0o600)
                if digest(stage/"baseline/store") != lock["store_digest"]:
                    raise SystemExit("Restored Store Digest differs; nothing published.")
                baseline = stage / "baseline"
                for row in json.loads((stage / "logs/01-preflight.json").read_bytes())["snapshots"].values():
                    if sha_bytes((baseline / row["path"]).read_bytes()) != row["sha256"]:
                        raise SystemExit("Evidence snapshot mismatch")
                wiki = baseline / "wiki"
                compiled = yaml.safe_load((wiki / "compile_manifest.yaml").read_bytes())
                if compiled["input_manifest_id"] != meta["manifest_id"]:
                    raise SystemExit("K4 production pointer mismatch")
                for name, expected in compiled["file_hashes"].items():
                    if sha_bytes((wiki / name).read_bytes()) != expected:
                        raise SystemExit("K4 artifact mismatch")
                audit = verify_full_audit(stage)
                # The read-only audit must not have mutated the authoritative Store.
                if digest(stage/"baseline/store") != lock["store_digest"]:
                    raise SystemExit("Authoritative Store changed during validation; nothing restored.")
                if out.exists() or out.is_symlink():
                    raise SystemExit("Do not overwrite existing output.")
                os.rename(stage, out)
            finally:
                if stage.exists():
                    shutil.rmtree(stage)
    print(json.dumps({"manifest_id": meta["manifest_id"], "store_digest": meta["store_digest"],
                      "restored_archive_members": len(files), "restored_baseline_files": baseline_count,
                      "restored_archive_companions": len(files) - baseline_count,
                      "matched_repository_code_config_files": compared,
                      "full_audit": audit, "store_counts": meta["store_counts"],
                      "git_checkout_untouched": True}, ensure_ascii=False))
if __name__ == "__main__":
    main()
