import hashlib
import json
import os
import shutil
import time
import yaml

from knowledge.compiler.intelligence_compiler import compile_entity_intelligence
from knowledge.compiler.loader import load_compiled_knowledge_context
from knowledge.compiler.snapshot_compiler import compile_entity_snapshot
from knowledge.compiler.timeline_compiler import compile_entity_timeline, compile_study_timeline
from knowledge.compiler.wiki_compiler import compile_case_wiki, compile_entity_wiki, compile_study_wiki
from knowledge.store.manifest_manager import compute_store_counts, compute_store_digest, load_manifest
from knowledge.validation.validate_k1 import validate_store

PROTECTED_OUTPUT_SUBDIRS = (
    "store",
    "snapshots",
    "config",
    "runs",
    "indexes",
    "bundles",
    "src",
    "tests",
    "reports",
    "imports",
    ".git",
)


def _compute_dir_digest(directory: str) -> str:
    h = hashlib.sha256()
    if not os.path.exists(directory):
        return ""
    for root, dirs, files in os.walk(directory):
        dirs.sort()
        for fn in sorted(files):
            fp = os.path.join(root, fn)
            rel = os.path.relpath(fp, directory)
            h.update(rel.encode("utf-8"))
            with open(fp, "rb") as f:
                h.update(f.read())
    return h.hexdigest()


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _verify_store_integrity(base_dir: str, ctx: dict) -> None:
    """F02: Pre-compile Store integrity verification (digest, counts, schema/FK/index/projection)."""
    manifest = ctx["manifest"]
    if not manifest or not manifest.get("manifest_id"):
        raise RuntimeError("[STORE_INTEGRITY_FAILED] Missing store/manifest.yaml or manifest_id.")

    store_dir = os.path.join(base_dir, "store")
    expected_digest = manifest.get("store_digest")
    actual_digest = compute_store_digest(store_dir)
    if not expected_digest or actual_digest != expected_digest:
        raise RuntimeError(
            f"[STORE_INTEGRITY_FAILED] Store digest mismatch: manifest={expected_digest} != actual={actual_digest}"
        )

    expected_counts = manifest.get("store_counts") or {}
    actual_counts = compute_store_counts(store_dir)
    if actual_counts != expected_counts:
        raise RuntimeError(
            f"[STORE_INTEGRITY_FAILED] Store counts mismatch: manifest={expected_counts} != actual={actual_counts}"
        )

    check_idx = os.path.isdir(os.path.join(base_dir, "indexes"))
    val_scope = "full" if os.path.isdir(os.path.join(base_dir, "snapshots", "full_docs")) else "pilot"
    check_snaps = os.path.exists(os.path.join(base_dir, "imports", "import_manifest.yaml"))
    report = validate_store(
        base_dir,
        snapshots_base_dir=base_dir,
        check_indexes=check_idx,
        scope=val_scope,
        check_snapshots=check_snaps,
    )
    if report.get("status") != "PASSED":
        raise RuntimeError(
            f"[STORE_INTEGRITY_FAILED] Pre-compile validate_store failed ({report.get('error_count')} errors): "
            f"{report.get('errors', [])[:3]}"
        )


