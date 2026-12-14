import glob
import hashlib
import os
import sys
import yaml

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from knowledge.indexes.builder import project_case_clinical_fields, project_study_sample_size


def sha256_file(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def run_idempotent_import(base_dir: str) -> dict:
    """Deterministically synchronize pilot Entity records from V2.1 baseline and project Study/Case clinical facts from Facts."""
    with open(os.path.join(base_dir, "baseline/v2.1/baseline_44_manifest.yaml"), "r", encoding="utf-8") as f:
        baseline = yaml.safe_load(f)
    with open(os.path.join(base_dir, "imports/import_manifest.yaml"), "r", encoding="utf-8") as f:
        imp_manifest = yaml.safe_load(f)

    seen_eids = set()
    pilot_doc_map = {}
    for d in imp_manifest.get("pilot_documents", []):
        eid = d["entity_id"]
        if eid in seen_eids:
            raise ValueError(f"[DUPLICATE_IMPORT] Duplicate pilot_document entity_id: {eid}")
        seen_eids.add(eid)
        pilot_doc_map[eid] = d

    type_map = {"企业": "company", "医院": "hospital", "重点研究团队": "research_team"}

    for ent in baseline["entities"]:
        eid = ent["entity_id"]
        if eid not in pilot_doc_map:
            continue
        doc = pilot_doc_map[eid]
        ent_path = os.path.join(base_dir, f"store/entities/{eid}.yaml")
        with open(ent_path, "r", encoding="utf-8") as f:
            existing = yaml.safe_load(f)
        aliases = [a.strip() for a in ent["aliases"].split("、") if a.strip() and a.strip() != "无"]
        updated = {
            "entity_id": eid,
            "entity_type": type_map[ent["entity_type_zh"]],
            "canonical_name_zh": ent["canonical_name_zh"],
            "canonical_name_en": ent["canonical_name_en"],
            "aliases": aliases,
            "external_ids": existing.get("external_ids"),
            "country_region": ent["country_region"],
            "baseline_ref": {
                "version": "V2.1",
                "title": doc["title"],
                "drive_file_id": doc["drive_file_id"],
                "drive_url": doc["drive_url"],
                "sha256": doc["sha256"],
            },
            "priority": ent["priority"],
            "technology_tags": existing.get("technology_tags", []),
            "lifecycle_status": "active",
            "source_updated_at": ent["source_updated_at"],
            "last_verified_at": ent["last_verified_at"],
            "last_event_at": ent["last_event_at"],
            "next_review_at": ent["next_review_at"],
        }
        with open(ent_path, "w", encoding="utf-8") as f:
            yaml.safe_dump(updated, f, allow_unicode=True, sort_keys=False)

    facts_by_id = {}
    for fp in sorted(glob.glob(os.path.join(base_dir, "store/facts/*.yaml"))):
        with open(fp, "r", encoding="utf-8") as f:
            ft = yaml.safe_load(f)
            facts_by_id[ft["fact_id"]] = ft

    for fp in sorted(glob.glob(os.path.join(base_dir, "store/studies/*.yaml"))):
        with open(fp, "r", encoding="utf-8") as f:
            st = yaml.safe_load(f)
        projected_ss, _, _, _ = project_study_sample_size(st, facts_by_id)
        st["sample_size"] = projected_ss
        with open(fp, "w", encoding="utf-8") as f:
            yaml.safe_dump(st, f, allow_unicode=True, sort_keys=False)

    for fp in sorted(glob.glob(os.path.join(base_dir, "store/cases/*.yaml"))):
        with open(fp, "r", encoding="utf-8") as f:
            cs = yaml.safe_load(f)
        proj_fu, proj_ae = project_case_clinical_fields(cs, facts_by_id)
        cs["follow_up"] = proj_fu
        cs["ae_sae"] = proj_ae
        with open(fp, "w", encoding="utf-8") as f:
            yaml.safe_dump(cs, f, allow_unicode=True, sort_keys=False)

    store_hashes = {}
    for fp in sorted(glob.glob(os.path.join(base_dir, "store/**/*.yaml"), recursive=True)):
        rel = os.path.relpath(fp, base_dir)
        store_hashes[rel] = sha256_file(fp)
    return store_hashes
