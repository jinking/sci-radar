"""Restore a pinned read-only projection archive into a new directory."""
import argparse
import hashlib
import os
import stat
import tempfile
import zipfile
from pathlib import Path
from projection_query import load_manifest

MAX_BYTES = 100_000_000
MAX_FILES = 10000


def restore(archive, archive_sha256, manifest_sha256, output):
    archive, output = Path(archive), Path(output).absolute()
    if output.exists() or output.is_symlink() or any(p.is_symlink() for p in output.parents):
        raise ValueError("output must be a new non-symlink directory")
    if hashlib.sha256(archive.read_bytes()).hexdigest() != archive_sha256:
        raise ValueError("archive hash mismatch")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / "stage"
        stage.mkdir()
        with zipfile.ZipFile(archive) as z:
            infos = z.infolist()
            if len(infos) > MAX_FILES or sum(i.file_size for i in infos) > MAX_BYTES:
                raise ValueError("archive exceeds limits")
            seen = set()
            for info in infos:
                name = info.filename
                p = Path(name)
                if (not name.startswith("knowledge/") or "\\" in name or p.is_absolute()
                        or ".." in p.parts or p.as_posix() != name or info.is_dir()
                        or stat.S_ISLNK(info.external_attr >> 16) or name.casefold() in seen):
                    raise ValueError("unsafe archive member")
                seen.add(name.casefold())
                dest = stage / p
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(z.read(info))
        load_manifest(stage / "knowledge", manifest_sha256)
        os.rename(stage, output)
    return output / "knowledge"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--archive", required=True)
    p.add_argument("--archive-sha256", required=True)
    p.add_argument("--manifest-sha256", required=True)
    p.add_argument("--output", required=True)
    a = p.parse_args()
    print(restore(a.archive, a.archive_sha256, a.manifest_sha256, a.output))


if __name__ == "__main__":
    main()
