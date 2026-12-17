#!/usr/bin/env python3
"""Merge manual Gemini web-review result parts only when they exactly cover the original candidate batch."""
import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = ROOT / "data" / "ai_review" / "chatgpt_review_manifest.json"
DEFAULT_PARTS = ROOT / "data" / "ai_review" / "response_parts"
DEFAULT_OUTPUT = ROOT / "data" / "ai_review" / "gemini_response.json"

def batch_id_for(ids):
    return hashlib.sha256("\n".join(sorted(str(x) for x in ids)).encode("utf-8")).hexdigest()[:20]

def load_object(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit(f"Invalid JSON in {path.name}: {exc}")
    if not isinstance(value, dict):
        raise SystemExit(f"{path.name}: top-level JSON must be an object")
    return value

def merge(input_path, parts_dir):
    original = load_object(input_path)
    if not isinstance(original, dict) or original.get("schema_version") not in (1, 2):
        raise SystemExit("Original B candidate manifest must use schema_version=1 compact manifest or schema_version=2 full input.")
    if isinstance(original.get("candidate_ids"), list):
        expected_ids = [str(x or "") for x in original["candidate_ids"]]
    elif isinstance(original.get("items"), list):
        expected_items = original["items"]
        expected_ids = [str(x.get("id") or "") for x in expected_items if isinstance(x, dict)]
        if len(expected_ids) != len(expected_items):
            raise SystemExit("Original B candidate manifest contains non-object items.")
    else:
        raise SystemExit("Original B manifest must contain candidate_ids or items.")
    if not expected_ids or any(not key for key in expected_ids) or len(expected_ids) != len(set(expected_ids)):
        raise SystemExit("Original B candidate manifest contains missing or duplicate IDs.")
    if int(original.get("candidate_count", -1)) != len(expected_ids):
        raise SystemExit("Original B manifest candidate_count does not match its ID list.")
    expected_hash = batch_id_for(expected_ids)
    if original.get("batch_id") != expected_hash:
        raise SystemExit("Original B manifest batch_id does not match its stable candidate IDs.")
    part_files = sorted(parts_dir.glob("*.json"))
    if not part_files:
        raise SystemExit(f"No response part JSON files found in {parts_dir}.")
    merged, total_parts, seen_parts = {}, None, set()
    for path in part_files:
        part = load_object(path)
        if part.get("schema_version") != 2:
            raise SystemExit(f"{path.name}: schema_version must be 2.")
        if part.get("batch_id") != expected_hash:
            raise SystemExit(f"{path.name}: batch_id does not match the original candidate batch.")
        if int(part.get("candidate_count", -1)) != len(expected_ids):
            raise SystemExit(f"{path.name}: candidate_count must be the full original count ({len(expected_ids)}).")
        try:
            index = int(part.get("part_index"))
            count = int(part.get("parts_total"))
            declared_count = int(part.get("part_candidate_count", -1))
        except (TypeError, ValueError):
            raise SystemExit(f"{path.name}: part_index, parts_total, and part_candidate_count are required.")
        if count < 1 or index < 1 or index > count:
            raise SystemExit(f"{path.name}: invalid part index/count.")
        if total_parts is None:
            total_parts = count
        if count != total_parts:
            raise SystemExit(f"{path.name}: inconsistent parts_total.")
        if index in seen_parts:
            raise SystemExit(f"Duplicate part_index={index}.")
        seen_parts.add(index)
        rows = part.get("items")
        if not isinstance(rows, list) or declared_count != len(rows) or not rows:
            raise SystemExit(f"{path.name}: part_candidate_count does not match a nonempty items array.")
        part_ids = []
        for item in rows:
            if not isinstance(item, dict):
                raise SystemExit(f"{path.name}: every result must be an object.")
            key = str(item.get("id") or "")
            if not key:
                raise SystemExit(f"{path.name}: missing result ID.")
            if key not in expected_ids:
                raise SystemExit(f"{path.name}: unknown/invented ID {key!r}.")
            if key in merged:
                raise SystemExit(f"{path.name}: duplicate ID across part files: {key!r}.")
            merged[key] = item
            part_ids.append(key)
        if len(part_ids) != len(set(part_ids)):
            raise SystemExit(f"{path.name}: duplicate ID within part.")
        if part.get("part_ids_hash") and part.get("part_ids_hash") != batch_id_for(part_ids):
            raise SystemExit(f"{path.name}: part_ids_hash does not match this part's IDs.")
    expected_indexes = set(range(1, (total_parts or 0) + 1))
    if seen_parts != expected_indexes:
        raise SystemExit(f"Missing part indexes: expected {sorted(expected_indexes)}, got {sorted(seen_parts)}.")
    missing = [key for key in expected_ids if key not in merged]
    if missing:
        raise SystemExit(f"Missing {len(missing)} candidate results; first missing IDs: {missing[:10]}")
    items = [merged[key] for key in expected_ids]
    return {
        "schema_version": 2,
        "batch_id": expected_hash,
        "candidate_count": len(expected_ids),
        "generated_beijing": original.get("generated_beijing") or "",
        "items": items,
    }

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, default=None)
    parser.add_argument("--parts-dir", type=Path, default=DEFAULT_PARTS)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    input_path = args.input
    if input_path is None:
        part_files = sorted(args.parts_dir.glob("*.json"))
        if not part_files:
            raise SystemExit(f"No response part JSON files found in {args.parts_dir}.")
        first = load_object(part_files[0])
        batch_id = str(first.get("batch_id") or "")
        historical = ROOT / "data" / "ai_review" / "manifests" / (batch_id + ".json")
        input_path = historical if historical.exists() else DEFAULT_INPUT
    result = merge(input_path, args.parts_dir)
    print("B_PARTS_MERGE_GATE_PASSED batch_id=%s candidates=%d parts=%d" % (
        result["batch_id"], result["candidate_count"], len(list(args.parts_dir.glob("*.json")))))
    if not args.dry_run:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("Merged response:", args.output)

if __name__ == "__main__":
    main()
