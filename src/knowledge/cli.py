import argparse
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from knowledge.adapters.pilot_migrator import migrate_pilot_input
from knowledge.adapters.queue_processor import build_unified_queue
from knowledge.changeset.manager import (
    approve_run,
    commit_run,
    propose_candidate_allocation,
    propose_run,
    rollback_run,
    validate_run,
)
from knowledge.compiler.orchestrator import compile_knowledge
from knowledge.indexes.builder import build_pilot_indexes
from knowledge.ops import (
    generate_daily_digest,
    generate_weekly_report,
    get_ops_status,
    get_pending_reviews,
    ingest_batch,
)
from knowledge.store.manifest_manager import init_manifest
from knowledge.validation.validate_k1 import validate_store


def main():
    parser = argparse.ArgumentParser(description="SCI Radar Knowledge CLI (K2.1, K3 Incremental & K4 Compiler)")
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_build = subparsers.add_parser("build-index", help="Build unified JSONL indexes from store/")
    p_build.add_argument("--scope", choices=["pilot", "full"], default="pilot")

    p_audit = subparsers.add_parser("audit", help="Run deterministic validation checks")
    p_audit.add_argument("--scope", choices=["pilot", "full"], default="pilot")
    p_audit.add_argument("--snapshots-dir", default=None, help="Optional override for snapshots root directory")

    p_mig = subparsers.add_parser("migrate", help="Execute idempotent migration from structured input")
    p_mig.add_argument("--input", default=None, help="Path to migration input JSON")
    p_mig.add_argument("--target-dir", default=None, help="Target knowledge base directory")

    # K3 commands
    subparsers.add_parser("init-manifest", help="Initialize versioned store/manifest.yaml from K2.1 Final baseline")
    subparsers.add_parser("queue-status", help="Build and inspect unified K3 processing queue (76 + 51 items)")

    p_prop = subparsers.add_parser("propose", help="Ingest RawEvidencePackage and propose a ChangeSet")
    p_prop.add_argument("--input", required=True, help="Path to RawEvidencePackage JSON or directory (content.md + meta.yaml)")
    p_prop.add_argument("--run-id", default=None, help="Optional explicit run ID")
    p_prop.add_argument("--extracted-by", default="deterministic_parser", help="Extractor identifier")

    p_val = subparsers.add_parser("validate", help="Validate a proposed ChangeSet")
    p_val.add_argument("--run", required=True, help="Run ID to validate")

    p_app = subparsers.add_parser("approve", help="Record human approval or rejection for a ChangeSet")
    p_app.add_argument("--run", required=True, help="Run ID to approve/reject")
    p_app.add_argument("--reviewer", required=True, help="Reviewer name")
    p_app.add_argument("--decision", choices=["approved", "rejected"], default="approved")
    p_app.add_argument("--note", default="", help="Review note")

    p_com = subparsers.add_parser("commit", help="Atomically commit a validated/approved ChangeSet")
    p_com.add_argument("--run", required=True, help="Run ID to commit")
    p_com.add_argument("--approval", default=None, help="Optional explicit approval_id")
    p_com.add_argument("--simulate-mid-commit-failure", action="store_true", help="Simulate mid-commit failure for recovery test")

    p_alloc = subparsers.add_parser("allocate-candidate", help="Propose formal ID allocation for a Candidate object via ChangeSet")
    p_alloc.add_argument("--candidate", required=True, help="Candidate ID")
    p_alloc.add_argument("--formal-id", required=True, help="Formal Entity/Study/Case ID")
    p_alloc.add_argument("--run-id", default=None, help="Optional run ID")

    p_rb = subparsers.add_parser("rollback", help="Rollback a committed ChangeSet via new manifest without deleting history")
    p_rb.add_argument("--run", required=True, help="Run ID to rollback")
    p_rb.add_argument("--reason", required=True, help="Rollback reason")

    # K4 command
    p_comp = subparsers.add_parser("compile", help="Compile read-only knowledge store into Wiki/Timeline/Snapshot/Intelligence")
    p_comp.add_argument("--scope", choices=["pilot", "full"], default="full")
    p_comp.add_argument("--run", default=None, help="Optional ChangeSet run ID for incremental compilation")
    p_comp.add_argument("--entities", nargs="*", default=None, help="Optional entity IDs for pilot compilation")
    p_comp.add_argument("--cases", nargs="*", default=None, help="Optional case IDs for pilot compilation")
    p_comp.add_argument("--studies", nargs="*", default=None, help="Optional study IDs for pilot compilation")
    p_comp.add_argument("--output-dir", default=None, help="Optional custom output directory")
    p_comp.add_argument("--allow-sandbox", action="store_true", help="Allow compiling into sandbox output directory")
    p_comp.add_argument("--simulate-compile-failure", action="store_true", help="Simulate failure before atomic publish")

    # K5 ops commands
    p_ops = subparsers.add_parser("ops", help="K5 daily operations entrypoint (manual-only)")
    ops_sub = p_ops.add_subparsers(dest="ops_command", required=True)
    ops_sub.add_parser("status", help="Inspect current store, manifest, runs, and wiki status")
    ops_sub.add_parser("pending-reviews", help="List pending ChangeSets, candidates, historical queues, and open conflicts")
    p_ing = ops_sub.add_parser("ingest-batch", help="Run manual propose -> validate (and optional low-risk commit) batch")
    p_ing.add_argument("--input-dir", default=None, help="Directory containing RawEvidencePackage JSON files or subdirs")
    p_ing.add_argument("--inputs", nargs="*", default=None, help="Explicit list of RawEvidencePackage paths")
    p_ing.add_argument("--auto-commit-low-risk", action="store_true", help="Commit only non-high-risk VALIDATED ChangeSets")
    p_ing.add_argument("--compile-on-commit", action="store_true", help="Run incremental compile after low-risk commit")
    p_ing.add_argument("--output-dir", default=None, help="Optional compile output dir")
    p_ing.add_argument("--allow-sandbox", action="store_true", help="Allow sandbox compile output")
    p_dd = ops_sub.add_parser("daily-digest", help="Generate daily change digest")
    p_dd.add_argument("--output", default=None, help="Optional markdown output file path")
    p_wr = ops_sub.add_parser("weekly-report", help="Generate weekly progress and risk report")
    p_wr.add_argument("--output", default=None, help="Optional markdown output file path")

    args = parser.parse_args()
    base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

    if args.command == "build-index":
        counts = build_pilot_indexes(base_dir)
        print(json.dumps({"action": "build-index", "scope": args.scope, "counts": counts}, ensure_ascii=False, indent=2))
    elif args.command == "audit":
        snap_dir = args.snapshots_dir if args.snapshots_dir is not None else base_dir
        report = validate_store(base_dir, snapshots_base_dir=snap_dir, scope=args.scope)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if report["status"] != "PASSED":
            sys.exit(1)
    elif args.command == "migrate":
        input_path = args.input or os.path.join(base_dir, "imports/pilot_migration_input.json")
        target_dir = args.target_dir or base_dir
        report = migrate_pilot_input(target_dir, input_path)
        print(json.dumps({"action": "migrate", "summary": report["summary"], "total_processed": report["total_processed"]}, ensure_ascii=False, indent=2))
    elif args.command == "init-manifest":
        m = init_manifest(base_dir)
        print(json.dumps({"action": "init-manifest", "manifest_id": m["manifest_id"], "store_counts": m["store_counts"]}, ensure_ascii=False, indent=2))
    elif args.command == "queue-status":
        q = build_unified_queue(base_dir)
        print(json.dumps({
            "action": "queue-status",
            "total_items": q["total_items"],
            "candidate_facts_count": q["candidate_facts_count"],
            "pending_sources_count": q["pending_sources_count"],
        }, ensure_ascii=False, indent=2))
    elif args.command == "propose":
        cs = propose_run(base_dir, args.input, run_id=args.run_id, extracted_by=args.extracted_by)
        print(json.dumps({"action": "propose", "run_id": cs["run_id"], "status": cs["status"], "diff_summary": cs["diff_summary"], "review_required": cs["review_required"]}, ensure_ascii=False, indent=2))
    elif args.command == "validate":
        cs = validate_run(base_dir, args.run)
        print(json.dumps({"action": "validate", "run_id": cs["run_id"], "status": cs["status"], "validation_errors": cs["validation_errors"]}, ensure_ascii=False, indent=2))
    elif args.command == "approve":
        appr = approve_run(base_dir, args.run, reviewer=args.reviewer, decision=args.decision, note=args.note)
        print(json.dumps({"action": "approve", **appr}, ensure_ascii=False, indent=2))
    elif args.command == "commit":
        res = commit_run(base_dir, args.run, approval_id=args.approval, simulate_mid_commit_failure=args.simulate_mid_commit_failure)
        print(json.dumps({"action": "commit", **res}, ensure_ascii=False, indent=2))
    elif args.command == "allocate-candidate":
        cs = propose_candidate_allocation(base_dir, args.candidate, args.formal_id, run_id=args.run_id)
        print(json.dumps({"action": "allocate-candidate", "run_id": cs["run_id"], "status": cs["status"]}, ensure_ascii=False, indent=2))
    elif args.command == "rollback":
        res = rollback_run(base_dir, args.run, reason=args.reason)
        print(json.dumps({"action": "rollback", **res}, ensure_ascii=False, indent=2))
    elif args.command == "compile":
        res = compile_knowledge(
            base_dir,
            scope=args.scope,
            run_id=args.run,
            entity_ids=args.entities,
            case_ids=args.cases,
            study_ids=args.studies,
            output_dir=args.output_dir,
            allow_sandbox=args.allow_sandbox,
            simulate_compile_failure=args.simulate_compile_failure,
        )
        print(json.dumps({"action": "compile", **res}, ensure_ascii=False, indent=2))


    elif args.command == "ops":
        if args.ops_command == "status":
            print(json.dumps(get_ops_status(base_dir), ensure_ascii=False, indent=2))
        elif args.ops_command == "pending-reviews":
            print(json.dumps(get_pending_reviews(base_dir), ensure_ascii=False, indent=2))
        elif args.ops_command == "ingest-batch":
            inputs = list(args.inputs or [])
            if args.input_dir:
                for fn in sorted(os.listdir(args.input_dir)):
                    fp = os.path.join(args.input_dir, fn)
                    if fn.endswith(".json") or os.path.isdir(fp):
                        inputs.append(fp)
            res = ingest_batch(
                base_dir,
                inputs,
                auto_commit_low_risk=args.auto_commit_low_risk,
                compile_on_commit=args.compile_on_commit,
                output_dir=args.output_dir,
                allow_sandbox=args.allow_sandbox,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.ops_command == "daily-digest":
            print(json.dumps(generate_daily_digest(base_dir, output_path=args.output), ensure_ascii=False, indent=2))
        elif args.ops_command == "weekly-report":
            print(json.dumps(generate_weekly_report(base_dir, output_path=args.output), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
