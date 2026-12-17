#!/usr/bin/env python3
"""Offline contract tests for full-batch cloud-chat handoff, import, and A/B comparison."""
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def main():
    prep = load_module("scripts/prepare_chatgpt_review.py", "prepare_review")
    apply = load_module("scripts/apply_chatgpt_review.py", "apply_review")
    editor = load_module("scripts/ai_news_enhance.py", "ai_news_enhance")
    merge_parts = load_module("scripts/merge_chatgpt_review_parts.py", "merge_review_parts")
    sample = {
        "generated_beijing": "2026-11-01 06:00",
        "tiers": {"tier1": {"中国": {"events": [
            {"id": "news-1", "title": "Important policy announcement",
             "url": "https://example.com/news-1", "source": "Example",
             "published_at": "2026-11-01T05:00:00Z", "summary": "A test summary."}
        ]}}},
        "ai_news": [{"id": "news-2", "title": "AI research update",
                     "url": "https://example.com/news-2", "source": "Research Desk",
                     "published_at": "2026-11-01T04:00:00Z"}],
        "_ai_candidates": [{"id": "news-3", "title": "A candidate outside current top lists",
                           "url": "https://example.com/news-3", "source": "Example",
                           "published_at": "2026-11-01T03:00:00Z"}],
    }
    rows = prep.collect(sample)
    assert len(rows) == 3, rows
    assert {x["id"] for x in rows} == {"news-1", "news-2", "news-3"}
    assert editor.batch_id_from_ids(x["id"] for x in rows) == apply.batch_id_for(x["id"] for x in rows), "A and B must hash the exact same stable candidate IDs"
    assert any(x["section"] == "_ai_candidates" for x in rows), "full candidate pool must be exported"

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        response_file = root / "response.json"
        output = root / "b_daily.json"
        b_results = root / "b_results.json"
        comparison = root / "ab_comparison.json"
        a_results = root / "a_results.json"
        rows_out = [
            {"id": "news-1", "title": "Important policy announcement", "summary": "A test summary.",
             "source": "Example", "url": "https://example.com/news-1",
             "published_at": "2026-11-01T05:00:00Z", "country": "中国", "tier": "tier1",
             "section": "tier1", "category": "policy", "decision": "keep", "score": 84,
             "confidence": 0.9, "category_zh": "国际政治", "title_zh": "重要政策公告",
             "screening_reason_zh": "与重大政策相关", "reason_zh": "影响范围较大",
             "event_key": "policy-test", "facts_to_verify": []},
            {"id": "news-2", "title": "A minor sports update", "summary": "A second test.",
             "source": "Example Sports", "url": "https://example.com/news-2",
             "published_at": "2026-11-01T04:00:00Z", "country": "英国", "tier": "tier2",
             "section": "tier2", "category": "sports", "decision": "reject", "score": 18,
             "confidence": 0.88, "category_zh": "社会民生", "title_zh": "一则体育动态",
             "screening_reason_zh": "当前简报价值较低", "reason_zh": "影响范围有限",
             "event_key": "sports-test", "facts_to_verify": []}
        ]
        batch_id = apply.batch_id_for([x["id"] for x in rows_out])
        input_manifest = root / "manifest.json"
        input_manifest.write_text(json.dumps({
            "schema_version": 1, "batch_id": batch_id, "candidate_count": 2,
            "generated_beijing": "2026-11-01 06:00",
            "candidate_ids": [x["id"] for x in rows_out]
        }), encoding="utf-8")
        parts_dir = root / "parts"
        parts_dir.mkdir()
        for index, row in enumerate(rows_out, 1):
            part = {
                "schema_version": 2, "batch_id": batch_id, "candidate_count": 2,
                "generated_beijing": "2026-11-01 06:00", "part_index": index,
                "parts_total": 2, "part_candidate_count": 1,
                "part_ids_hash": merge_parts.batch_id_for([row["id"]]), "items": [row]
            }
            (parts_dir / f"part_{index:03}.json").write_text(json.dumps(part, ensure_ascii=False), encoding="utf-8")
        merged = merge_parts.merge(input_manifest, parts_dir)
        assert merged["batch_id"] == batch_id and merged["candidate_count"] == 2
        assert {x["id"] for x in merged["items"]} == {"news-1", "news-2"}
        incomplete_parts = root / "incomplete_parts"
        incomplete_parts.mkdir()
        (incomplete_parts / "part_001.json").write_text((parts_dir / "part_001.json").read_text(encoding="utf-8"), encoding="utf-8")
        try:
            merge_parts.merge(input_manifest, incomplete_parts)
            raise AssertionError("missing response part must fail closed")
        except SystemExit as exc:
            assert "Missing part indexes" in str(exc)
        response_file.write_text(json.dumps({
            "schema_version": 2, "batch_id": batch_id, "candidate_count": 2,
            "generated_beijing": "2026-11-01 06:00", "items": rows_out
        }, ensure_ascii=False), encoding="utf-8")
        a_results.write_text(json.dumps({
            "schema_version": 1, "variant": "A", "batch_id": batch_id, "status": "active",
            "candidate_count": 2, "items": [
                {"id": "news-1", "title": "Important policy announcement", "title_zh": "重要政策公告",
                 "source": "Example", "published_at": "2026-11-01T05:00:00Z",
                 "decision": "keep", "score": 80, "category": "policy",
                 "screening_reason_zh": "保留", "reason_zh": "影响大"},
                {"id": "news-2", "title": "A minor sports update", "title_zh": "一则体育动态",
                 "source": "Example Sports", "published_at": "2026-11-01T04:00:00Z",
                 "decision": "keep", "score": 25, "category": "sports"}
            ]
        }, ensure_ascii=False), encoding="utf-8")
        cmd = [sys.executable, str(ROOT / "scripts/apply_chatgpt_review.py"),
               "--response", str(response_file), "--manifest", str(input_manifest), "--output", str(output),
               "--b-results", str(b_results), "--comparison", str(comparison),
               "--a-results", str(a_results), "--dry-run"]
        dry = subprocess.run(cmd, check=True, capture_output=True, text=True)
        assert "B_IMPORT_DRY_RUN" in dry.stdout, dry.stdout
        assert not output.exists(), "dry run must not write output"
        cmd.remove("--dry-run")
        subprocess.run(cmd, check=True, capture_output=True, text=True)
        b = json.loads(output.read_text(encoding="utf-8"))
        br = json.loads(b_results.read_text(encoding="utf-8"))
        comp = json.loads(comparison.read_text(encoding="utf-8"))
        assert b["ai_editorial"]["status"] == "manual_chatgpt_review"
        assert br["candidate_count"] == 2 and br["accepted_count"] == 1 and br["rejected_count"] == 1
        assert comp["same_batch"] is True and comp["matched_count"] == 2
        assert comp["items"][0]["score_delta"] in (4, -7)
        # A response that is internally self-consistent but belongs to a stale production batch must not import.
        stale_manifest = json.loads(input_manifest.read_text(encoding="utf-8"))
        stale_manifest["batch_id"] = "stale-batch-id"
        input_manifest.write_text(json.dumps(stale_manifest), encoding="utf-8")
        stale = subprocess.run(cmd[:cmd.index("--dry-run")] + ["--dry-run"], capture_output=True, text=True)
        assert stale.returncode != 0 and "does not match the latest production candidate manifest" in stale.stderr, stale.stderr
        input_manifest.write_text(json.dumps({
            "schema_version": 1, "batch_id": batch_id, "candidate_count": 2,
            "generated_beijing": "2026-11-01 06:00", "candidate_ids": ["news-1", "news-2"]
        }), encoding="utf-8")
        # Tampering with an ID or omitting a row must fail the batch hash check.
        tampered = dict(json.loads(response_file.read_text(encoding="utf-8")))
        tampered["items"] = tampered["items"][:-1]
        with open(response_file, "w", encoding="utf-8") as handle:
            json.dump(tampered, handle, ensure_ascii=False)
        try:
            apply.validate(json.loads(response_file.read_text(encoding="utf-8")))
            raise AssertionError("incomplete candidate output should fail")
        except SystemExit as exc:
            assert "batch_id" in str(exc) or "candidate_count" in str(exc)
    print("PASS: full candidate export, matching A/B batch IDs, safe multipart merge, strict B import, isolated B dataset, and same-batch A/B deltas")

if __name__ == "__main__":
    main()
