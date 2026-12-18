import tempfile
import unittest
from pathlib import Path
import yaml

from knowledge.compiler.orchestrator import _validate_incremental_changeset

class TestR01ManifestGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.run = self.base / "runs" / "RUN-FIXTURE"
        self.run.mkdir(parents=True)
        self.head = {"manifest_id": "MAN-HEAD"}
    def tearDown(self):
        self.tmp.cleanup()
    def write(self, status, manifest):
        (self.run/"changeset.yaml").write_text(yaml.safe_dump(
            {"status":status,"committed_manifest_id":manifest}),encoding="utf-8")
    def test_reject_unknown_manifest(self):
        self.write("COMMITTED","MAN-UNKNOWN")
        with self.assertRaisesRegex(RuntimeError,"MANIFEST_LINK_INVALID"):
            _validate_incremental_changeset(str(self.base),"RUN-FIXTURE",self.head)
    def test_reject_uncommitted(self):
        self.write("PROPOSED","MAN-HEAD")
        with self.assertRaisesRegex(RuntimeError,"INVALID_CHANGESET_STATUS"):
            _validate_incremental_changeset(str(self.base),"RUN-FIXTURE",self.head)
    def test_accept_linked_head(self):
        self.write("COMMITTED","MAN-HEAD")
        result=_validate_incremental_changeset(str(self.base),"RUN-FIXTURE",self.head)
        self.assertEqual(result["committed_manifest_id"],"MAN-HEAD")

if __name__=="__main__": unittest.main()
