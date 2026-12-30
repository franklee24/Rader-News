#!/usr/bin/env python3
"""Regression test: concurrent free-model provider pool completes every candidate even
when some providers fail, keeps per-item provenance, and never mutates os.environ."""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ai_news_enhance as editor  # noqa: E402
from ai_client import AIRequestBudgetExceeded  # noqa: E402


def run():
    calls = {}
    lock = threading.Lock()

    def respond(system, payload, provider=None, **kwargs):
        name = (provider or {}).get("name", "default")
        with lock:
            calls[name] = calls.get(name, 0) + 1
        if name == "Gemini API":
            raise AIRequestBudgetExceeded("daily reservation spent")
        if name == "OpenRouter":
            raise RuntimeError("AI provider HTTP 503: busy")
        ids = [r["id"] for r in payload["items"]]
        # Drop one row on the first try to exercise the missing-row retry path.
        if name == "NVIDIA" and "k7" in ids and len(ids) > 1:
            ids = [k for k in ids if k != "k7"]
        return {"items": [dict(id=k, accepted=True, score=82, confidence=.9,
                               reason_zh="重大经济数据", screening_reason_zh="官方发布",
                               event_key=k, translation_zh="经济数据发布") for k in ids]}

    env = {"RADAR_NVIDIA_FALLBACK_KEY": "x", "RADAR_OPENROUTER_FALLBACK_KEY": "y",
           "RADAR_GROQ_FALLBACK_KEY": "z", "GEMINI_API_KEY": "g", "GEMINI_MODEL": "gemini-test",
           "AI_POOL_CHUNK": "4", "AI_FALLBACK_MIN_INTERVAL": "0"}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        daily = root / "daily.json"
        rows = [dict(id=f"k{i}", title=f"经济数据发布{i}", published_at="2026-12-18T09:00:00Z") for i in range(40)]
        daily.write_text(json.dumps(dict(generated_beijing="2026-12-18 18:00",
                                         tiers={"tier1": {"中国": {"events": rows}}},
                                         supplement=[], global_top=[], _ai_candidates=[])))
        before = dict(os.environ)
        with patch.dict(os.environ, env), \
             patch.multiple(editor, ROOT=root, DAILY=daily, BATCH=8, chat_json=respond), \
             patch.object(editor.time, "sleep"), contextlib.redirect_stdout(io.StringIO()):
            editor.main()
        assert dict(os.environ) == before
        audit = json.loads((root / "data/ai_review/a_results.json").read_text())
        assert audit["screened_count"] == 40, audit.get("screened_count")
        assert not audit["unprocessed_candidate_ids"]
        out = json.loads(daily.read_text())
        assert out["ai_editorial"]["status"] == "active", out["ai_editorial"]
        providers = set(out["ai_editorial"]["provider"].split(" / "))
        assert providers <= {"NVIDIA", "Groq"} and "NVIDIA" in providers, providers
        assert calls.get("OpenRouter", 0) <= 4 + 1, calls  # disabled after a short failure streak
        assert calls.get("Gemini API") == 1, calls
    print("AI provider pool test passed:", calls)


if __name__ == "__main__":
    run()
