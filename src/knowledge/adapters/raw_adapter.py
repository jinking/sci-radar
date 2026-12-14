import hashlib
import json
import os
import yaml


PENDING_LAYER3_FIELDS = [
    "acquisition_batch_id",
    "crawler_policy_profile",
    "upstream_dedup_token",
    "raw_asset_storage_uri",
]


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _detect_simulated(pkg: dict) -> bool:
    if pkg.get("is_simulated"):
        return True
    raw_id = str(pkg.get("raw_id") or "")
    if raw_id.startswith("RAW-SIM-") or "_SIM_" in raw_id:
        return True
    title = str((pkg.get("document") or {}).get("title") or "")
    if "[SIMULATED]" in title or "_SIMULATED" in title:
        return True
    return False


def load_raw_package(input_path: str) -> dict:
    """
    K3-01 / K3-F04 RawEvidencePackage Adapter.
    Supports:
      1) JSON RawEvidencePackage file (verifies content_sha256 if declared)
      2) Directory containing content.md + meta.yaml (verifies content_sha256 if declared)
    Never fabricates missing dates or entity attributions.
    """
    if os.path.isdir(input_path):
        content_path = os.path.join(input_path, "content.md")
        meta_path = os.path.join(input_path, "meta.yaml")
        if not os.path.exists(content_path) or not os.path.exists(meta_path):
            raise FileNotFoundError(
                f"[RAW_ADAPTER_ERROR] Directory input must contain content.md and meta.yaml: {input_path}"
            )
        with open(content_path, "r", encoding="utf-8") as f:
            content_text = f.read()
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = yaml.safe_load(f) or {}

        computed_hash = _sha256_text(content_text)
        declared_hash = meta.get("content_sha256")
        if declared_hash and declared_hash != computed_hash:
            raise ValueError(
                f"[RAW_HASH_MISMATCH] content.md sha256 {computed_hash} != meta.yaml {declared_hash}"
            )

        pub_at = meta.get("published_at")
        evt_at = meta.get("event_at")
        det_at = meta.get("detected_at")
        t_prec = meta.get("time_precision") or ("day" if (evt_at or pub_at) else "unknown")

        pkg = {
            "raw_id": meta["raw_id"],
            "raw_version_id": meta.get("raw_version_id", "v1"),
            "content_sha256": declared_hash or computed_hash,
            "resource_identity": meta.get("resource_identity", {"source_url": meta.get("source_url")}),
            "raw_asset_refs": meta.get("raw_asset_refs", []),
            "document": {
                "title": meta.get("title", ""),
                "format": "markdown",
                "content": content_text,
                "locator": meta.get("locator", {"section": "body", "paragraph": "1"}),
            },
            "source_meta": {
                "source_url": meta.get("source_url"),
                "source_type": meta.get("source_type", "institutional_announcement"),
                "source_authority": meta.get("source_authority", "primary"),
                "provenance_group_id": meta.get("provenance_group_id", meta["raw_id"]),
            },
            "content_evidence_type": meta.get("content_evidence_type", "text_markdown"),
            "time_meta": {
                "published_at": pub_at,
                "event_at": evt_at,
                "detected_at": det_at,
                "time_precision": t_prec,
            },
            "identifiers": meta.get("identifiers", {}),
            "entity_mentions": meta.get("entity_mentions", []),
            "study_mentions": meta.get("study_mentions", []),
            "case_mentions": meta.get("case_mentions", []),
            "claims": meta.get("claims", []),
            "event_mentions": meta.get("event_mentions", []),
            "relation_mentions": meta.get("relation_mentions", []),
            "status_changes": meta.get("status_changes", []),
            "merge_proposals": meta.get("merge_proposals", []),
            "provenance_meta": meta.get("provenance_meta", {"adapter": "content_md_meta_yaml_v1"}),
            "version_meta": meta.get("version_meta", {"version": meta.get("raw_version_id", "v1")}),
            "processing_meta": meta.get("processing_meta", {"adapter_mode": "directory_md_yaml"}),
            "quality_flags": meta.get("quality_flags", []),
            "is_simulated": bool(meta.get("is_simulated", False)),
        }
    elif os.path.isfile(input_path):
        with open(input_path, "r", encoding="utf-8") as f:
            pkg = json.load(f) if input_path.endswith(".json") else yaml.safe_load(f)
        if not isinstance(pkg, dict):
            raise ValueError(f"[RAW_ADAPTER_ERROR] Invalid package structure in {input_path}")
        content_text = (pkg.get("document") or {}).get("content", "")
        computed_hash = _sha256_text(content_text)
        declared_hash = pkg.get("content_sha256")
        if declared_hash and declared_hash != computed_hash:
            raise ValueError(
                f"[RAW_HASH_MISMATCH] JSON document.content sha256 {computed_hash} != declared {declared_hash}"
            )
        if not declared_hash:
            pkg["content_sha256"] = computed_hash
    else:
        raise FileNotFoundError(f"[RAW_ADAPTER_ERROR] Input path not found: {input_path}")

    for req in ("raw_id", "raw_version_id", "source_meta", "time_meta", "document"):
        if req not in pkg or pkg[req] is None:
            raise ValueError(f"[RAW_CONTRACT_VIOLATION] Missing required RawEvidencePackage field: {req}")

    pkg["is_simulated"] = _detect_simulated(pkg)

    # Explicitly track unconfirmed Layer 3 fields
    missing_l3 = [fld for fld in PENDING_LAYER3_FIELDS if fld not in pkg]
    pkg["layer3_adaptation_gaps"] = {
        "status": "pending_layer3_interface_confirmation",
        "unconfirmed_fields": missing_l3,
        "note": "未确认字段已显式记录为待适配接口，不宣称已完成 Layer 3 生产系统对接。",
    }
    return pkg
