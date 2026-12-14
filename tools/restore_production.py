#!/usr/bin/env python3
"""Restore the exact private SCI Radar release to a new, separate directory."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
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

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path, help="Authorized local Google Drive ZIP, never a URL or credential")
    p.add_argument("--output", type=Path, required=True, help="New directory outside the Git checkout")
    a = p.parse_args()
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
            if sha_bytes(m) != lock["manifest_sha256"] or m != (ROOT/"PRODUCTION_MANIFEST.yaml").read_bytes():
                raise SystemExit("Manifest bytes mismatch; nothing restored.")
            meta = yaml.safe_load(m)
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
            for section in ("src", "config"):
                for f in sorted((ROOT/section).rglob("*")):
                    if not f.is_file() or "__pycache__" in f.parts or f.suffix == ".pyc":
                        continue
                    logical = f.relative_to(ROOT).as_posix()
                    if f.is_symlink() or f.read_bytes() != z.read("baseline/" + logical):
                        raise SystemExit("Git code/config differs from exact archive: " + logical)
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
                if out.exists() or out.is_symlink():
                    raise SystemExit("Do not overwrite existing output.")
                os.rename(stage, out)
            finally:
                if stage.exists():
                    shutil.rmtree(stage)
    print(json.dumps({"manifest_id": meta["manifest_id"], "store_digest": meta["store_digest"],
                      "restored_archive_members": len(files), "store_counts": meta["store_counts"],
                      "git_checkout_untouched": True}, ensure_ascii=False))
if __name__ == "__main__":
    main()
