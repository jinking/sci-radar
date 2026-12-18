"""Restore the approved archive without network access. Python 3.11+."""
import argparse, hashlib, json, subprocess, sys, tempfile
from pathlib import Path
root = Path(__file__).resolve().parents[1]

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=root.parent / (root.name + '-production'))
    parser.add_argument("--development-overlay", action="store_true")
    args = parser.parse_args()
    out = args.output.absolute()
    if any(p.is_symlink() for p in (out, *out.parents)):
        raise SystemExit("[RESTORE_PATH] symlink output is not allowed")
    lock = json.loads((root / 'production-lock.json').read_bytes())
    with tempfile.TemporaryDirectory() as temp:
        archive = Path(temp) / 'release.zip'
        with archive.open('xb') as dest:
            for i, (name, expected) in enumerate(sorted(lock['parts'].items())):
                part = root / 'production' / name
                if name != f'part-{i:02d}' or part.is_symlink():
                    raise SystemExit('Invalid production part')
                data = part.read_bytes()
                if hashlib.sha256(data).hexdigest() != expected:
                    raise SystemExit('Production part hash mismatch: ' + name)
                dest.write(data)
        subprocess.run([sys.executable, '-B', str(root / 'tools/restore_production.py'),
                        str(archive), '--output', str(out)] +
                       (['--development-overlay'] if args.development_overlay else []), check=True)
    print('Verified production directory:', out / 'baseline')

if __name__ == '__main__':
    main()