def _validate_compile_output_path(
    base_dir: str,
    output_dir: str,
    store_env: str,
    is_simulated: bool,
    allow_sandbox: bool,
) -> str:
    """F01: Canonicalize output path, enforce protected directory blocklist and output allowlist."""
    real_base = os.path.realpath(base_dir)
    formal_wiki_root = os.path.realpath(os.path.join(real_base, "wiki"))
    wiki_root = os.path.realpath(output_dir) if output_dir else formal_wiki_root

    if wiki_root == real_base:
        raise RuntimeError(
            f"[OUTPUT_PATH_BLOCKED] Refusing to compile into repository root: {wiki_root}"
        )
    for sub in PROTECTED_OUTPUT_SUBDIRS:
        prot = os.path.realpath(os.path.join(real_base, sub))
        if wiki_root == prot or wiki_root.startswith(prot + os.sep):
            raise RuntimeError(
                f"[OUTPUT_PATH_BLOCKED] Refusing to compile into protected directory '{sub}': {wiki_root}"
            )

    is_formal_target = (wiki_root == formal_wiki_root) or wiki_root.startswith(formal_wiki_root + os.sep)
    if (store_env != "production" or is_simulated) and is_formal_target:
        raise RuntimeError(
            f"[RELEASE_GUARD_BLOCKED] Refusing to publish non-production/simulated store "
            f"(store_environment={store_env}) to formal wiki path: {wiki_root}"
        )
    if (store_env != "production" or is_simulated) and not allow_sandbox:
        raise RuntimeError(
            "[RELEASE_GUARD_BLOCKED] Non-production store requires allow_sandbox=True for sandbox output."
        )

    if wiki_root != formal_wiki_root:
        sandbox_wiki_root = os.path.realpath(os.path.join(real_base, "sandbox_wiki"))
        in_repo = wiki_root.startswith(real_base + os.sep)
        if in_repo:
            if not (allow_sandbox and (wiki_root == sandbox_wiki_root or wiki_root.startswith(sandbox_wiki_root + os.sep))):
                raise RuntimeError(
                    f"[OUTPUT_PATH_BLOCKED] Output path {wiki_root} is not in allowlist."
                )
        else:
            if not allow_sandbox:
                raise RuntimeError(
                    f"[OUTPUT_PATH_BLOCKED] External output path {wiki_root} requires allow_sandbox=True."
                )

    return wiki_root


def _validate_incremental_changeset(base_dir: str, run_id: str, manifest: dict) -> dict:
    """C04-1: Incremental compilation only allows valid COMMITTED ChangeSets linked to Manifest."""
    cs_path = os.path.join(base_dir, "runs", run_id, "changeset.yaml")
    if not os.path.exists(cs_path):
        raise FileNotFoundError(f"[CHANGESET_NOT_FOUND] ChangeSet not found for run_id={run_id}: {cs_path}")
    with open(cs_path, "r", encoding="utf-8") as f:
        cs = yaml.safe_load(f) or {}

    status = cs.get("status")
    if status != "COMMITTED":
        raise RuntimeError(
            f"[INVALID_CHANGESET_STATUS] Incremental compile requires COMMITTED ChangeSet, got status={status} for {run_id}"
        )

    committed_mid = cs.get("committed_manifest_id")
    if not committed_mid:
        raise RuntimeError(
            f"[MISSING_MANIFEST_LINK] COMMITTED ChangeSet {run_id} is missing committed_manifest_id"
        )

    head_mid = manifest.get("manifest_id")
    hist_manifest_path = os.path.join(base_dir, "store", "manifests", f"{committed_mid}.yaml")
    if committed_mid != head_mid and not os.path.exists(hist_manifest_path):
        raise RuntimeError(
            f"[MANIFEST_LINK_INVALID] ChangeSet {run_id} committed_manifest_id={committed_mid} does not match HEAD={head_mid} or archived manifests"
        )
    return cs


