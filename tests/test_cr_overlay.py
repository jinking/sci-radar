"""Exercise the overlay with a synthetic, disposable release."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import yaml
import knowledge.ops_overlay as overlay


def sha(b):
    return hashlib.sha256(b).hexdigest()


class OverlayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.repo = root / "repo"
        self.base = root / "restored/baseline"
        (self.base / "store").mkdir(parents=True)
        (self.base.parent / "logs").mkdir()
        (self.base.parent / "logs/01-preflight.json").write_text("{}")
        (self.repo / "production").mkdir(parents=True)
        self.name = "src/example.py"
        self.name2 = "tests/test_example.py"
        (self.base / "src").mkdir()
        (self.repo / "src").mkdir()
        (self.repo / "tests").mkdir()
        (self.base / self.name).write_bytes(b"old")
        (self.repo / self.name).write_bytes(b"new")
        (self.repo / self.name2).write_bytes(b"new test")
        (self.base / "store/item.yaml").write_text("value: 1\n")
        sd = overlay.store_digest(self.base / "store")
        manifest = yaml.safe_dump(dict(manifest_id="MAN-TEST", store_environment="production",
                                       store_digest=sd)).encode()
        (self.base / "store/manifest.yaml").write_bytes(manifest)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("baseline/store/manifest.yaml", manifest)
            z.writestr("baseline/" + self.name, b"old")
        archive = buf.getvalue()
        (self.repo / "production/part-00").write_bytes(archive)
        self.lock = dict(manifest_id="MAN-TEST", manifest_sha256=sha(manifest), store_digest=sd,
                         store_environment="production", archive_sha256=sha(archive),
                         archive_size_bytes=len(archive), parts={"part-00": sha(archive)})
        self.files = {self.name: dict(original_sha256=sha(b"old"), development_sha256=sha(b"new")),
                      self.name2: dict(original_sha256=None, development_sha256=sha(b"new test"))}
        self.write_lock()
        self.write_overlay()
        self.root_patch = patch.object(overlay, "ROOT", self.repo)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)

    def write_lock(self):
        (self.repo / "production-lock.json").write_text(json.dumps(self.lock))

    def write_overlay(self):
        (self.repo / "development-overlay.json").write_text(json.dumps(dict(
            base_archive_sha256=self.lock["archive_sha256"], store_digest=self.lock["store_digest"],
            files=self.files)))

    def assert_rejected(self, code):
        before = overlay.inventory(self.base, set())
        with self.assertRaisesRegex(ValueError, code):
            overlay.apply_overlay(self.base)
        self.assertEqual(before, overlay.inventory(self.base, set()))

    def test_valid(self):
        self.assertEqual(overlay.apply_overlay(self.base), 2)
        self.assertEqual((self.base / self.name).read_bytes(), b"new")
        self.assertEqual((self.base / self.name2).read_bytes(), b"new test")

    def test_manifest_id(self):
        p = self.base / "store/manifest.yaml"
        p.write_text(p.read_text().replace("MAN-TEST", "MAN-OTHER"))
        self.assert_rejected("MANIFEST_ID")

    def test_manifest_content(self):
        p = self.base / "store/manifest.yaml"
        p.write_text(p.read_text() + "# changed\n")
        self.assert_rejected("MANIFEST_HASH")

    def test_environment(self):
        p = self.base / "store/manifest.yaml"
        p.write_text(p.read_text().replace("production", "sandbox"))
        self.assert_rejected("MANIFEST_HASH|STORE_ENVIRONMENT")

    def test_store(self):
        (self.base / "store/item.yaml").write_text("value: 2\n")
        self.assert_rejected("STORE_DIGEST")

    def test_missing_manifest(self):
        (self.base / "store/manifest.yaml").unlink()
        self.assert_rejected("MANIFEST_MISSING")

    def test_archive_hash(self):
        (self.repo / "production/part-00").write_bytes(b"bad")
        self.assert_rejected("ARCHIVE_PART")

    def test_original_hash(self):
        self.files[self.name]["original_sha256"] = sha(b"wrong")
        self.write_overlay()
        self.assert_rejected("OVERLAY_ORIGINAL_HASH")

    def test_development_hash(self):
        self.files[self.name]["development_sha256"] = sha(b"wrong")
        self.write_overlay()
        self.assert_rejected("OVERLAY_DEVELOPMENT_HASH")

    def test_development_tampering(self):
        (self.repo / self.name).write_bytes(b"tampered")
        self.assert_rejected("OVERLAY_DEVELOPMENT_HASH")

    def test_target_changed(self):
        (self.base / self.name).write_bytes(b"other")
        self.assert_rejected("OVERLAY_ORIGINAL_HASH")

    def test_invalid_directory(self):
        with self.assertRaisesRegex(ValueError, "OVERLAY_DIRECTORY"):
            overlay.apply_overlay(self.repo)

    def test_path_traversal(self):
        self.files["src/../escape"] = self.files[self.name]
        self.write_overlay()
        self.assert_rejected("OVERLAY_PATH")

    def test_symlink_target(self):
        p = self.base / self.name
        p.unlink()
        p.symlink_to(self.repo / self.name)
        with self.assertRaisesRegex(ValueError, "OVERLAY_SYMLINK"):
            overlay.apply_overlay(self.base)
        self.assertEqual((self.repo / self.name).read_bytes(), b"new")

    def test_failure_recovery_and_retry(self):
        before = overlay.inventory(self.base, set())
        original = overlay._replace
        calls = []
        def fail_second(src, dst):
            calls.append(dst)
            if len(calls) == 2:
                raise OSError("injected")
            original(src, dst)
        with patch.object(overlay, "_replace", side_effect=fail_second):
            with self.assertRaisesRegex(OSError, "injected"):
                overlay.apply_overlay(self.base)
        self.assertEqual(before, overlay.inventory(self.base, set()))
        self.assertFalse(overlay.journal_path(self.base).exists())
        self.assertEqual(overlay.apply_overlay(self.base), 2)
