"""Verify exact-source corrections against independent anchors and local bytes.
The operator pins the optional bundle manifest with
SCI_RADAR_EVIDENCE_BUNDLE_SHA256. A ChangeSet cannot supply the pin.
"""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from urllib.parse import urlparse, parse_qs
from html.parser import HTMLParser
import xml.etree.ElementTree as ET
import yaml

from knowledge.store.manifest_manager import compute_store_digest

HEX = re.compile(r"[0-9a-f]{64}")
ANCHOR_FIELDS = ("evidence_id", "raw_id", "raw_version_id", "source_url",
                 "source_sha256", "source_snapshot_path", "raw_availability", "access_status")


def fail(code, detail):
    raise ValueError(f"[{code}] {detail}")


def read_snapshot(base_dir, relative):
    """Read a regular file under snapshots without following symlinks."""
    if (not isinstance(relative, str) or "\\" in relative
            or PurePosixPath(relative).is_absolute()
            or any(p in ("", ".", "..") for p in relative.split("/"))
            or not relative.startswith("snapshots/")):
        fail("EVIDENCE_PATH", str(relative))
    flags = os.O_RDONLY | os.O_NOFOLLOW
    fd = None
    try:
        fd = os.open(base_dir, flags | os.O_DIRECTORY)
        parts = relative.split("/")
        for part in parts[:-1]:
            nxt = os.open(part, flags | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = nxt
        file_fd = os.open(parts[-1], flags, dir_fd=fd)
        with os.fdopen(file_fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                fail("EVIDENCE_PATH", relative)
            return f.read()
    except OSError as exc:
        fail("EVIDENCE_SNAPSHOT_UNAVAILABLE", f"{relative}: {exc.strerror}")
    finally:
        if fd is not None:
            os.close(fd)


def evidence_availability(ev):
    if ev.get("raw_availability") == "inaccessible":
        return "restricted"
    if ev.get("raw_availability") != "available":
        return "unavailable"
    if ev.get("access_status") == "local_raw_snapshot":
        return "local"
    return "remote" if ev.get("source_url") else "unavailable"


def load_bundle(base_dir, pin=None):
    pin = pin if pin is not None else os.environ.get("SCI_RADAR_EVIDENCE_BUNDLE_SHA256")
    if not pin:
        return {"entries": {}, "transactions": {}}
    if not HEX.fullmatch(pin):
        fail("EVIDENCE_BUNDLE_PIN", "invalid operator pin")
    path = Path(base_dir) / "evidence-bundle" / "manifest.json"
    if path.is_symlink() or path.parent.is_symlink():
        fail("EVIDENCE_BUNDLE_PATH", "symlink")
    try:
        data = path.read_bytes()
    except OSError:
        fail("EVIDENCE_BUNDLE_MISSING", str(path))
    if hashlib.sha256(data).hexdigest() != pin:
        fail("EVIDENCE_BUNDLE_HASH", "manifest does not match operator pin")
    try:
        bundle = json.loads(data)
        if (bundle.get("schema_version") != 1 or not isinstance(bundle["entries"], dict)
                or not isinstance(bundle.get("transactions", {}), dict)):
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        fail("EVIDENCE_BUNDLE_SCHEMA", "invalid manifest")
    return bundle


class _RegistryText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        if data.strip():
            self.parts.append(data.strip())


def registry_text(data):
    parser = _RegistryText()
    parser.feed(data.decode("utf-8-sig"))
    return " ".join(parser.parts)


def check_source_identity(url, data):
    """Check machine-readable registry and PubMed identities when applicable."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host in ("clinicaltrials.gov", "www.clinicaltrials.gov"):
        match = re.search(r"/(NCT\d{8})(?:/|$)", parsed.path, re.I)
        try:
            actual = json.loads(data)["protocolSection"]["identificationModule"]["nctId"]
        except (ValueError, KeyError, TypeError):
            fail("EVIDENCE_SOURCE_IDENTITY", "missing registry identity")
        if not match or actual.upper() != match.group(1).upper():
            fail("EVIDENCE_SOURCE_IDENTITY", url)
    elif host == "api.biorxiv.org":
        match = re.search(r"/details/medrxiv/(10\.1101/[0-9.]+)(?:/|$)", parsed.path, re.I)
        try:
            records = json.loads(data)["collection"]
            valid = bool(records) and all(str(r.get("doi", "")).lower() == match.group(1).lower()
                                          and str(r.get("version", "")).isdigit() for r in records)
        except (ValueError, KeyError, TypeError, AttributeError):
            valid = False
        if not match or not valid:
            fail("EVIDENCE_SOURCE_IDENTITY", "medRxiv DOI or version mismatch")
    elif host == "trialsearch.who.int":
        ids = parse_qs(parsed.query).get("TrialID", [])
        actual = re.search(r"\bMain ID:\s*(ChiCTR[0-9]+)\b", registry_text(data))
        if len(ids) != 1 or not actual or actual.group(1) != ids[0]:
            fail("EVIDENCE_SOURCE_IDENTITY", "WHO registry identity mismatch")
    elif host == "pubmed.ncbi.nlm.nih.gov":
        match = re.search(r"/(\d+)(?:/|$)", parsed.path)
        try:
            doc = ET.fromstring(data)
            actual = doc.findtext(".//MedlineCitation/PMID") or doc.findtext(".//PMID")
        except ET.ParseError:
            fail("EVIDENCE_SOURCE_IDENTITY", "expected PubMed XML")
        if not match or actual != match.group(1):
            fail("EVIDENCE_SOURCE_IDENTITY", "PubMed identity mismatch")


def verify_local_evidence(base_dir, ev, anchor, raw_ref, transactions):
    if evidence_availability(ev) != "local":
        fail("EVIDENCE_LOCAL_REQUIRED", f"{ev.get('evidence_id')}: {evidence_availability(ev)}")
    if not anchor:
        fail("EVIDENCE_ANCHOR_MISSING", str(ev.get("evidence_id")))
    if not isinstance(ev.get("source_sha256"), str) or not HEX.fullmatch(ev["source_sha256"]):
        fail("EVIDENCE_HASH_REQUIRED", str(ev.get("evidence_id")))
    for field in ANCHOR_FIELDS:
        if not ev.get(field) or ev[field] != anchor.get(field):
            fail("EVIDENCE_ANCHOR_MISMATCH", f"{ev.get('evidence_id')}: {field}")
    expected = ev["source_sha256"]
    if not isinstance(expected, str) or not HEX.fullmatch(expected):
        fail("EVIDENCE_HASH_REQUIRED", str(ev.get("evidence_id")))
    data = read_snapshot(base_dir, ev["source_snapshot_path"])
    if hashlib.sha256(data).hexdigest() != expected:
        fail("EVIDENCE_HASH_MISMATCH", str(ev.get("evidence_id")))
    check_source_identity(ev["source_url"], data)
    direct = (raw_ref.get("raw_id") == ev["raw_id"]
              and raw_ref.get("raw_version_id") == ev["raw_version_id"]
              and raw_ref.get("content_sha256") == expected)
    if not direct:
        transaction = transactions.get(raw_ref.get("raw_id"), {})
        if (transaction.get("raw_version_id") != raw_ref.get("raw_version_id")
                or transaction.get("content_sha256") != raw_ref.get("content_sha256")
                or ev["evidence_id"] not in transaction.get("evidence_ids", [])):
            fail("EVIDENCE_RAW_REF_MISMATCH", str(ev["evidence_id"]))


def check_fix03_transaction_scope(cs):
    """Constrain the two reviewed transactions to their declared operations."""
    contracts = {
        "RUN-FIX03-BSI-PLAN-V2": ("EVID-FIX03-CHICTR", "FACT-BSI-POC-PLANNED",
                                  "STD-CHICTR2500095359", "correct_bsi_registered_plan_v2"),
        "RUN-FIX03-NEO-EXP-PENDING-V2": ("EVID-FIX03-MEDRXIV", "FACT-NEO-EXP-PLANNED",
                                         "STD-NCT05920174", "retire_unproven_plan_v2"),
    }
    contract = contracts.get(cs.get("run_id"))
    if not contract:
        return
    eid, fid, sid, mode = contract
    ops = cs.get("operations") or []
    if len(ops) != 2 or cs.get("affected_study_ids") != [sid] or cs.get("affected_entity_ids") or cs.get("affected_case_ids"):
        fail("CORRECTION_SCOPE", "unexpected operations or affected objects")
    expected = {("Evidence", "insert", eid), ("Fact", "revise", fid)}
    actual = set()
    for op in ops:
        if set(op) != {"model", "operation", "target_id", "payload"} or not isinstance(op["payload"], dict):
            fail("CORRECTION_SCOPE", "unexpected operation fields")
        actual.add((op["model"], op["operation"], op["target_id"]))
        if op["model"] == "Evidence":
            fields = {"evidence_id", "raw_id", "raw_version_id", "source_sha256", "source_url",
                      "source_snapshot_path", "raw_availability", "access_status", "source_type",
                      "source_authority", "content_evidence_type", "source_date", "verified_at",
                      "locator", "excerpt", "provenance_group_id"}
            metadata = {
                "EVID-FIX03-CHICTR": ("registry_mirror", "WHO ICTRP", "official_registry_page", "2025-01-13"),
                "EVID-FIX03-MEDRXIV": ("preprint", "medRxiv via bioRxiv API", "preprint_version_metadata", "2026-10-30"),
            }[eid]
            ev = op["payload"]
            if (set(ev) != fields or ev.get("evidence_id") != eid
                    or tuple(ev.get(k) for k in ("source_type", "source_authority", "content_evidence_type", "source_date")) != metadata
                    or ev.get("verified_at") != "2026-12-19"):
                fail("CORRECTION_SCOPE", "unexpected evidence metadata")
        if op["model"] == "Fact" and (op["payload"].get("revision_mode") != mode
                                     or op["payload"].get("evidence_id") != eid):
            fail("CORRECTION_SCOPE", "unexpected revision")
    if actual != expected:
        fail("CORRECTION_SCOPE", "unexpected target")


def verify_correction_evidence(base_dir, cs):
    """Verify exact-source operations at transaction boundaries."""
    check_fix03_transaction_scope(cs)
    refs = set()
    for op in cs.get("operations", []):
        kind = op.get("operation", "")
        payload = op.get("payload") or {}
        regulatory = op.get("model") == "Event" and kind == "insert" and bool(payload.get("regulatory_decision"))
        if regulatory:
            ids = payload.get("evidence_ids") or []
            if not ids:
                fail("EVIDENCE_REQUIRED", "regulatory decision")
            refs.update(ids)
        exact = (kind.startswith("correct_") or kind in ("quarantine_identity", "link_m003_stimo_lineage")
                 or (kind == "revise" and payload.get("revision_mode") in ("retire_unproven_plan", "retire_unproven_plan_v2", "correct_bsi_registered_plan_v2")))
        if exact:
            ids = list(op.get("evidence_ids") or [])
            if payload.get("evidence_id"):
                ids.append(payload["evidence_id"])
            if not ids:
                fail("EVIDENCE_REQUIRED", f"{kind}: {op.get('target_id')}")
            refs.update(ids)
    if not refs:
        return
    bundle = load_bundle(base_dir)
    inserted = {}
    for op in cs.get("operations", []):
        if op.get("model") == "Evidence" and op.get("operation") == "insert":
            eid = op.get("target_id")
            if eid in inserted:
                fail("EVIDENCE_DUPLICATE", str(eid))
            inserted[eid] = dict(op.get("payload") or {}, evidence_id=eid)
    store = Path(base_dir) / "store"
    store_verified = False
    for eid in sorted(refs):
        if not isinstance(eid, str) or not re.fullmatch(r"EVID-[A-Z0-9-]+", eid):
            fail("EVIDENCE_ID", str(eid))
        path = store / "evidence" / (eid + ".yaml")
        stored = yaml.safe_load(path.read_bytes()) if path.is_file() else None
        if stored and eid in inserted and any(stored.get(k) != inserted[eid].get(k) for k in ANCHOR_FIELDS):
            fail("EVIDENCE_ID_COLLISION", eid)
        ev = inserted.get(eid) or stored
        if not ev:
            fail("EVIDENCE_MISSING", eid)
        anchor = bundle["entries"].get(eid)
        if anchor is None and stored and eid not in inserted:
            if not store_verified:
                manifest = yaml.safe_load((store / "manifest.yaml").read_bytes())
                if compute_store_digest(str(store)) != manifest.get("store_digest"):
                    fail("EVIDENCE_STORE_DIGEST", "Store integrity failed")
                store_verified = True
            anchor = stored
        verify_local_evidence(base_dir, ev, anchor, cs.get("raw_ref") or {}, bundle.get("transactions", {}))

    for op in cs.get("operations", []):
        payload = op.get("payload") or {}
        if op.get("operation") != "revise" or payload.get("revision_mode") != "correct_bsi_registered_plan_v2":
            continue
        eid = payload.get("evidence_id")
        ev = inserted.get(eid) or {}
        if not (eid == "EVID-FIX03-CHICTR"
                and ev.get("source_url") == "https://trialsearch.who.int/Trial2.aspx?TrialID=ChiCTR2500095359"
                and ev.get("source_sha256") == "bba2c45acfd9b723d2b802496aaf64aa34fa9916c185213b9d0405ab949272fb"
                and type(payload.get("value")) is int and payload["value"] == 3):
            fail("FIX03_SOURCE_SCOPE", "unexpected source or value")
        content = registry_text(read_snapshot(base_dir, ev["source_snapshot_path"]))
        if not (re.search(r"\bStudy design:\s*Single arm\b", content)
                and re.search(r"\bTarget sample size:\s*Experimental group:\s*3\s*;", content)):
            fail("FIX03_SOURCE_CONTENT", "single-arm target count not found")
