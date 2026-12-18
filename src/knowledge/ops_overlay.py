"""Apply a verified development overlay to a separately restored baseline."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import zipfile
import yaml

ROOT = Path(__file__).resolve().parents[2]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    return sha(path.read_bytes()) if path.exists() else None


def store_digest(store):
    h = hashlib.sha256()
    for p in sorted(store.rglob("*.yaml"), key=lambda p: p.relative_to(store).as_posix()):
        rel = p.relative_to(store).as_posix()
        if rel != "manifest.yaml":
            h.update(rel.encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def safe_path(path):
    path = Path(os.path.abspath(path))
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("[OVERLAY_SYMLINK] symlink path")
    return path


def relative_name(name):
    parts = name.split("/")
    if (parts[0] not in ("src", "tests") or len(parts) < 2 or "\\" in name
            or any(p in ("", ".", "..", ".git") for p in parts)):
        raise ValueError("[OVERLAY_PATH] " + name)
    return name


def baseline_path(path):
    p = safe_path(path)
    if (p.name != "baseline" or p.is_relative_to(ROOT) or ROOT.is_relative_to(p)
            or not p.is_dir() or not (p.parent / "logs/01-preflight.json").is_file()):
        raise ValueError("[OVERLAY_DIRECTORY] use a separately restored baseline")
    return p


def protected_state(base, lock):
    m = base / "store/manifest.yaml"
    if not m.is_file():
        raise ValueError("[MANIFEST_MISSING] store/manifest.yaml")
    raw = m.read_bytes()
    meta = yaml.safe_load(raw)
    if meta.get("manifest_id") != lock["manifest_id"]:
        raise ValueError("[MANIFEST_ID] mismatch")
    if sha(raw) != lock["manifest_sha256"]:
        raise ValueError("[MANIFEST_HASH] mismatch")
    if meta.get("store_environment") != lock["store_environment"]:
        raise ValueError("[STORE_ENVIRONMENT] mismatch")
    if store_digest(base / "store") != lock["store_digest"] or meta.get("store_digest") != lock["store_digest"]:
        raise ValueError("[STORE_DIGEST] mismatch")


def archive_bytes(lock):
    buf = io.BytesIO()
    for i, (name, expected) in enumerate(sorted(lock["parts"].items())):
        if name != f"part-{i:02d}":
            raise ValueError("[ARCHIVE_PART] invalid name")
        part = safe_path(ROOT / "production" / name).read_bytes()
        if sha(part) != expected:
            raise ValueError("[ARCHIVE_PART] " + name)
        buf.write(part)
    data = buf.getvalue()
    if sha(data) != lock["archive_sha256"] or len(data) != lock["archive_size_bytes"]:
        raise ValueError("[ARCHIVE_HASH] mismatch")
    return data


def inventory(base, allowed):
    result = {}
    for p in base.rglob("*"):
        if p.is_symlink():
            raise ValueError("[OVERLAY_SYMLINK] " + str(p))
        if p.is_file():
            rel = p.relative_to(base).as_posix()
            if rel not in allowed:
                result[rel] = file_sha(p)
    return result


def _replace(src, dst):
    os.replace(src, dst)


def journal_path(base):
    return base.parent / ".baseline-development-overlay-journal"


def recover(base):
    base = baseline_path(base)
    journal = safe_path(journal_path(base))
    state = json.loads((journal / "state.json").read_bytes())
    if state["baseline"] != str(base):
        raise ValueError("[OVERLAY_RECOVERY] wrong baseline")
    declared = json.loads((ROOT / "development-overlay.json").read_bytes())["files"]
    for name, row in state["files"].items():
        expected = declared.get(name)
        if not expected or (row["original"], row["development"]) != (expected["original_sha256"], expected["development_sha256"]):
            raise ValueError("[OVERLAY_RECOVERY_SCOPE] " + name)
        safe_path(journal / "backup" / name)
        dst = safe_path(base / relative_name(name))
        if file_sha(dst) not in (row["original"], row["development"]):
            raise ValueError("[OVERLAY_RECOVERY_CONFLICT] " + name)
        if row["original"] is not None and file_sha(journal / "backup" / name) != row["original"]:
            raise ValueError("[OVERLAY_RECOVERY_BACKUP] " + name)
    for name, row in state["files"].items():
        dst = base / name
        if row["original"] is None:
            dst.unlink(missing_ok=True)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".overlay-recovery")
            shutil.copy2(journal / "backup" / name, tmp)
            os.replace(tmp, dst)
    for name in sorted(state.get("new_directories", []), key=lambda x: len(Path(x).parts), reverse=True):
        p = safe_path(base / name)
        if p.is_relative_to(base) and p != base and p.is_dir() and not any(p.iterdir()):
            p.rmdir()
    shutil.rmtree(journal)


def apply_overlay(base):
    base = baseline_path(base)
    journal = safe_path(journal_path(base))
    if journal.exists():
        raise ValueError("[OVERLAY_RECOVERY_REQUIRED] run --recover")
    lock = json.loads((ROOT / "production-lock.json").read_bytes())
    overlay = json.loads((ROOT / "development-overlay.json").read_bytes())
    if (overlay.get("base_archive_sha256") != lock["archive_sha256"]
            or overlay.get("store_digest") != lock["store_digest"]):
        raise ValueError("[OVERLAY_BASE] lock mismatch")
    # All preflight checks run before journal creation or target writes.
    protected_state(base, lock)
    files = overlay["files"]
    if not files:
        raise ValueError("[OVERLAY_EMPTY] no files")
    todo = {}
    with zipfile.ZipFile(io.BytesIO(archive_bytes(lock))) as archive:
        manifest = archive.read("baseline/store/manifest.yaml")
        if sha(manifest) != lock["manifest_sha256"]:
            raise ValueError("[ARCHIVE_MANIFEST] mismatch")
        for name, hashes in files.items():
            relative_name(name)
            src, dst = safe_path(ROOT / name), safe_path(base / name)
            try:
                original = sha(archive.read("baseline/" + name))
            except KeyError:
                original = None
            if original != hashes["original_sha256"] or file_sha(dst) != original:
                raise ValueError("[OVERLAY_ORIGINAL_HASH] " + name)
            if not src.is_file() or file_sha(src) != hashes["development_sha256"]:
                raise ValueError("[OVERLAY_DEVELOPMENT_HASH] " + name)
            todo[name] = {"original": original, "development": hashes["development_sha256"]}
    before = inventory(base, set(todo))
    # The journal is outside the baseline and contains enough data for recovery
    # after an interrupted process. Publish it before replacing any target.
    stage = Path(tempfile.mkdtemp(prefix=".overlay-stage-", dir=base.parent))
    new_dirs = set()
    try:
        for name, row in todo.items():
            dst = base / name
            for p in dst.parents:
                if p == base:
                    break
                if not p.exists():
                    new_dirs.add(p.relative_to(base).as_posix())
            backup = stage / "backup" / name
            if row["original"] is not None:
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst, backup)
            prepared = stage / "prepared" / name
            prepared.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, prepared)
        state = {"baseline": str(base), "files": todo, "new_directories": sorted(new_dirs)}
        (stage / "state.json").write_text(json.dumps(state))
        os.replace(stage, journal)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    try:
        for name in todo:
            dst = safe_path(base / name)
            dst.parent.mkdir(parents=True, exist_ok=True)
            _replace(journal / "prepared" / name, dst)
        protected_state(base, lock)
        if any(file_sha(base / name) != row["development"] for name, row in todo.items()):
            raise ValueError("[OVERLAY_POST_HASH] target mismatch")
        if inventory(base, set(todo)) != before:
            raise ValueError("[OVERLAY_SCOPE] unauthorized file change")
    except BaseException:
        recover(base)
        raise
    shutil.rmtree(journal)
    return len(todo)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--recover", action="store_true")
    args = parser.parse_args()
    try:
        if args.recover:
            recover(args.baseline)
            print("Development overlay recovered.")
        else:
            count = apply_overlay(args.baseline)
            print(f"Development overlay applied to isolated baseline. Store unchanged. Files: {count}")
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
