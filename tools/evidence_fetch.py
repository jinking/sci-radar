"""Fetch explicitly listed public evidence into a private, resumable cache."""
import argparse
import hashlib
import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

HOSTS = frozenset({"clinicaltrials.gov", "www.frontiersin.org", "www.mdpi.com",
                   "www.nature.com", "pmc.ncbi.nlm.nih.gov", "pubmed.ncbi.nlm.nih.gov",
                   "www.ebi.ac.uk", "jrct.mhlw.go.jp", "center6.umin.ac.jp",
                   "trialsearch.who.int", "www.nmpa.gov.cn", "www.nejm.org"})
LIMIT = 12_000_000


def validate_url(url):
    p = urlsplit(url)
    if p.scheme != "https" or p.hostname not in HOSTS or p.netloc != p.hostname or p.fragment:
        raise ValueError("URL must use an approved HTTPS source")


class Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fetch(url, cache, refresh=False, attempts=3):
    validate_url(url)
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    index = cache / (sha(url.encode()) + ".json")
    if index.exists() and not refresh:
        record = json.loads(index.read_text())
        h = record.get("sha256", "")
        if record.get("url") == url and len(h) == 64 and all(c in "0123456789abcdef" for c in h):
            raw = cache / h
            if raw.is_file() and sha(raw.read_bytes()) == h:
                return record
    opener = urllib.request.build_opener(Redirects())
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "SCI-Radar-EvidenceReview/1.0"})
            with opener.open(req, timeout=20) as response:
                data = response.read(LIMIT + 1)
                final_url = response.url
                validate_url(final_url)
                content_type = response.headers.get("Content-Type")
            if not data or len(data) > LIMIT:
                raise ValueError("empty or oversized source")
            if any(token in data[:4000].lower() for token in (b"recaptcha", b"checking your browser", b"access denied")):
                raise ValueError("source access challenge")
            h = sha(data)
            (cache / h).write_bytes(data)
            record = {"url": url, "final_url": final_url, "sha256": h, "bytes": len(data),
                      "content_type": content_type, "retrieved_at": datetime.now(timezone.utc).isoformat()}
            index.write_text(json.dumps(record, ensure_ascii=False, indent=2))
            return record
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt + 1 == attempts:
                raise
        except urllib.error.URLError:
            if attempt + 1 == attempts:
                raise
        time.sleep(min(2 ** attempt, 8))
    raise RuntimeError("no attempts")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--urls", required=True, help="JSON array of explicitly approved public URLs")
    p.add_argument("--private-cache", required=True, help="Directory outside the repository")
    p.add_argument("--refresh", action="store_true")
    args = p.parse_args()
    results = []
    for url in json.loads(Path(args.urls).read_text()):
        try:
            results.append(fetch(url, args.private_cache, args.refresh))
        except (ValueError, OSError, urllib.error.URLError) as exc:
            results.append({"url": url, "error": str(exc)})
        time.sleep(0.5)
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
