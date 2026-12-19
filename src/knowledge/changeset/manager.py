import glob
import hashlib
import json
import os
import re
import shutil
import time
from datetime import date
import yaml

from knowledge.adapters.raw_adapter import load_raw_package
from knowledge.evaluation.diff_engine import compute_knowledge_diff, evaluate_operations_risk
from knowledge.extraction.candidate_extractor import extract_candidates
from knowledge.indexes.builder import build_pilot_indexes, project_study_sample_size
from knowledge.resolver.identity_resolver import resolve_identities
from knowledge.store.manifest_manager import (
    WriterLock,
    atomic_write_yaml,
    backup_files,
    compute_store_counts,
    compute_store_digest,
    load_manifest,
    restore_from_backup,
)
from knowledge.validation.evidence_integrity import verify_correction_evidence
from knowledge.validation.validate_k1 import validate_object_against_spec, validate_store


def _load_yaml(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _write_json(path: str, data: dict):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8].upper()


def compute_changeset_content_hash(cs: dict) -> str:
    payload = {
        "raw_ref": cs.get("raw_ref"),
        "base_manifest_id": cs.get("base_manifest_id"),
        "operations": cs.get("operations", []),
        "affected_entity_ids": cs.get("affected_entity_ids", []),
        "affected_study_ids": cs.get("affected_study_ids", []),
        "affected_case_ids": cs.get("affected_case_ids", []),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def propose_run(base_dir: str, input_path: str, run_id: str = None, extracted_by: str = "deterministic_parser") -> dict:
    raw_pkg = load_raw_package(input_path)
    manifest = load_manifest(base_dir)
    rules_version = manifest.get("rules_version", "v1.0")
    idem_key = f"{raw_pkg['raw_id']}|{raw_pkg['raw_version_id']}|{rules_version}|{raw_pkg['content_sha256']}"

    if not run_id:
        run_id = f"RUN-{_short_hash(idem_key + str(time.time()))}"

    run_dir = os.path.join(base_dir, "runs", run_id)
    os.makedirs(run_dir, exist_ok=True)
    _write_json(os.path.join(run_dir, "raw_package.json"), raw_pkg)

    # Idempotency check against committed manifest ledger
    if idem_key in manifest.get("idempotency_ledger", {}):
        prev_run = manifest["idempotency_ledger"][idem_key]
        cs = {
            "run_id": run_id,
            "raw_ref": {
                "raw_id": raw_pkg["raw_id"],
                "raw_version_id": raw_pkg["raw_version_id"],
                "content_sha256": raw_pkg["content_sha256"],
            },
            "is_simulated": raw_pkg.get("is_simulated", False),
            "idempotency_key": idem_key,
            "idempotency_hit": True,
            "previous_committed_run": prev_run,
            "base_manifest_id": manifest["manifest_id"],
            "rules_version": rules_version,
            "status": "NO_CHANGE",
            "diff_summary": {"no_change": 1},
            "operations": [],
            "affected_entity_ids": [],
            "affected_study_ids": [],
            "affected_case_ids": [],
            "review_required": False,
            "high_risk_reasons": [],
            "validation_errors": [],
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        cs["changeset_content_hash"] = compute_changeset_content_hash(cs)
        atomic_write_yaml(os.path.join(run_dir, "changeset.yaml"), cs)
        return cs

    extraction = extract_candidates(raw_pkg, extracted_by=extracted_by)
    _write_json(os.path.join(run_dir, "extraction.json"), extraction)

    resolved = resolve_identities(base_dir, extraction)
    _write_json(os.path.join(run_dir, "resolution.json"), {
        k: v for k, v in resolved.items() if k != "existing_evidence_by_raw"
    })

    diff = compute_knowledge_diff(base_dir, raw_pkg, extraction, resolved)
    if diff.get("unsupported_errors"):
        status = "BLOCKED"
    elif diff["has_substantive_change"]:
        status = "PROPOSED"
    else:
        status = "NO_CHANGE"

    cs = {
        "run_id": run_id,
        "raw_ref": {
            "raw_id": raw_pkg["raw_id"],
            "raw_version_id": raw_pkg["raw_version_id"],
            "content_sha256": raw_pkg["content_sha256"],
        },
        "is_simulated": raw_pkg.get("is_simulated", False),
        "idempotency_key": idem_key,
        "idempotency_hit": False,
        "base_manifest_id": manifest["manifest_id"],
        "rules_version": rules_version,
        "status": status,
        "diff_summary": diff["diff_summary"],
        "operations": diff["operations"],
        "affected_entity_ids": diff["affected_entity_ids"],
        "affected_study_ids": diff["affected_study_ids"],
        "affected_case_ids": diff["affected_case_ids"],
        "review_required": diff["review_required"],
        "high_risk_reasons": diff["high_risk_reasons"],
        "validation_errors": diff.get("unsupported_errors", []),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    cs["changeset_content_hash"] = compute_changeset_content_hash(cs)
    atomic_write_yaml(os.path.join(run_dir, "changeset.yaml"), cs)
    return cs


def _build_staged_updates(base_dir: str, cs: dict, staging_dir: str, has_valid_approval: bool = False) -> list:
    """Prepare all modified/created YAML files in staging_dir and validate against schemas.yaml."""
    store_dir = os.path.join(base_dir, "store")
    enums = _load_yaml(os.path.join(base_dir, "config/enums.yaml"))
    schemas = _load_yaml(os.path.join(base_dir, "config/schemas.yaml"))["models"]

    staged_rel_paths = []
    staged_cache = {}

    def _get_existing(rel_path: str) -> dict:
        if rel_path in staged_cache:
            return staged_cache[rel_path]
        src = os.path.join(store_dir, rel_path)
        if os.path.exists(src):
            data = _load_yaml(src)
            staged_cache[rel_path] = data
            return data
        return None

    def _stage_write(rel_path: str, data: dict, model_name: str = None):
        if model_name and model_name in schemas:
            errs = []
            validate_object_against_spec(data, schemas[model_name], enums, f"{model_name}:{rel_path}", errs)
            if errs:
                raise ValueError(f"[STAGING_SCHEMA_ERROR] {'; '.join(errs)}")
        staged_cache[rel_path] = data
        dst = os.path.join(staging_dir, rel_path)
        atomic_write_yaml(dst, data)
        if rel_path not in staged_rel_paths:
            staged_rel_paths.append(rel_path)

    existing_ev = {}
    for fp in glob.glob(os.path.join(store_dir, "evidence", "*.yaml")):
        ev = _load_yaml(fp)
        existing_ev[ev["evidence_id"]] = ev

    facts_by_id = {}
    for fp in glob.glob(os.path.join(store_dir, "facts", "*.yaml")):
        ft = _load_yaml(fp)
        facts_by_id[ft["fact_id"]] = ft

    active_ops = [op for op in cs.get("operations", []) if op["operation"] != "no_op"]
    for op in active_ops:
        ev_obj = op.get("evidence")
        if ev_obj:
            ev_rel = f"evidence/{ev_obj['evidence_id']}.yaml"
            if _get_existing(ev_rel) is None:
                _stage_write(ev_rel, ev_obj, "Evidence")
            existing_ev[ev_obj["evidence_id"]] = ev_obj

    for op in active_ops:
        kind = op["operation"]
        model = op["model"]

        if model == "Evidence" and kind == "insert":
            ev_obj = dict(op.get("payload") or {})
            ev_id = op.get("target_id") or ev_obj.get("evidence_id")
            if not ev_id:
                raise ValueError("[MISSING_EVIDENCE_ID] Evidence.insert missing evidence_id")
            ev_obj["evidence_id"] = ev_id
            ev_rel = f"evidence/{ev_id}.yaml"
            if _get_existing(ev_rel) is None:
                _stage_write(ev_rel, ev_obj, "Evidence")
            existing_ev[ev_id] = ev_obj

        elif model == "Fact" and kind == "insert":
            pl = op["payload"]
            fid = op["target_id"]
            subj = op.get("subject_ref") or pl.get("subject_ref")
            if not subj:
                raise ValueError(f"[MISSING_SUBJECT_REF] Fact {fid} has no subject_ref")
            # S01: Only independently verified approval.yaml + 直接支持/部分支持 evidence can set verification_status='verified'
            ver_status = "pending"
            sup_status = pl.get("source_support_status", "Pending")
            if has_valid_approval and pl.get("declared_verification_status") == "verified" and sup_status in ("直接支持", "部分支持"):
                ver_status = "verified"
            fact_obj = {
                "fact_id": fid,
                "revision": 1,
                "subject_ref": subj,
                "predicate": pl["predicate"],
                "value": pl["value"],
                "value_state": pl.get("value_state", "numeric_or_text"),
                "unit": pl.get("unit", "unitless"),
                "context": pl.get("context", {}),
                "effective_at": pl.get("effective_at", "Pending"),
                "verification_status": ver_status,
                "semantic_key": op["semantic_key"],
                "fact_evidences": [{
                    "evidence_id": pl["evidence_id"],
                    "source_support_status": pl.get("source_support_status", "Pending"),
                    "support_note": pl.get("support_note", ""),
                    "verified_at": "2026-12-14" if ver_status == "verified" else "Pending",
                }],
            }
            _stage_write(f"facts/{fid}.yaml", fact_obj, "Fact")
            facts_by_id[fid] = fact_obj

            if subj.startswith("STD-"):
                st_rel = f"studies/{subj}.yaml"
                st = _get_existing(st_rel)
                if st is None:
                    raise ValueError(f"[FK_ERROR] Fact {fid} references non-existent Study: {subj}")
                fids = list(st.get("fact_ids", []))
                if fid not in fids:
                    fids.append(fid)
                st["fact_ids"] = fids
                projected_ss, _, _, _ = project_study_sample_size(st, facts_by_id)
                st["sample_size"] = projected_ss
                _stage_write(st_rel, st, "Study")

        elif model == "Fact" and kind == "add_evidence":
            fid = op["target_id"]
            f_rel = f"facts/{fid}.yaml"
            ft = _get_existing(f_rel)
            if ft is None:
                raise ValueError(f"[FK_ERROR] Fact not found: {fid}")
            pl = op["payload"]
            fe_list = list(ft.get("fact_evidences", []))
            new_fe = {
                "evidence_id": pl["evidence_id"],
                "source_support_status": pl.get("source_support_status", "直接支持"),
                "support_note": pl.get("support_note", ""),
                "verified_at": "2026-12-14",
            }
            seen = {(x.get("evidence_id"), x.get("source_support_status")) for x in fe_list}
            if (new_fe["evidence_id"], new_fe["source_support_status"]) not in seen:
                fe_list.append(new_fe)
                ft["fact_evidences"] = fe_list
                _stage_write(f_rel, ft, "Fact")

        elif model == "Fact" and kind in ("revise", "promote_candidate"):
            fid = op["target_id"]
            f_rel = f"facts/{fid}.yaml"
            ft = _get_existing(f_rel)
            if ft is None:
                raise ValueError(f"[FK_ERROR] Fact not found: {fid}")
            pl = op["payload"]
            if pl.get("revision_mode") == "correct_bsi_registered_plan_v2":
                sid = "STD-CHICTR2500095359"
                eid = "EVID-FIX03-CHICTR"
                source = existing_ev.get(eid, {})
                manifest = load_manifest(base_dir)
                keys = {"revision_mode", "expected_revision", "value", "value_state", "evidence_id", "effective_at", "reviewed_at"}
                if not (
                    kind == "revise" and cs.get("run_id") == "RUN-FIX03-BSI-PLAN-V2"
                    and manifest.get("manifest_id") == "MAN-RUN-STRATEGY-COMBINATION-PILOT-V1"
                    and manifest.get("store_digest") == "6215fff3f1fe1159b1000404b7157281938c4a648bb7ed2197cdab804f1383b9"
                    and compute_store_digest(os.path.join(base_dir, "store")) == manifest["store_digest"]
                    and fid == "FACT-BSI-POC-PLANNED" and set(pl) == keys
                    and ft.get("subject_ref") == sid and ft.get("predicate") == "planned_enrollment"
                    and type(pl["expected_revision"]) is int and ft.get("revision") == pl["expected_revision"] == 1
                    and type(ft.get("value")) is int and ft["value"] == 4
                    and ft.get("value_state") == "numeric_or_text" and ft.get("verification_status") == "verified"
                    and any(e.get("evidence_id") == "EVID-K1-CHICTR2500095359" for e in ft.get("fact_evidences", []))
                    and type(pl["value"]) is int and pl["value"] == 3 and pl["value_state"] == "numeric_or_text"
                    and pl["evidence_id"] == eid and pl["effective_at"] == "Pending"
                    and pl["reviewed_at"] == "2026-12-19"
                    and source.get("source_url") == "https://trialsearch.who.int/Trial2.aspx?TrialID=ChiCTR2500095359"
                    and source.get("source_sha256") == "bba2c45acfd9b723d2b802496aaf64aa34fa9916c185213b9d0405ab949272fb"
                ):
                    raise ValueError("[FIX03_BSI_PRECONDITION] exact baseline, claim and source required")
                historical = {k: v for k, v in ft.items() if k != "revision_history"}
                ft = dict(ft)
                ft["revision_history"] = list(ft.get("revision_history", [])) + [{
                    "revision": 1, "predicate": ft["predicate"], "value": 4,
                    "value_state": ft["value_state"], "verification_status": ft["verification_status"],
                    "archived_at": pl["reviewed_at"], "assessment": "cohort_count_not_registered_target",
                    "projection_eligible": False, "record": historical,
                }]
                ft.update(revision=2, value=3, value_state="numeric_or_text",
                          verification_status="verified" if has_valid_approval else "pending",
                          effective_at=pl["effective_at"],
                          fact_evidences=[{"evidence_id": eid, "source_support_status": "直接支持",
                                           "support_note": "WHO ICTRP 单臂登记目标人数为 3。",
                                           "verified_at": pl["reviewed_at"] if has_valid_approval else "Pending"}])
                ft.pop("candidate_value", None)
                _stage_write(f_rel, ft, "Fact")
                facts_by_id[fid] = ft
                st_rel = f"studies/{sid}.yaml"
                st = _get_existing(st_rel)
                if st is None or fid not in st.get("fact_ids", []):
                    raise ValueError("[FIX03_FK] missing Study or Fact link")
                st["sample_size"], _, _, _ = project_study_sample_size(st, facts_by_id)
                _stage_write(st_rel, st, "Study")
                continue
            if pl.get("revision_mode") in ("retire_unproven_plan", "retire_unproven_plan_v2"):
                deterministic = pl["revision_mode"] == "retire_unproven_plan_v2"
                # Only the three audited historical plan claims may be retired.
                allowed = {'FACT-BSI-POC-PLANNED': ('STD-CHICTR2500095359', 4, 'EVID-FIX03-CHICTR', 'bba2c45acfd9b723d2b802496aaf64aa34fa9916c185213b9d0405ab949272fb', 'https://trialsearch.who.int/Trial2.aspx?TrialID=ChiCTR2500095359'), 'FACT-NEO-EXP-PLANNED': ('STD-NCT05920174', 2, 'EVID-FIX03-MEDRXIV', 'bf7a2abed5c57827bb817b0855609a4670879ce5353acab1dd1381fa1d2ada25', 'https://api.biorxiv.org/details/medrxiv/10.1101/2024.09.05.24313041'), 'FACT-NEO-CONF-PLANNED': ('STD-NCT06990412', 32, 'EVID-FIX03-NCT06990412', '01a4246ad71c9ed1929fedd2538a7f1f92fd8d35fee8c4e8cfc1cf52f41fd793', 'https://clinicaltrials.gov/api/v2/studies/NCT06990412')}
                expected = allowed.get(fid)
                if deterministic and (fid != "FACT-NEO-EXP-PLANNED" or cs.get("run_id") != "RUN-FIX03-NEO-EXP-PENDING-V2"):
                    raise ValueError("[FIX03_SCOPE] unsupported deterministic correction")
                if not expected or (not deterministic and cs.get("run_id") != "RUN-FIX03-PROPOSAL"):
                    raise ValueError("[FIX03_SCOPE] unsupported run or Fact")
                sid, old, eid, sha, url = expected
                ev = existing_ev.get(eid, {})
                keys = {"revision_mode", "expected_revision", "value", "value_state", "evidence_id", "effective_at"}
                keys.add("reviewed_at")
                try:
                    reviewed = date.fromisoformat(pl.get("reviewed_at", ""))
                    if reviewed.isoformat() != pl["reviewed_at"]:
                        raise ValueError()
                except (ValueError, TypeError):
                    raise ValueError("[FIX03_REVIEW_DATE] ISO review date required")
                if not (kind == "revise" and set(pl) == keys and ft.get("subject_ref") == sid
                        and ft.get("predicate") == "planned_enrollment"
                        and type(pl["expected_revision"]) is int and ft.get("revision") == pl["expected_revision"] == 1
                        and ft.get("value_state") == "numeric_or_text"
                        and any(e.get("evidence_id") == {"FACT-BSI-POC-PLANNED":"EVID-K1-CHICTR2500095359", "FACT-NEO-EXP-PLANNED":"EVID-K1-MEDRXIV-NEO-P01", "FACT-NEO-CONF-PLANNED":"EVID-K1-NCT06990412"}[fid] for e in ft.get("fact_evidences", []))
                        and (not deterministic or pl["effective_at"] == "Pending")
                        and type(ft.get("value")) is int and ft["value"] == old
                        and ft.get("verification_status") == "verified"
                        and pl["value"] == pl["value_state"] == "Pending"
                        and (not deterministic or pl["reviewed_at"] == "2026-12-19")
                        and pl["evidence_id"] == eid and ev.get("source_url") == url
                        and ev.get("source_sha256") == sha):
                    raise ValueError("[FIX03_PRECONDITION] exact historical claim and source required")
                historical = dict(ft)
                ft["revision_history"] = list(ft.get("revision_history", [])) + [{
                    "revision": 1, "predicate": ft["predicate"], "value": old,
                    "value_state": ft["value_state"], "verification_status": ft["verification_status"],
                    "archived_at": pl["reviewed_at"],
                    "assessment": "historical_planned_count_not_proven", "projection_eligible": False,
                    "record": historical,
                }]
                ft.update(revision=2, value="Pending", value_state="Pending", verification_status="pending",
                          effective_at=pl["effective_at"],
                          current_projection={"eligible": False, "reason": "historical_plan_unproven"},
                          fact_evidences=[{"evidence_id": eid, "source_support_status": "Pending",
                              "support_note": "当前来源不能证明原记录的历史计划人数。",
                              "verified_at": "Pending"}])
                ft.pop("candidate_value", None)
                _stage_write(f_rel, ft, "Fact")
                facts_by_id[fid] = ft
                st_rel = f"studies/{sid}.yaml"
                st = _get_existing(st_rel)
                if st is None or fid not in st.get("fact_ids", []):
                    raise ValueError("[FIX03_FK] missing Study or Fact link")
                st["sample_size"], _, _, _ = project_study_sample_size(st, facts_by_id)
                _stage_write(st_rel, st, "Study")
                continue
            if pl.get("revision_mode") == "crest_registry_counts_not_reported":
                # O001.1 only: preserve the old assertion, but do not treat an inferred
                # zero as a current observed count. The standard revise risk gate applies.
                s_id = "STD-NCT07964788"
                authorized = {
                    "FACT-CREST-ENROLLED-ZERO": "enrolled_count",
                    "FACT-CREST-TREATED-ZERO": "treated_count",
                    "FACT-CREST-COMPLETED-ZERO": "completed_followup_count",
                }
                evid = "EVID-O001-NCT07964788-20261207"
                source = existing_ev.get(evid, {})
                st_rel = f"studies/{s_id}.yaml"
                st = _get_existing(st_rel)
                allowed_keys = {"revision_mode", "expected_revision", "value", "value_state", "evidence_id", "effective_at"}
                if not (
                    kind == "revise" and set(pl) == allowed_keys
                    and ft.get("subject_ref") == s_id and fid in authorized
                    and ft.get("predicate") == authorized[fid]
                    and ft.get("revision") == pl["expected_revision"] == 1
                    and ft.get("effective_at") == "2026-11-30"
                    and type(ft.get("value")) is int and ft["value"] == 0
                    and ft.get("value_state") == "numeric_or_text"
                    and pl["value"] == pl["value_state"] == "NR"
                    and pl["evidence_id"] == evid
                    and pl["effective_at"] == source.get("source_date") == "2026-12-07"
                    and source.get("source_type") == "original_registry"
                    and source.get("source_url") == "https://clinicaltrials.gov/study/NCT07964788"
                    and any(e.get("evidence_id") == "EVID-K1-NCT07964788" for e in ft.get("fact_evidences", []))
                    and st and st.get("status", {}).get("recruitment") == "RECRUITING"
                    and st["status"].get("registry_updated_at") == "2026-12-07"
                ):
                    raise ValueError("[CREST_PROJECTION_PRECONDITION] expected linked CREST registry version and legacy count rev.1")
                historical = {k: v for k, v in ft.items() if k != "revision_history"}
                ft = dict(ft)
                ft["revision_history"] = list(ft.get("revision_history", [])) + [{
                    "revision": 1, "predicate": ft["predicate"], "value": 0,
                    "value_state": ft["value_state"], "verification_status": ft["verification_status"],
                    "archived_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "assessment": "historical_inference_not_directly_reported",
                    "projection_eligible": False, "record": historical,
                }]
                ft.update(revision=2, value="NR", value_state="NR", verification_status="pending",
                          effective_at=pl["effective_at"],
                          current_projection={"eligible": False, "reason": "not_reported_in_current_registry",
                                              "source_version_date": pl["effective_at"]},
                          fact_evidences=[{"evidence_id": evid, "source_support_status": "Pending",
                                           "support_note": "该版登记未报告此实际人数，登记招募状态不能推定人数。",
                                           "verified_at": "2026-12-15"}])
                ft.pop("candidate_value", None)
                _stage_write(f_rel, ft, "Fact")
                facts_by_id[fid] = ft
                st["sample_size"]["status_note"] = "2026-12-07 登记：计划13；实际入组、治疗、完成随访人数均未报告；无登记结果。"
                st["sample_size"], _, _, _ = project_study_sample_size(st, facts_by_id)
                _stage_write(st_rel, st, "Study")
                continue
            if pl.get("revision_mode") is not None:
                raise ValueError("[UNSUPPORTED_REVISION_MODE]")
            hist = list(ft.get("revision_history", []))
            hist.append({
                "revision": ft.get("revision", 1),
                "predicate": ft.get("predicate"),
                "value": ft.get("value"),
                "value_state": ft.get("value_state"),
                "verification_status": ft.get("verification_status"),
                "archived_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
            ft["revision_history"] = hist
            ft["revision"] = ft.get("revision", 1) + 1
            if kind == "promote_candidate":
                ft["predicate"] = pl["predicate"]
                ft["verification_status"] = "verified" if has_valid_approval else "pending"
            ft["value"] = pl["value"]
            ft["value_state"] = pl.get("value_state", "numeric_or_text")
            if pl.get("unit"):
                ft["unit"] = pl["unit"]
            fe_list = list(ft.get("fact_evidences", []))
            fe_list.append({
                "evidence_id": pl["evidence_id"],
                "source_support_status": pl.get("source_support_status", "直接支持"),
                "support_note": pl.get("support_note", ""),
                "verified_at": "2026-12-14",
            })
            ft["fact_evidences"] = fe_list
            _stage_write(f_rel, ft, "Fact")
            facts_by_id[fid] = ft

            subj = ft.get("subject_ref", "")
            if subj.startswith("STD-"):
                st_rel = f"studies/{subj}.yaml"
                st = _get_existing(st_rel)
                if st is not None:
                    projected_ss, _, _, _ = project_study_sample_size(st, facts_by_id)
                    st["sample_size"] = projected_ss
                    _stage_write(st_rel, st, "Study")

        elif model == "Conflict" and kind == "raise_conflict":
            cf_id = op["target_id"]
            cf_rel = f"conflicts/{cf_id}.yaml"
            prev_fact = _get_existing(f"facts/{op['fact_id']}.yaml")
            pl = op["payload"]
            prev_ev = prev_fact["fact_evidences"][0]["evidence_id"]
            new_ev = pl["evidence_id"]

            cf_rec = _get_existing(cf_rel)
            if cf_rec is None:
                cf_rec = {
                    "conflict_id": cf_id,
                    "target_ref": op["subject_ref"],
                    "conflict_field": pl["predicate"],
                    "claims": [],
                    "evidence_ids": [],
                    "status": "open",
                    "resolution_note": f"同一语义键 {op['semantic_key']} 存在不同数值，保留全部历史冲突声明与证据，禁止静默覆盖。",
                    "reviewed_at": "2026-12-14",
                }
            claims = list(cf_rec.get("claims", []))
            ev_set = set(cf_rec.get("evidence_ids", []))
            seen_cl = {(c.get("claim_value"), c.get("evidence_id")) for c in claims}
            for cl in (
                {
                    "claim_value": str(prev_fact["value"]),
                    "source_type": existing_ev.get(prev_ev, {}).get("source_type", "internal_summary"),
                    "evidence_id": prev_ev,
                    "detail": f"Existing Fact {prev_fact['fact_id']} (rev {prev_fact['revision']})",
                },
                {
                    "claim_value": str(pl["value"]),
                    "source_type": existing_ev.get(new_ev, {}).get("source_type", "institutional_announcement"),
                    "evidence_id": new_ev,
                    "detail": f"Incoming conflicting claim ({op['semantic_key']})",
                },
            ):
                if (cl["claim_value"], cl["evidence_id"]) not in seen_cl:
                    claims.append(cl)
                    seen_cl.add((cl["claim_value"], cl["evidence_id"]))
                ev_set.add(cl["evidence_id"])
            cf_rec["claims"] = claims
            cf_rec["evidence_ids"] = sorted(ev_set)
            _stage_write(cf_rel, cf_rec, "Conflict")

        elif model == "Study" and kind == "link_m003_stimo_lineage":
            # Narrow M003 maintenance: two distinct studies, never merge or migrate attribution.
            expected = {
                "STD-NCT02936453": ("STD-NCT04632290", "technical_successor_distinct_trial"),
                "STD-NCT04632290": ("STD-NCT02936453", "technical_predecessor_distinct_trial"),
            }
            sid = op.get("target_id")
            if cs.get("run_id") != "RUN-M003-SWISS-LINEAGE-DBS-V1" or sid not in expected:
                raise ValueError("[M003_SCOPE] unsupported run or Study")
            other, label = expected[sid]
            link = {"study_id": other, "relation": label}
            required = {"EVID-E001-NCT02936453", "EVID-K2-6EFD6B20", "EVID-E001-NCT04632290"}
            if op.get("payload") != link or set(op.get("evidence_ids") or []) != required or not required <= set(existing_ev):
                raise ValueError("[M003_LINEAGE_EVIDENCE] exact link and evidence required")
            path = f"studies/{sid}.yaml"
            rec = _get_existing(path)
            if not rec or not _get_existing(f"studies/{other}.yaml") or rec.get("related_study_ids") != []:
                raise ValueError("[M003_LINEAGE_PRECONDITION] expected two distinct records and empty link list")
            rec["related_study_ids"] = [link]
            _stage_write(path, rec, "Study")

        elif model == "Study" and kind == "correct_sprout2_phase":
            # M002 only. Not a general-purpose Study patch operation.
            sid = op["target_id"]
            if cs["run_id"] != "RUN-M002-SPROUT-2-V1" or sid != "STD-NCT07840196" or op.get("field") != "design.phase":
                raise ValueError("[M002_SCOPE] only the approved SPROUT-2 phase correction is supported")
            st_rel = f"studies/{sid}.yaml"
            st = _get_existing(st_rel)
            if st is None or st.get("design", {}).get("phase") != op.get("old_value") or op.get("old_value") != "Phase 2" or op.get("new_value") != "Phase 1":
                raise ValueError("[M002_PRECONDITION] expected existing Phase 2 -> Phase 1")
            ids = {"EVID-M002-NCT07840196", "EVID-M002-NOVAGO-SPROUT"}
            if set(op.get("evidence_ids") or []) != ids or not ids <= set(existing_ev):
                raise ValueError("[M002_EVIDENCE] both original sources must be in the same validated transaction")
            st["design"]["phase"] = op["new_value"]
            _stage_write(st_rel, st, "Study")

        elif model == "Study" and kind == "correct_parkinson_condition":
            sid = op.get("target_id")
            eid = "EVID-FIX07-PMID40488687"
            ev = existing_ev.get(eid, {})
            if cs.get("run_id") != "RUN-FIX07-PROPOSAL" or sid != "STD-40488687":
                raise ValueError("[FIX07_SCOPE] unsupported run or Study")
            path = f"studies/{sid}.yaml"
            st = _get_existing(path)
            if (not st or st.get("condition") != "spinal_cord_injury"
                    or not any(x.get("scheme") == "PMID" and x.get("value") == "40488687" for x in st.get("external_ids", []))
                    or set(op.get("evidence_ids") or []) != {eid}
                    or ev.get("source_url") != "https://pubmed.ncbi.nlm.nih.gov/40488687/"
                    or ev.get("source_sha256") != "a8dd2f97ebcbf3ffa05ffd63e0c255d6375498ee3dcbafe89e81419b1d6bdb2c"):
                raise ValueError("[FIX07_PRECONDITION] exact historical condition and source required")
            st.setdefault("classification_history", []).append({
                "condition": st["condition"], "assessment": "source_reports_Parkinson_disease", "evidence_id": eid})
            st["condition"] = "non_sci_or_mixed"
            _stage_write(path, st, "Study")

        elif model == "Study" and kind == "quarantine_identity":
            # Quarantine only the two audited ambiguous records. Never merge or rename.
            expected = {'STD-NCT07147296': ('confirmed', 'NCT', 'NCT07147296', 'EVID-FIX02-NCT07147296', '0cee5fd8c1e165ce80bea54bba49e3dd28174fd799fbda01a78a408a21528463', 'https://clinicaltrials.gov/api/v2/studies/NCT07147296'), 'STD-NCT07603752': ('confirmed', 'ChiCTR', 'ChiCTR2600125165', 'EVID-FIX02-NCT07603752', '3052b9a15f06de7636cec805e540a51c0799ead940573875532306fa5d377fec', 'https://clinicaltrials.gov/api/v2/studies/NCT07603752')}
            sid = op.get("target_id")
            if cs.get("run_id") != "RUN-FIX02-PROPOSAL" or sid not in expected:
                raise ValueError("[FIX02_SCOPE] unsupported run or Study")
            old, scheme, val, eid, sha, url = expected[sid]
            ev = existing_ev.get(eid, {})
            path = f"studies/{sid}.yaml"
            st = _get_existing(path)
            if (not st or st.get("identity_status") != old
                    or not any(x.get("scheme") == scheme and x.get("value") == val for x in st.get("external_ids", []))
                    or op.get("payload") != {"identity_status": "tentative"}
                    or set(op.get("evidence_ids") or []) != {eid}
                    or ev.get("source_url") != url or ev.get("source_sha256") != sha):
                raise ValueError("[FIX02_PRECONDITION] exact identity and source required")
            st["identity_status"] = "tentative"
            _stage_write(path, st, "Study")

        elif model == "Study" and kind == "correct_mouse_42740831":
            sid = op.get("target_id")
            eid = "EVID-FIX01-PMID42740831"
            if cs.get("run_id") != "RUN-FIX01-PROPOSAL" or sid != "STD-42740831":
                raise ValueError("[FIX01_SCOPE] unsupported run or study")
            ev = existing_ev.get(eid, {})
            if (set(op.get("evidence_ids") or []) != {eid}
                    or ev.get("source_url") != "https://pubmed.ncbi.nlm.nih.gov/42740831/"
                    or ev.get("source_sha256") != "28d59f8649bbfac07bfeab1e3a901a77cb2d6f816fc13d2d0f6f55a767a8e1f7"):
                raise ValueError("[FIX01_EVIDENCE] exact source required")
            path = f"studies/{sid}.yaml"
            st = _get_existing(path)
            if not st or st.get("study_type") != "clinical_trial" or st.get("population", {}).get("species") != "human":
                raise ValueError("[FIX01_PRECONDITION] expected clinical_trial/human")
            st["study_type"] = "animal_study"
            st["population"] = {"species": "mouse", "injury_stage": "unspecified", "ais": ["NR"], "neurological_level": None}
            st["design"] = {"phase": "NR", "allocation": "NR", "masking": "NR", "comparator": "NR"}
            st["status"] = {"registered": "NR", "recruitment": "NR", "results": "not_applicable"}
            _stage_write(path, st, "Study")

        elif model == "Study" and kind == "update_status":
            sid = op["target_id"]
            st_rel = f"studies/{sid}.yaml"
            st = _get_existing(st_rel)
            if st is None:
                raise ValueError(f"[FK_ERROR] Study not found: {sid}")
            st.setdefault("status", {})[op["field"]] = op["new_value"]
            _stage_write(st_rel, st, "Study")

        elif model == "Event" and kind == "insert":
            ev_id = op["target_id"]
            pl = op["payload"]
            if not pl.get("primary_entity_id"):
                raise ValueError(f"[MISSING_PRIMARY_ENTITY] Event {ev_id} missing primary_entity_id")
            evt_obj = {
                "event_id": ev_id,
                "event_revision": 1,
                "event_type": pl.get("event_type", "clinical_update"),
                "title": pl["title"],
                "occurred_at": pl.get("occurred_at", "Pending"),
                "time_precision": pl.get("time_precision", "unknown"),
                "detected_at": pl.get("detected_at", "Pending"),
                "primary_entity_id": pl["primary_entity_id"],
                "related_entity_ids": pl.get("related_entity_ids", []),
                "study_id": pl.get("study_id"),
                "case_id": pl.get("case_id"),
                "fact_ids": pl.get("fact_ids", []),
                "evidence_ids": pl.get("evidence_ids", []),
                "verification_status": pl.get("verification_status", "pending"),
            }
            if "regulatory_decision" in pl:
                evt_obj["regulatory_decision"] = pl["regulatory_decision"]
            _stage_write(f"events/{ev_id}.yaml", evt_obj, "Event")

        elif model == "Candidate" and kind in ("queue_candidate", "register_candidate"):
            cid = op["target_id"]
            _stage_write(f"candidates/{cid}.yaml", {
                "candidate_id": cid,
                "status": "pending_review",
                "payload": op["payload"],
            })

        elif model == "Entity" and kind in ("insert", "promote"):
            pl = dict(op.get("payload") or {})
            eid = op.get("target_id") or pl.get("entity_id")
            if not eid:
                raise ValueError("[MISSING_ENTITY_ID] Entity operation missing entity_id")
            pl["entity_id"] = eid
            ent_schema = schemas["Entity"]
            if not re.match(ent_schema["id_pattern"], eid):
                raise ValueError(f"[ID_FORMAT] Entity ID '{eid}' does not match pattern '{ent_schema['id_pattern']}'")
            prefix_map = ent_schema.get("id_prefix_by_type") or enums.get("entity_type_prefixes", {})
            et = pl.get("entity_type")
            if et not in enums.get("entity_types", []):
                raise ValueError(f"[ENUM] Invalid entity_type '{et}' for {eid}")
            if et in prefix_map and not eid.startswith(f"SCI-{prefix_map[et]}-"):
                raise ValueError(f"[ID_TYPE_MISMATCH] Entity '{eid}' has entity_type '{et}' requiring prefix SCI-{prefix_map[et]}-")
            ent_rel = f"entities/{eid}.yaml"
            if _get_existing(ent_rel) is not None:
                raise ValueError(f"[ID_ALREADY_OCCUPIED] Entity '{eid}' already exists in Store")
            pl.setdefault("aliases", [])
            pl.setdefault("external_ids", None)
            pl.setdefault("lifecycle_status", "active")
            pl.setdefault("last_event_at", None)
            pl.setdefault("source_updated_at", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
            pl.setdefault("last_verified_at", "2026-12-14")
            pl.setdefault("next_review_at", "2027-01-14")
            _stage_write(ent_rel, pl, "Entity")

            cand_id = op.get("candidate_id") or pl.get("candidate_id")
            if cand_id:
                c_rel = f"candidates/{cand_id}.yaml"
                cand = _get_existing(c_rel)
                if cand is not None:
                    cand["status"] = "promoted"
                    cand["assigned_formal_id"] = eid
                    cand["promotion_status"] = "promoted_to_store"
                    cand["promoted_by_run"] = cs["run_id"]
                    _stage_write(c_rel, cand)

        elif model == "Study" and kind in ("insert", "promote"):
            pl = dict(op.get("payload") or {})
            sid = op.get("target_id") or pl.get("study_id")
            if not sid:
                raise ValueError("[MISSING_STUDY_ID] Study operation missing study_id")
            pl["study_id"] = sid
            st_schema = schemas["Study"]
            if not re.match(st_schema["id_pattern"], sid):
                raise ValueError(f"[ID_FORMAT] Study ID '{sid}' does not match pattern '{st_schema['id_pattern']}'")
            st_rel = f"studies/{sid}.yaml"
            if _get_existing(st_rel) is not None:
                raise ValueError(f"[ID_ALREADY_OCCUPIED] Study '{sid}' already exists in Store")

            # Check confirmed external_ids uniqueness against Store + staged Studies
            incoming_exts = {
                (e.get("scheme"), e.get("value"))
                for e in (pl.get("external_ids") or [])
                if e.get("match_status") == "confirmed" and e.get("value") and not str(e.get("value")).startswith("PENDING")
            }
            for fp in glob.glob(os.path.join(store_dir, "studies", "*.yaml")):
                ex_st = _load_yaml(fp)
                for e in (ex_st.get("external_ids") or []):
                    if e.get("match_status") == "confirmed" and (e.get("scheme"), e.get("value")) in incoming_exts:
                        raise ValueError(
                            f"[UNIQUE_REG_ID] Confirmed external_id {(e.get('scheme'), e.get('value'))} already belongs to {ex_st.get('study_id')}"
                        )
            for c_rel_k, c_obj in staged_cache.items():
                if c_rel_k.startswith("studies/") and c_obj.get("study_id") != sid:
                    for e in (c_obj.get("external_ids") or []):
                        if e.get("match_status") == "confirmed" and (e.get("scheme"), e.get("value")) in incoming_exts:
                            raise ValueError(
                                f"[UNIQUE_REG_ID] Confirmed external_id {(e.get('scheme'), e.get('value'))} already staged in {c_obj.get('study_id')}"
                            )

            pl.setdefault("related_study_ids", [])
            pl.setdefault("identity_status", "confirmed")
            pl.setdefault("condition", "spinal_cord_injury")
            pl.setdefault("population", {"species": "human", "injury_stage": "NR", "ais": ["NR"], "neurological_level": None})
            pl.setdefault("design", {"phase": "NR", "allocation": "NR", "masking": "NR", "comparator": "NR"})
            pl.setdefault("interventions", [])
            pl.setdefault("sample_size", {
                "planned": None, "enrolled": None, "treated": None, "completed": None,
                "efficacy_analysis": None, "safety_analysis": None, "status_note": "Pending"
            })
            pl.setdefault("status", {"registered": "Pending", "recruitment": "Pending", "results": "not_published"})
            pl.setdefault("fact_ids", [])
            pl.setdefault("event_ids", [])
            _stage_write(st_rel, pl, "Study")

            cand_id = op.get("candidate_id") or pl.get("candidate_id")
            if cand_id:
                c_rel = f"candidates/{cand_id}.yaml"
                cand = _get_existing(c_rel)
                if cand is not None:
                    cand["status"] = "promoted"
                    cand["assigned_formal_id"] = sid
                    cand["promotion_status"] = "promoted_to_store"
                    cand["promoted_by_run"] = cs["run_id"]
                    _stage_write(c_rel, cand)

        elif model == "Relation" and kind == "insert":
            pl = dict(op.get("payload") or {})
            rid = op.get("target_id") or pl.get("relation_id")
            if not rid:
                raise ValueError("[MISSING_RELATION_ID] Relation.insert missing relation_id")
            pl["relation_id"] = rid
            f_ref = pl.get("from_ref")
            t_ref = pl.get("to_ref")

            def _ref_exists(ref_id: str) -> bool:
                if not ref_id:
                    return False
                for sub_d in ("entities", "studies", "cases", "evidence", "facts"):
                    if _get_existing(f"{sub_d}/{ref_id}.yaml") is not None:
                        return True
                return False

            if not _ref_exists(f_ref):
                raise ValueError(f"[FK_ERROR] Relation {rid} invalid from_ref: {f_ref}")
            if not _ref_exists(t_ref):
                raise ValueError(f"[FK_ERROR] Relation {rid} invalid to_ref: {t_ref}")

            rtype = pl.get("relation_type")
            if rtype in ("participates_in_study", "references_case"):
                if pl.get("entity_role") not in enums.get("entity_roles", []):
                    raise ValueError(f"[ENUM] Relation {rid} entity_role '{pl.get('entity_role')}' not in frozen 11 roles")
            ev_list = pl.get("evidence_ids") or []
            if not ev_list:
                raise ValueError(f"[CONSISTENCY] Relation {rid} has empty evidence_ids")
            for eid_ref in ev_list:
                if eid_ref not in existing_ev and _get_existing(f"evidence/{eid_ref}.yaml") is None:
                    raise ValueError(f"[FK_ERROR] Relation {rid} invalid evidence_id: {eid_ref}")
            pl.setdefault("attribution_status", "verified")
            pl.setdefault("valid_from", None)
            pl.setdefault("valid_to", None)
            _stage_write(f"relations/{rid}.yaml", pl, "Relation")

        elif model == "Candidate" and kind == "allocate_id":
            cid = op["target_id"]
            c_rel = f"candidates/{cid}.yaml"
            cand = _get_existing(c_rel)
            if cand is None:
                raise ValueError(f"[CANDIDATE_NOT_FOUND] Candidate {cid} not found in store/candidates")
            cand_type = op.get("candidate_type") or (cand.get("payload") or {}).get("candidate_type")
            if cand_type not in ("Entity", "Study", "Case"):
                raise ValueError(f"[INVALID_CANDIDATE_TYPE] Unsupported candidate_type: {cand_type}")
            formal_id = op.get("formal_id") or ""
            pattern = schemas[cand_type]["id_pattern"]
            if not re.match(pattern, formal_id):
                raise ValueError(
                    f"[ID_TYPE_MISMATCH] Formal ID '{formal_id}' does not match {cand_type} pattern '{pattern}'"
                )
            if cand_type == "Entity":
                prefix_map = schemas["Entity"].get("id_prefix_by_type") or enums.get("entity_type_prefixes", {})
                et = ((cand.get("payload") or {}).get("identity_clues") or {}).get("entity_type")
                if et in prefix_map and not formal_id.startswith(f"SCI-{prefix_map[et]}-"):
                    raise ValueError(
                        f"[ID_TYPE_MISMATCH] Entity candidate '{cid}' has entity_type '{et}' requiring prefix SCI-{prefix_map[et]}-, got '{formal_id}'"
                    )
            # Check global ID uniqueness across authoritative store and other candidates
            occupied = set()
            for sub_dir, pk_name in (("entities", "entity_id"), ("studies", "study_id"), ("cases", "case_id")):
                for fp in glob.glob(os.path.join(store_dir, sub_dir, "*.yaml")):
                    rec = _load_yaml(fp)
                    if rec and rec.get(pk_name):
                        occupied.add(rec[pk_name])
            for fp in glob.glob(os.path.join(store_dir, "candidates", "*.yaml")):
                other = _load_yaml(fp)
                if other and other.get("candidate_id") != cid and other.get("assigned_formal_id"):
                    occupied.add(other["assigned_formal_id"])
            if formal_id in occupied:
                raise ValueError(f"[ID_ALREADY_OCCUPIED] Formal ID '{formal_id}' is already occupied")

            cand["status"] = "allocated_pending_promotion"
            cand["assigned_formal_id"] = formal_id
            cand["promotion_status"] = "pending_authoritative_promotion"
            cand["allocated_by_run"] = cs["run_id"]
            _stage_write(c_rel, cand)

        else:
            raise ValueError(f"[UNSUPPORTED_OPERATION] Cannot stage {model}.{kind}")

    return staged_rel_paths


def _validate_in_staging_store(base_dir: str, cs: dict, staging_dir: str) -> list:
    """
    K3-F01: Apply all staged changes into an isolated staging_store and run full
    validate_store(scope='full', check_indexes=True).
    """
    errors = list(cs.get("validation_errors", []))
    try:
        rel_paths = _build_staged_updates(base_dir, cs, staging_dir)
    except Exception as exc:
        errors.append(str(exc))
        return errors

    staging_root = os.path.join(os.path.dirname(staging_dir), "staging_store")
    if os.path.exists(staging_root):
        shutil.rmtree(staging_root)
    for sub in ("config", "baseline", "imports", "store", "indexes"):
        shutil.copytree(os.path.join(base_dir, sub), os.path.join(staging_root, sub))

    for rel in rel_paths:
        src = os.path.join(staging_dir, rel)
        dst = os.path.join(staging_root, "store", rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)

    build_pilot_indexes(staging_root)
    report = validate_store(staging_root, snapshots_base_dir=base_dir, check_indexes=True, scope="full")
    shutil.rmtree(staging_root, ignore_errors=True)
    if report["status"] != "PASSED":
        errors.extend(report.get("errors", []))
    return errors


def _assert_store_baseline(base_dir, cs, manifest):
    """Check the live Store as well as its manifest identifier at each boundary."""
    if cs.get("base_manifest_id") != manifest.get("manifest_id"):
        raise RuntimeError("[MANIFEST_CONFLICT] ChangeSet base differs from current manifest")
    if compute_store_digest(os.path.join(base_dir, "store")) != manifest.get("store_digest"):
        raise ValueError("[STORE_BASELINE_MISMATCH] Store differs from manifest")


def validate_run(base_dir: str, run_id: str) -> dict:
    run_dir = os.path.join(base_dir, "runs", run_id)
    cs_path = os.path.join(run_dir, "changeset.yaml")
    cs = _load_yaml(cs_path)
    manifest = load_manifest(base_dir)
    errors = list(cs.get("validation_errors", []))

    try:
        _assert_store_baseline(base_dir, cs, manifest)
    except (ValueError, RuntimeError) as exc:
        errors.append(str(exc))

    if cs["base_manifest_id"] != manifest["manifest_id"]:
        errors.append(
            f"[MANIFEST_STALE] ChangeSet base {cs['base_manifest_id']} != current {manifest['manifest_id']}"
        )

    if cs["status"] == "NO_CHANGE" and not errors:
        cs["validated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        atomic_write_yaml(cs_path, cs)
        _write_json(os.path.join(run_dir, "validation.json"), {"run_id": run_id, "status": "NO_CHANGE", "errors": []})
        return cs

    staging_dir = os.path.join(run_dir, "staging")
    if os.path.exists(staging_dir):
        shutil.rmtree(staging_dir)
    os.makedirs(staging_dir, exist_ok=True)

    if not errors:
        try:
            verify_correction_evidence(base_dir, cs)
        except ValueError as exc:
            errors.append(str(exc))
    if not errors:
        errors = _validate_in_staging_store(base_dir, cs, staging_dir)

    recomputed_risks = evaluate_operations_risk(cs.get("operations", []))
    cs["high_risk_reasons"] = recomputed_risks
    cs["review_required"] = len(recomputed_risks) > 0
    cs["validation_errors"] = errors
    cs["validated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if errors:
        cs["status"] = "BLOCKED"
    elif cs["review_required"]:
        cs["status"] = "PENDING_REVIEW"
    else:
        cs["status"] = "VALIDATED"

    cs_hash = compute_changeset_content_hash(cs)
    cs["changeset_content_hash"] = cs_hash
    atomic_write_yaml(cs_path, cs)
    _write_json(os.path.join(run_dir, "validation.json"), {
        "run_id": run_id,
        "status": cs["status"],
        "changeset_content_hash": cs_hash,
        "errors": errors,
    })
    return cs


def approve_run(base_dir: str, run_id: str, reviewer: str, decision: str = "approved", note: str = "") -> dict:
    run_dir = os.path.join(base_dir, "runs", run_id)
    cs_path = os.path.join(run_dir, "changeset.yaml")
    cs = _load_yaml(cs_path)

    if cs["status"] not in ("PENDING_REVIEW", "VALIDATED"):
        raise PermissionError(
            f"[INVALID_STATE_TRANSITION] Cannot approve ChangeSet in state '{cs['status']}'; must pass validate first"
        )

    _assert_store_baseline(base_dir, cs, load_manifest(base_dir))
    verify_correction_evidence(base_dir, cs)
    with open(os.path.join(run_dir, "validation.json"), encoding="utf-8") as f:
        validation = json.load(f)
    cs_hash = compute_changeset_content_hash(cs)
    if validation.get("run_id") != run_id or validation.get("errors") or validation.get("status") not in ("PENDING_REVIEW", "VALIDATED") or validation.get("changeset_content_hash") != cs_hash:
        raise PermissionError("[VALIDATION_TAMPERED] ChangeSet changed after validation")
    approval_id = f"APPR-{run_id}"
    appr = {
        "approval_id": approval_id,
        "run_id": run_id,
        "reviewer": reviewer,
        "decision": decision,
        "note": note,
        "changeset_content_hash": cs_hash,
        "base_manifest_id": cs["base_manifest_id"],
        "reviewed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    atomic_write_yaml(os.path.join(run_dir, "approval.yaml"), appr)

    cs["approval_id"] = approval_id
    cs["approved_changeset_hash"] = cs_hash
    cs["status"] = "APPROVED" if decision == "approved" else "REJECTED"
    atomic_write_yaml(cs_path, cs)
    return appr


def propose_candidate_allocation(base_dir: str, candidate_id: str, formal_id: str, run_id: str = None) -> dict:
    """S02: Propose Candidate formal ID allocation through unified ChangeSet transaction (never writes Store directly)."""
    cand_path = os.path.join(base_dir, "store", "candidates", f"{candidate_id}.yaml")
    if not os.path.exists(cand_path):
        raise FileNotFoundError(f"Candidate not found: {candidate_id}")
    cand = _load_yaml(cand_path)
    cand_type = (cand.get("payload") or {}).get("candidate_type")
    manifest = load_manifest(base_dir)
    rules_version = manifest.get("rules_version", "v1.0")
    idem_key = f"ALLOC|{candidate_id}|{formal_id}|{rules_version}"
    if not run_id:
        run_id = f"RUN-ALLOC-{_short_hash(idem_key + str(time.time()))}"

    run_dir = os.path.join(base_dir, "runs", run_id)
    os.makedirs(run_dir, exist_ok=True)
    cs = {
        "run_id": run_id,
        "raw_ref": {"raw_id": f"CAND-ALLOC-{candidate_id}", "raw_version_id": "v1", "content_sha256": _short_hash(idem_key)},
        "is_simulated": bool(cand.get("is_simulated", False)),
        "idempotency_key": idem_key,
        "idempotency_hit": False,
        "base_manifest_id": manifest["manifest_id"],
        "rules_version": rules_version,
        "status": "PROPOSED",
        "diff_summary": {"status_changed": 1},
        "operations": [{
            "diff_type": "status_changed",
            "operation": "allocate_id",
            "model": "Candidate",
            "target_id": candidate_id,
            "candidate_type": cand_type,
            "formal_id": formal_id,
        }],
        "affected_entity_ids": [],
        "affected_study_ids": [],
        "affected_case_ids": [],
        "review_required": True,
        "high_risk_reasons": [f"candidate_allocate_id:{candidate_id}->{formal_id}"],
        "validation_errors": [],
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    cs["changeset_content_hash"] = compute_changeset_content_hash(cs)
    atomic_write_yaml(os.path.join(run_dir, "changeset.yaml"), cs)
    return cs


def commit_run(
    base_dir: str,
    run_id: str,
    approval_id: str = None,
    simulate_mid_commit_failure: bool = False,
    simulate_index_failure: bool = False,
) -> dict:
    run_dir = os.path.join(base_dir, "runs", run_id)
    cs_path = os.path.join(run_dir, "changeset.yaml")
    cs = _load_yaml(cs_path)
    store_dir = os.path.join(base_dir, "store")
    indexes_dir = os.path.join(base_dir, "indexes")

    # K3-F01 State machine checks
    if cs["status"] == "NO_CHANGE" or cs.get("idempotency_hit"):
        return {"run_id": run_id, "status": "NO_CHANGE", "committed": False}

    if cs["status"] in ("BLOCKED", "REJECTED", "FAILED", "ROLLED_BACK", "COMMITTED"):
        raise PermissionError(f"[INVALID_STATE] Cannot commit ChangeSet in state '{cs['status']}'")

    if cs["status"] == "PROPOSED" or not cs.get("validated_at"):
        raise PermissionError(f"[VALIDATION_REQUIRED] ChangeSet {run_id} must complete validate before commit")

    # S01: Independently verify validation.json & recompute high-risk operations (never trust cs.review_required or cs.status)
    current_cs_hash = compute_changeset_content_hash(cs)
    val_path = os.path.join(run_dir, "validation.json")
    if not os.path.exists(val_path):
        cs["status"] = "BLOCKED"
        atomic_write_yaml(cs_path, cs)
        raise PermissionError(f"[VALIDATION_REQUIRED] Missing independent validation record for {run_id}")
    with open(val_path, "r", encoding="utf-8") as vf:
        val_rec = json.load(vf)
    if val_rec.get("run_id") != run_id or val_rec.get("errors") or val_rec.get("status") not in ("PENDING_REVIEW", "VALIDATED") or val_rec.get("changeset_content_hash") != current_cs_hash:
        cs["status"] = "BLOCKED"
        atomic_write_yaml(cs_path, cs)
        raise PermissionError(f"[VALIDATION_TAMPERED] Independent validation mismatch or blocked for {run_id}")

    _assert_store_baseline(base_dir, cs, load_manifest(base_dir))
    verify_correction_evidence(base_dir, cs)
    recomputed_risks = evaluate_operations_risk(cs.get("operations", []))
    needs_approval = len(recomputed_risks) > 0
    has_valid_approval = False

    appr_path = os.path.join(run_dir, "approval.yaml")
    if os.path.exists(appr_path):
        appr = _load_yaml(appr_path)
        if (
            appr.get("run_id") == run_id
            and appr.get("decision") == "approved"
            and bool(appr.get("reviewer"))
            and appr.get("changeset_content_hash") == current_cs_hash
            and appr.get("base_manifest_id") == cs["base_manifest_id"]
            and (not approval_id or appr.get("approval_id") == approval_id)
        ):
            has_valid_approval = True

    if needs_approval and not has_valid_approval:
        cs["status"] = "BLOCKED"
        atomic_write_yaml(cs_path, cs)
        raise PermissionError(
            f"[APPROVAL_REQUIRED] Run {run_id} blocked by independent risk check ({recomputed_risks}); valid approval.yaml required"
        )

    staging_dir = os.path.join(run_dir, "staging")
    if os.path.exists(staging_dir):
        shutil.rmtree(staging_dir)
    os.makedirs(staging_dir, exist_ok=True)
    staged_rel_paths = _build_staged_updates(base_dir, cs, staging_dir, has_valid_approval=has_valid_approval)
    backup_dir = os.path.join(run_dir, "backup")

    # K3-F02: Acquire atomic exclusive lock, THEN re-read & check current manifest
    with WriterLock(store_dir):
        manifest = load_manifest(base_dir)

        # K3-F04: Production Store must reject simulated data
        if manifest.get("store_environment", "production") == "production" and cs.get("is_simulated"):
            cs["status"] = "BLOCKED"
            atomic_write_yaml(cs_path, cs)
            raise PermissionError(f"[SIMULATED_DATA_REJECTED] Simulated ChangeSet {run_id} rejected by production Store")

        if cs["idempotency_key"] in manifest.get("idempotency_ledger", {}):
            cs["status"] = "NO_CHANGE"
            cs["idempotency_hit"] = True
            atomic_write_yaml(cs_path, cs)
            return {"run_id": run_id, "status": "NO_CHANGE", "committed": False}

        if cs["base_manifest_id"] != manifest["manifest_id"]:
            raise RuntimeError(
                f"[MANIFEST_CONFLICT] Base {cs['base_manifest_id']} != current {manifest['manifest_id']}"
            )

        _assert_store_baseline(base_dir, cs, manifest)
        verify_correction_evidence(base_dir, cs)
        backup_files(store_dir, staged_rel_paths, backup_dir, indexes_dir=indexes_dir)
        try:
            for idx, rel in enumerate(staged_rel_paths):
                if simulate_mid_commit_failure and idx == max(0, len(staged_rel_paths) - 1):
                    raise RuntimeError("[SIMULATED_MID_COMMIT_FAILURE] Simulated I/O failure during atomic commit")
                src = os.path.join(staging_dir, rel)
                dst = os.path.join(store_dir, rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)

            # K3-F02: Build indexes inside the same commit boundary BEFORE updating manifest!
            if simulate_index_failure:
                raise RuntimeError("[SIMULATED_INDEX_FAILURE] Simulated index build failure inside commit boundary")
            build_pilot_indexes(base_dir)

            new_manifest_id = f"MAN-{run_id}"
            history = list(manifest.get("manifest_history", []))
            history.append({
                "manifest_id": manifest["manifest_id"],
                "committed_at": manifest.get("committed_at"),
                "store_digest": manifest.get("store_digest"),
            })
            ledger = dict(manifest.get("idempotency_ledger", {}))
            ledger[cs["idempotency_key"]] = run_id

            new_manifest = {
                "manifest_id": new_manifest_id,
                "baseline_version": manifest.get("baseline_version", "K2.1-FINAL"),
                "rules_version": manifest.get("rules_version", "v1.0"),
                "store_environment": manifest.get("store_environment", "production"),
                "parent_manifest_id": manifest["manifest_id"],
                "committed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "last_run_id": run_id,
                "store_counts": compute_store_counts(store_dir),
                "store_digest": compute_store_digest(store_dir),
                "idempotency_ledger": ledger,
                "manifest_history": history,
                "rollback_history": manifest.get("rollback_history", []),
            }
            atomic_write_yaml(os.path.join(store_dir, "manifest.yaml"), new_manifest)
        except Exception:
            restore_from_backup(store_dir, backup_dir, indexes_dir=indexes_dir)
            cs["status"] = "FAILED"
            cs["recovery_state"] = "restored_to_pre_commit"
            cs["retryable"] = True
            atomic_write_yaml(cs_path, cs)
            raise

    cs["status"] = "COMMITTED"
    cs["committed_manifest_id"] = new_manifest["manifest_id"]
    atomic_write_yaml(cs_path, cs)
    result = {
        "run_id": run_id,
        "status": "COMMITTED",
        "committed_manifest_id": new_manifest["manifest_id"],
        "staged_files": staged_rel_paths,
        "store_counts": new_manifest["store_counts"],
    }
    _write_json(os.path.join(run_dir, "commit_result.json"), result)
    return result


def rollback_run(base_dir: str, run_id: str, reason: str) -> dict:
    run_dir = os.path.join(base_dir, "runs", run_id)
    cs_path = os.path.join(run_dir, "changeset.yaml")
    cs = _load_yaml(cs_path)
    if cs.get("status") != "COMMITTED":
        raise RuntimeError(f"[ROLLBACK_INVALID] Run {run_id} is not in COMMITTED state (status={cs.get('status')})")

    store_dir = os.path.join(base_dir, "store")
    indexes_dir = os.path.join(base_dir, "indexes")
    backup_dir = os.path.join(run_dir, "backup")

    with WriterLock(store_dir):
        manifest = load_manifest(base_dir)
        # K3-F02: Only allow rolling back the current HEAD commit!
        if cs.get("committed_manifest_id") != manifest.get("manifest_id"):
            raise RuntimeError(
                f"[NON_HEAD_ROLLBACK_REJECTED] Run {run_id} manifest {cs.get('committed_manifest_id')} "
                f"is not current HEAD {manifest.get('manifest_id')}"
            )

        restore_from_backup(store_dir, backup_dir, indexes_dir=indexes_dir)
        rb_seq = len(manifest.get("rollback_history", [])) + 1
        rb_manifest_id = f"MAN-RB-{run_id}-{rb_seq:02d}"
        history = list(manifest.get("manifest_history", []))
        history.append({
            "manifest_id": manifest["manifest_id"],
            "committed_at": manifest.get("committed_at"),
            "store_digest": manifest.get("store_digest"),
        })
        rb_hist = list(manifest.get("rollback_history", []))
        rb_hist.append({
            "rolled_back_run_id": run_id,
            "rolled_back_manifest_id": cs.get("committed_manifest_id"),
            "new_manifest_id": rb_manifest_id,
            "reason": reason,
            "rolled_back_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        })
        ledger = dict(manifest.get("idempotency_ledger", {}))
        ledger.pop(cs["idempotency_key"], None)

        new_manifest = {
            "manifest_id": rb_manifest_id,
            "baseline_version": manifest.get("baseline_version", "K2.1-FINAL"),
            "rules_version": manifest.get("rules_version", "v1.0"),
            "store_environment": manifest.get("store_environment", "production"),
            "parent_manifest_id": manifest["manifest_id"],
            "committed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "last_run_id": run_id,
            "store_counts": compute_store_counts(store_dir),
            "store_digest": compute_store_digest(store_dir),
            "idempotency_ledger": ledger,
            "manifest_history": history,
            "rollback_history": rb_hist,
        }
        build_pilot_indexes(base_dir)
        atomic_write_yaml(os.path.join(store_dir, "manifest.yaml"), new_manifest)

    cs["status"] = "ROLLED_BACK"
    cs["rollback_manifest_id"] = rb_manifest_id
    cs["rollback_reason"] = reason
    atomic_write_yaml(cs_path, cs)
    return {
        "run_id": run_id,
        "status": "ROLLED_BACK",
        "rollback_manifest_id": rb_manifest_id,
        "store_counts": new_manifest["store_counts"],
    }


def propose_operations_changeset(
    base_dir: str,
    operations: list,
    raw_ref: dict,
    is_simulated: bool = False,
    run_id: str = None,
    affected_entity_ids: list = None,
    affected_study_ids: list = None,
    affected_case_ids: list = None,
) -> dict:
    """Propose a structured ChangeSet (Entity/Study/Relation/Fact/Event/Candidate ops) through the unified transaction gate."""
    manifest = load_manifest(base_dir)
    rules_version = manifest.get("rules_version", "v1.0")
    idem_key = f"OPS|{raw_ref.get('raw_id')}|{raw_ref.get('raw_version_id', 'v1')}|{rules_version}|{raw_ref.get('content_sha256')}"

    if not run_id:
        run_id = f"RUN-{_short_hash(idem_key + str(time.time()))}"

    run_dir = os.path.join(base_dir, "runs", run_id)
    os.makedirs(run_dir, exist_ok=True)

    if idem_key in manifest.get("idempotency_ledger", {}):
        prev_run = manifest["idempotency_ledger"][idem_key]
        cs = {
            "run_id": run_id,
            "raw_ref": raw_ref,
            "is_simulated": is_simulated,
            "idempotency_key": idem_key,
            "idempotency_hit": True,
            "previous_committed_run": prev_run,
            "base_manifest_id": manifest["manifest_id"],
            "rules_version": rules_version,
            "status": "NO_CHANGE",
            "diff_summary": {"no_change": 1},
            "operations": [],
            "affected_entity_ids": [],
            "affected_study_ids": [],
            "affected_case_ids": [],
            "review_required": False,
            "high_risk_reasons": [],
            "validation_errors": [],
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        cs["changeset_content_hash"] = compute_changeset_content_hash(cs)
        atomic_write_yaml(os.path.join(run_dir, "changeset.yaml"), cs)
        return cs

    risks = evaluate_operations_risk(operations)
    cs = {
        "run_id": run_id,
        "raw_ref": raw_ref,
        "is_simulated": is_simulated,
        "idempotency_key": idem_key,
        "idempotency_hit": False,
        "base_manifest_id": manifest["manifest_id"],
        "rules_version": rules_version,
        "status": "PROPOSED" if operations else "NO_CHANGE",
        "diff_summary": {"new_fact": len(operations)},
        "operations": operations,
        "affected_entity_ids": sorted(set(affected_entity_ids or [])),
        "affected_study_ids": sorted(set(affected_study_ids or [])),
        "affected_case_ids": sorted(set(affected_case_ids or [])),
        "review_required": len(risks) > 0,
        "high_risk_reasons": risks,
        "validation_errors": [],
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    cs["changeset_content_hash"] = compute_changeset_content_hash(cs)
    atomic_write_yaml(os.path.join(run_dir, "changeset.yaml"), cs)
    return cs