def _resolve_impacted_targets(ctx: dict, scope: str, run_id: str = None, entity_ids: list = None, case_ids: list = None, study_ids: list = None) -> dict:
    entities = ctx["entities"]
    studies = ctx["studies"]
    cases = ctx["cases"]

    if run_id:
        imp_entities = set()
        imp_studies = set()
        imp_cases = set()
        cs = ctx.get("changeset") or {}
        for op in cs.get("operations", []):
            otype = op.get("object_type") or op.get("model")
            oid = op.get("object_id") or op.get("target_id")
            payload = op.get("payload") or {}
            if otype == "Entity" and oid in entities:
                imp_entities.add(oid)
            elif otype == "Study" and oid in studies:
                imp_studies.add(oid)
                imp_entities.update(ctx["study_to_entities"].get(oid, []))
                imp_cases.update(ctx["study_to_cases"].get(oid, []))
            elif otype == "Case" and oid in cases:
                imp_cases.add(oid)
                imp_entities.update(ctx["case_to_entities"].get(oid, []))
                sid = cases[oid].get("study_id")
                if sid in studies:
                    imp_studies.add(sid)
            elif otype == "Fact":
                sref = payload.get("subject_ref") or ctx["facts"].get(oid, {}).get("subject_ref", "")
                if sref in entities:
                    imp_entities.add(sref)
                elif sref in studies:
                    imp_studies.add(sref)
                    imp_entities.update(ctx["study_to_entities"].get(sref, []))
                elif sref in cases:
                    imp_cases.add(sref)
                    imp_entities.update(ctx["case_to_entities"].get(sref, []))
            elif otype == "Relation":
                fref = payload.get("from_ref") or ctx["relations"].get(oid, {}).get("from_ref", "")
                tref = payload.get("to_ref") or ctx["relations"].get(oid, {}).get("to_ref", "")
                for ref in (fref, tref):
                    if ref in entities:
                        imp_entities.add(ref)
                    elif ref in studies:
                        imp_studies.add(ref)
                        imp_entities.update(ctx["study_to_entities"].get(ref, []))
                    elif ref in cases:
                        imp_cases.add(ref)
                        imp_entities.update(ctx["case_to_entities"].get(ref, []))
            elif otype == "Event":
                ev = payload or ctx["events"].get(oid, {})
                peid = ev.get("primary_entity_id")
                if peid in entities:
                    imp_entities.add(peid)
                for reid in ev.get("related_entity_ids", []):
                    if reid in entities:
                        imp_entities.add(reid)
                sid = ev.get("study_id")
                if sid in studies:
                    imp_studies.add(sid)
                    imp_entities.update(ctx["study_to_entities"].get(sid, []))
                cid = ev.get("case_id")
                if cid in cases:
                    imp_cases.add(cid)
                    imp_entities.update(ctx["case_to_entities"].get(cid, []))
            elif otype == "Evidence":
                # Evidence changes can change a regulatory decision without an event change.
                for ev in ctx["events"].values():
                    if oid not in (ev.get("evidence_ids") or []):
                        continue
                    for eid in [ev.get("primary_entity_id"), *(ev.get("related_entity_ids") or [])]:
                        if eid in entities:
                            imp_entities.add(eid)
                    sid, cid = ev.get("study_id"), ev.get("case_id")
                    if sid in studies:
                        imp_studies.add(sid)
                        imp_entities.update(ctx["study_to_entities"].get(sid, []))
                    if cid in cases:
                        imp_cases.add(cid)
                        imp_entities.update(ctx["case_to_entities"].get(cid, []))
            elif otype == "Conflict":
                cf = payload or ctx["conflicts"].get(oid, {})
                tref = cf.get("target_ref", "")
                if tref in entities:
                    imp_entities.add(tref)
                elif tref in studies:
                    imp_studies.add(tref)
                    imp_entities.update(ctx["study_to_entities"].get(tref, []))
                elif tref in cases:
                    imp_cases.add(tref)
                    imp_entities.update(ctx["case_to_entities"].get(tref, []))
        return {
            "entities": sorted(imp_entities),
            "studies": sorted(imp_studies),
            "cases": sorted(imp_cases),
        }

    if scope == "pilot":
        imp_entities = set(eid for eid in (entity_ids or []) if eid in entities)
        imp_studies = set(sid for sid in (study_ids or []) if sid in studies)
        imp_cases = set(cid for cid in (case_ids or []) if cid in cases)
        for eid in list(imp_entities):
            imp_studies.update(ctx["entity_to_studies"].get(eid, []))
            imp_cases.update(ctx["entity_to_cases"].get(eid, []))
        for cid in list(imp_cases):
            imp_entities.update(ctx["case_to_entities"].get(cid, []))
            sid = cases[cid].get("study_id")
            if sid in studies:
                imp_studies.add(sid)
        for sid in list(imp_studies):
            imp_entities.update(ctx["study_to_entities"].get(sid, []))
            imp_cases.update(ctx["study_to_cases"].get(sid, []))
        return {
            "entities": sorted(imp_entities),
            "studies": sorted(imp_studies),
            "cases": sorted(imp_cases),
        }

    return {
        "entities": sorted(entities.keys()),
        "studies": sorted(studies.keys()),
        "cases": sorted(cases.keys()),
    }


