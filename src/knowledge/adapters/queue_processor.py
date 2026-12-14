import json
import os


def build_unified_queue(base_dir: str) -> dict:
    """
    K3-07: Connect 76 candidate facts and 51 pending_processing sources
    into a single unified processing queue (127 items total).
    Does NOT batch-clear historical Pending items.
    """
    cand_path = os.path.join(base_dir, "imports", "candidate_facts_queue.json")
    pend_path = os.path.join(base_dir, "imports", "pending_processing_queue.json")

    with open(cand_path, "r", encoding="utf-8") as f:
        cand_data = json.load(f)
    with open(pend_path, "r", encoding="utf-8") as f:
        pend_data = json.load(f)

    cand_items = cand_data.get("candidates") or cand_data.get("items") or []
    pend_items = pend_data.get("items") or pend_data.get("queue") or []

    queue_entries = []
    for c in cand_items:
        queue_entries.append({
            "queue_id": f"Q-CAND-{c.get('fact_id', c.get('source_row_id', len(queue_entries) + 1))}",
            "queue_type": "candidate_fact",
            "fact_id": c.get("fact_id"),
            "subject_ref": c.get("subject_ref"),
            "original_verification_status": c.get("original_verification_status", "pending"),
            "status": "queued_pending_evidence",
            "raw_text": c.get("raw_text") or c.get("candidate_value", ""),
        })

    for p in pend_items:
        queue_entries.append({
            "queue_id": f"Q-SRC-{p.get('item_id', p.get('source_id', len(queue_entries) + 1))}",
            "queue_type": "pending_source",
            "source_type": p.get("item_type") or p.get("source_type"),
            "title": p.get("title") or p.get("name", ""),
            "status": p.get("processing_status") or p.get("status", "pending_processing"),
        })

    unified = {
        "queue_version": "K3-UNIFIED-V1.0",
        "total_items": len(queue_entries),
        "candidate_facts_count": len(cand_items),
        "pending_sources_count": len(pend_items),
        "entries": queue_entries,
    }
    out_path = os.path.join(base_dir, "imports", "k3_unified_processing_queue.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(unified, f, ensure_ascii=False, indent=2)
    return unified
