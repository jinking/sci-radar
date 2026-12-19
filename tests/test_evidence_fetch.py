import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("evidence_fetch", Path(__file__).resolve().parents[1] / "tools/evidence_fetch.py")
fetcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fetcher)


class EvidenceFetchTests(unittest.TestCase):
    def test_rejects_unapproved_hosts_and_credentials(self):
        for url in ("http://clinicaltrials.gov/", "https://clinicaltrials.gov.evil.test/",
                    "https://user@clinicaltrials.gov/", "https://127.0.0.1/"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                fetcher.validate_url(url)

    def test_valid_source(self):
        fetcher.validate_url("https://clinicaltrials.gov/api/v2/studies/NCT00000001")

    def test_valid_cache_is_reused(self):
        url = "https://clinicaltrials.gov/api/v2/studies/NCT00000001"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            data = b"source"
            h = fetcher.sha(data)
            (root / h).write_bytes(data)
            (root / (fetcher.sha(url.encode()) + ".json")).write_text(json.dumps({"url": url, "sha256": h}))
            self.assertEqual(fetcher.fetch(url, root)["sha256"], h)


if __name__ == "__main__":
    unittest.main()