def compile_knowledge(
    base_dir: str,
    scope: str = "full",
    run_id: str = None,
    entity_ids: list = None,
    case_ids: list = None,
    study_ids: list = None,
    output_dir: str = None,
    allow_sandbox: bool = False,
    simulate_compile_failure: bool = False,
    simulate_replace_failure: bool = False,
) -> dict:
    """
    K4.1 Knowledge Compiler Orchestrator.
    - Strictly read-only on store/.
    - Verifies Store integrity before compile.
    - Incremental compile requires valid COMMITTED ChangeSet + Manifest linkage.
    - Canonicalizes output path: simulated/non-production stores can NEVER publish to formal wiki/, even via explicit output_dir.
    - Detects Store/Manifest changes during compile before publish.
    - Atomic staging + replacement failure recovery (restores backup_root on failure).
    """
    store_dir = os.path.join(base_dir, "store")
    store_digest_before = _compute_dir_digest(store_dir)

    ctx = load_compiled_knowledge_context(base_dir)
    _verify_store_integrity(base_dir, ctx)

    manifest = ctx["manifest"]
    manifest_id_before = manifest.get("manifest_id")
    store_env = manifest.get("store_environment", "production")

    wiki_root = _validate_compile_output_path(
        base_dir=base_dir,
        output_dir=output_dir,
        store_env=store_env,
        is_simulated=bool(manifest.get("is_simulated")),
        allow_sandbox=allow_sandbox,
    )

    if run_id:
        ctx["changeset"] = _validate_incremental_changeset(base_dir, run_id, manifest)

    targets = _resolve_impacted_targets(
        ctx, scope=scope, run_id=run_id, entity_ids=entity_ids, case_ids=case_ids, study_ids=study_ids
    )

    staging_root = f"{wiki_root}.staging.{os.getpid()}"
    if os.path.exists(staging_root):
        shutil.rmtree(staging_root)

    try:
        if os.path.exists(wiki_root):
            shutil.copytree(wiki_root, staging_root)
        else:
            os.makedirs(staging_root, exist_ok=True)

        for sd in ["entities", "studies", "cases", "timelines/entities", "timelines/studies", "snapshots", "intelligence"]:
            os.makedirs(os.path.join(staging_root, sd), exist_ok=True)

        citation_index_path = os.path.join(staging_root, "source_citation_index.json")
        if os.path.exists(citation_index_path) and (run_id or scope == "pilot"):
            with open(citation_index_path, "r", encoding="utf-8") as f:
                citation_index = json.load(f)
        else:
            citation_index = {"entities": {}, "studies": {}, "cases": {}, "timelines": {}}

        compiled_counts = {
            "entities": 0,
            "studies": 0,
            "cases": 0,
            "entity_timelines": 0,
            "study_timelines": 0,
            "snapshots_created": 0,
            "snapshots_reused": 0,
            "intelligence": 0,
        }

        for eid in targets["entities"]:
            md, meta = compile_entity_wiki(eid, ctx)
            with open(os.path.join(staging_root, "entities", f"{eid}.md"), "w", encoding="utf-8") as f:
                f.write(md)
            citation_index["entities"][eid] = meta
            compiled_counts["entities"] += 1

            t_md, t_meta = compile_entity_timeline(eid, ctx)
            with open(os.path.join(staging_root, "timelines/entities", f"{eid}_timeline.md"), "w", encoding="utf-8") as f:
                f.write(t_md)
            citation_index["timelines"][eid] = t_meta
            compiled_counts["entity_timelines"] += 1

            snap_res = compile_entity_snapshot(eid, ctx, os.path.join(staging_root, "snapshots"))
            if snap_res["created"]:
                compiled_counts["snapshots_created"] += 1
            else:
                compiled_counts["snapshots_reused"] += 1

            intel_md, intel_meta = compile_entity_intelligence(eid, ctx, snapshot_history=snap_res.get("history"))
            with open(os.path.join(staging_root, "intelligence", f"{eid}_intelligence.md"), "w", encoding="utf-8") as f:
                f.write(intel_md)
            compiled_counts["intelligence"] += 1

        for sid in targets["studies"]:
            md, meta = compile_study_wiki(sid, ctx)
            with open(os.path.join(staging_root, "studies", f"{sid}.md"), "w", encoding="utf-8") as f:
                f.write(md)
            citation_index["studies"][sid] = meta
            compiled_counts["studies"] += 1

            t_md, t_meta = compile_study_timeline(sid, ctx)
            with open(os.path.join(staging_root, "timelines/studies", f"{sid}_timeline.md"), "w", encoding="utf-8") as f:
                f.write(t_md)
            citation_index["timelines"][sid] = t_meta
            compiled_counts["study_timelines"] += 1

        for cid in targets["cases"]:
            md, meta = compile_case_wiki(cid, ctx)
            with open(os.path.join(staging_root, "cases", f"{cid}.md"), "w", encoding="utf-8") as f:
                f.write(md)
            citation_index["cases"][cid] = meta
            compiled_counts["cases"] += 1

        if simulate_compile_failure:
            raise RuntimeError("Simulated compilation failure during staging before atomic publish.")

        with open(citation_index_path, "w", encoding="utf-8") as f:
            json.dump(citation_index, f, ensure_ascii=False, indent=2)

        file_hashes = {}
        for root, dirs, files in os.walk(staging_root):
            dirs.sort()
            for fn in sorted(files):
                if fn == "compile_manifest.yaml":
                    continue
                fp = os.path.join(root, fn)
                rel = os.path.relpath(fp, staging_root)
                file_hashes[rel] = _sha256_file(fp)

        compile_manifest = {
            "compiler_version": "K4-V1.1",
            "compiled_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "scope": "incremental" if run_id else scope,
            "run_id": run_id,
            "input_manifest_id": manifest_id_before,
            "store_environment": store_env,
            "store_digest": store_digest_before,
            "store_counts": {
                "entities": len(ctx["entities"]),
                "studies": len(ctx["studies"]),
                "cases": len(ctx["cases"]),
                "evidence": len(ctx["evidence"]),
                "facts": len(ctx["facts"]),
                "relations": len(ctx["relations"]),
                "events": len(ctx["events"]),
                "conflicts": len(ctx["conflicts"]),
            },
            "impacted_targets": targets,
            "compiled_counts": compiled_counts,
            "total_artifact_files": len(file_hashes),
            "file_hashes": file_hashes,
        }
        with open(os.path.join(staging_root, "compile_manifest.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump(compile_manifest, f, allow_unicode=True, sort_keys=False)

        # C04-5: Detect concurrent Store/Manifest mutation before atomic publish
        store_digest_now = _compute_dir_digest(store_dir)
        manifest_id_now = load_manifest(base_dir).get("manifest_id")
        if store_digest_now != store_digest_before or manifest_id_now != manifest_id_before:
            raise RuntimeError(
                f"[CONCURRENT_STORE_MUTATION] Store or Manifest changed during compile "
                f"(manifest {manifest_id_before}->{manifest_id_now}); aborting publish."
            )

        # C04-4: Atomic publish with recovery on replacement failure
        backup_root = f"{wiki_root}.bak.{os.getpid()}"
        if os.path.exists(backup_root):
            shutil.rmtree(backup_root)
        moved_old_to_backup = False
        try:
            if os.path.exists(wiki_root):
                os.replace(wiki_root, backup_root)
                moved_old_to_backup = True
            if simulate_replace_failure:
                raise RuntimeError("Simulated formal directory replacement failure during atomic publish.")
            os.replace(staging_root, wiki_root)
            if moved_old_to_backup and os.path.exists(backup_root):
                shutil.rmtree(backup_root)
        except Exception:
            if moved_old_to_backup and os.path.exists(backup_root) and not os.path.exists(wiki_root):
                os.replace(backup_root, wiki_root)
            raise

        return {
            "status": "SUCCEEDED",
            "wiki_root": wiki_root,
            "scope": compile_manifest["scope"],
            "run_id": run_id,
            "input_manifest_id": manifest_id_before,
            "store_digest": store_digest_now,
            "compiled_counts": compiled_counts,
            "total_artifact_files": len(file_hashes),
        }
    finally:
        if os.path.exists(staging_root):
            shutil.rmtree(staging_root, ignore_errors=True)
