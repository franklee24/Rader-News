"""Run the A entry point against an interrupted review without calling any API."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ai_news_enhance as a


class PartialReviewTests(unittest.TestCase):
    def test_provider_failure_is_audited_without_ranking_baseline_rows(self):
        reviewed = dict(id="reviewed", title="市场发布新数据", importance=10,
                        published_at="2026-12-18T09:00:00Z")
        missing = dict(id="unreviewed", title="未经审核的高分新闻", importance=999,
                       published_at="2026-12-18T09:00:00Z")
        snapshot = {
            "generated_beijing": "2026-12-18 18:00",
            "tiers": {"tier1": {"中国": {"events": [reviewed, missing]}}},
            "supplement": [missing], "global_top": [missing], "_ai_candidates": [missing],
        }

        def model_response(_system, payload, **_kwargs):
            if len(payload["items"]) == 1:
                raise RuntimeError("AI provider HTTP 429: fixture transient limit")
            return {"items": [{
                "id": "reviewed", "accepted": True, "score": 85, "confidence": 0.9,
                "reason_zh": "官方披露关键数据", "screening_reason_zh": "重要经济数据",
                "event_key": "market-release", "translation_zh": reviewed["title"],
            }]}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            daily = root / "data" / "daily.json"
            daily.write_text(json.dumps(snapshot), encoding="utf-8")
            log = io.StringIO()
            with patch.multiple(a, ROOT=root, DAILY=daily, BATCH=2), \
                 patch.object(a, "configured", return_value=True), \
                 patch.object(a, "chat_json", side_effect=model_response), \
                 patch.object(a.time, "sleep"), contextlib.redirect_stdout(log):
                with self.assertRaisesRegex(SystemExit, "incomplete AI results"):
                    a.main()
            edited = json.loads(daily.read_text())
            audit = json.loads((root / "data" / "ai_review" / "a_results.json").read_text())
            self.assertEqual(edited["ai_editorial"]["status"], "partial")
            self.assertEqual({e["id"] for e in a.all_events(edited)}, {"reviewed"})
            self.assertEqual(audit["unprocessed_candidate_ids"], ["unreviewed"])
            self.assertEqual(audit["candidate_count"], 2)
            self.assertEqual(audit["screened_count"], 1)
            self.assertIn("HTTP 429", audit["errors"][0])
            self.assertIn("AI_PIPELINE_RESULT status=partial", log.getvalue())


if __name__ == "__main__":
    unittest.main()
