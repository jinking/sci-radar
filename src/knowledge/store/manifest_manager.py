import glob
import hashlib
import json
import os
import shutil
import time
import yaml


def sha256_file(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def compute_store_counts(store_dir: str) -> dict:
    folders = {
        "Entity": "entities",
        "Study": "studies",
        "Case": "cases",
        "Evidence": "evidence",
        "Fact": "facts",
        "Relation": "relations",
        "Event": "events",
        "Conflict": "conflicts",
    }
    counts = {}
    for label, sub in folders.items():
        d = os.path.join(store_dir, sub)
        counts[label] = len(glob.glob(os.path.join(d, "*.yaml"))) if os.path.isdir(d) else 0
    return counts


def compute_store_digest(store_dir: str) -> str:
    h = hashlib.sha256()
    for fp in sorted(glob.glob(os.path.join(store_dir, "**", "*.yaml"), recursive=True)):
        rel = os.path.relpath(fp, store_dir).replace("\\", "/")
        if rel == "manifest.yaml":
            continue
        h.update(rel.encode("utf-8"))
        with open(fp, "rb") as f:
            h.update(f.read())
    return h.hexdigest()


def atomic_write_yaml(path: str, data: dict):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = f"{path}.tmp.{os.getpid()}"
    with open(tmp_path, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
    os.replace(tmp_path, path)


def load_manifest(base_dir: str) -> dict:
    mpath = os.path.join(base_dir, "store", "manifest.yaml")
    if not os.path.exists(mpath):
        return init_manifest(base_dir)
    with open(mpath, "r", encoding="utf-8") as f:
        m = yaml.safe_load(f)
    if "store_environment" not in m:
        m["store_environment"] = "production"
    return m


def init_manifest(base_dir: str, force: bool = False, store_environment: str = "production") -> dict:
    store_dir = os.path.join(base_dir, "store")
    mpath = os.path.join(store_dir, "manifest.yaml")
    if os.path.exists(mpath) and not force:
        with open(mpath, "r", encoding="utf-8") as f:
            m = yaml.safe_load(f)
        if "store_environment" not in m:
            m["store_environment"] = store_environment
            atomic_write_yaml(mpath, m)
        return m

    os.makedirs(os.path.join(store_dir, "candidates"), exist_ok=True)
    manifest = {
        "manifest_id": "MAN-K2.1-FINAL-0001",
        "baseline_version": "K2.1-FINAL",
        "rules_version": "v1.0",
        "store_environment": store_environment,
        "parent_manifest_id": None,
        "committed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "last_run_id": None,
        "store_counts": compute_store_counts(store_dir),
        "store_digest": compute_store_digest(store_dir),
        "idempotency_ledger": {},
        "manifest_history": [],
        "rollback_history": [],
    }
    atomic_write_yaml(mpath, manifest)
    return manifest


class WriterLock:
    """Atomic exclusive single-writer lock using O_CREAT | O_EXCL."""

    def __init__(self, store_dir: str):
        self.lock_path = os.path.join(store_dir, ".writer.lock")
        self._fd = None

    def __enter__(self):
        try:
            self._fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.write(self._fd, f"pid={os.getpid()} time={time.time()}\n".encode("utf-8"))
            os.close(self._fd)
            self._fd = None
        except FileExistsError:
            raise RuntimeError(f"[SINGLE_WRITER_CONFLICT] Store writer lock active: {self.lock_path}")
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if os.path.exists(self.lock_path):
            os.remove(self.lock_path)


def backup_files(store_dir: str, rel_paths: list, backup_dir: str, indexes_dir: str = None) -> dict:
    os.makedirs(backup_dir, exist_ok=True)
    meta = {"existed": [], "created": [], "indexes": []}
    for rel in rel_paths:
        src = os.path.join(store_dir, rel)
        if os.path.exists(src):
            dst = os.path.join(backup_dir, "store", rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            meta["existed"].append(rel)
        else:
            meta["created"].append(rel)

    if indexes_dir and os.path.isdir(indexes_dir):
        for fp in sorted(glob.glob(os.path.join(indexes_dir, "*.jsonl"))):
            fname = os.path.basename(fp)
            dst = os.path.join(backup_dir, "indexes", fname)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(fp, dst)
            meta["indexes"].append(fname)

    with open(os.path.join(backup_dir, "_backup_meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    return meta


def restore_from_backup(store_dir: str, backup_dir: str, indexes_dir: str = None):
    meta_path = os.path.join(backup_dir, "_backup_meta.json")
    if not os.path.exists(meta_path):
        raise FileNotFoundError(f"Missing backup metadata: {meta_path}")
    with open(meta_path, "r", encoding="utf-8") as f:
        meta = json.load(f)
    for rel in meta.get("created", []):
        target = os.path.join(store_dir, rel)
        if os.path.exists(target):
            os.remove(target)
    for rel in meta.get("existed", []):
        src = os.path.join(backup_dir, "store", rel)
        dst = os.path.join(store_dir, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
    if indexes_dir:
        for fname in meta.get("indexes", []):
            src = os.path.join(backup_dir, "indexes", fname)
            dst = os.path.join(indexes_dir, fname)
            if os.path.exists(src):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
