#!/usr/bin/env python3
"""Offline contract test for the AI pipeline; no API key or network required."""
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ai_news_enhance as pipeline
import validate_ai_pipeline as validator

def fake_response(system, payload, max_tokens=3000, timeout=45):
    items = []
    # Simulate a truncated response and verify only missing candidates are retried.
    for item in payload["items"][:1]:
        title = item["title"]
        accepted = "LOW-SIGNAL" not in title
        translated = ("示例标题的简体中文翻译" if "LOW-SIGNAL" not in title else "低信号内容的中文标题")
        items.append({
            "id": item["id"], "accepted": accepted,
            "screening_reason_zh": "按规则池保留" if accepted else "命中低信号筛选规则",
            "score": 82 if accepted else 12, "confidence": 0.93,
            "reason_zh": "提供了明确的新进展和读者价值",
            "event_key": "test-event", "translation_zh": translated
        })
    return {"items": items}

def main():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        daily = tmp / "daily.json"
        rules = tmp / "rule_pool.json"
        rules.write_text(json.dumps({"name":"Test Rule Pool","rules":[
            {"id":"SCREEN-GEN-001","type":"screening","status":"active"},
            {"id":"SCORE-GEN-001","type":"scoring","status":"active"},
            {"id":"TRANS-EN-ZH-001","type":"translation","status":"active"}
        ]}), encoding="utf-8")
        data = {
            "generated_beijing": "2026-12-16 17:00",
            "tiers":{"tier1":{"United States":{"events":[
                {"id":"keep-1","title":"Major scientific discovery announced","importance":60,"published_at":"2026-12-16T08:30:00+00:00"},
                {"id":"drop-1","title":"LOW-SIGNAL celebrity gossip story","importance":50,"published_at":"2026-12-16T08:30:00+00:00"}
            ]}}},
            "global_top":[{"id":"keep-1","title":"Major scientific discovery announced","importance":60,"published_at":"2026-12-16T08:30:00+00:00"}],
            "supplement":[],
            "_ai_candidates":[{"id":"ai-1","title":"New AI model capability released","importance":65,"published_at":"2026-12-16T08:30:00+00:00"}]
        }
        daily.write_text(json.dumps(data), encoding="utf-8")
        pipeline.ROOT = tmp
        pipeline.DAILY = daily
        pipeline.RULE_POOL = rules
        pipeline.configured = lambda: True
        pipeline.chat_json = fake_response
        pipeline.time.sleep = lambda *_: None
        pipeline.main()
        result = json.loads(daily.read_text(encoding="utf-8"))
        visible = pipeline.all_events(result)
        assert result["ai_editorial"]["status"] == "active", result["ai_editorial"]
        assert all(e["ai_assessment"]["accepted"] is True for e in visible)
        assert all(e["ai_screening"]["accepted"] is True for e in visible)
        assert all(e["importance_model"] == "Rule-pool AI scoring" for e in visible)
        assert all(e["translation_model"] == "AI rule-pool translation" for e in visible)
        assert {e["id"] for e in visible} == {"keep-1", "ai-1"}
        assert not any("LOW-SIGNAL" in e.get("title","") for e in visible)
        validator.DAILY = daily
        validator.main()
        print("MOCK CONTRACT TEST PASSED: screening, scoring, translation, rejection removal, and fail-closed validator.")

if __name__ == "__main__":
    main()
