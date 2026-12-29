#!/usr/bin/env python3
"""Acceptance and contract tests for automated B Gemini multi-turn dialog & elastic country caps."""
import datetime as dt
import json
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import apply_chatgpt_review as importer
import gemini_dialog_review as dialog
from ai_news_enhance import select_country_events
from gemini_sheet import check_quality, restore, signature

ROOT = Path(__file__).resolve().parents[1]


class TestGeminiDialogAndElasticCaps(unittest.TestCase):
    def test_t01_edition_window_boundaries(self):
        build = runpy.run_path(str(ROOT / "scripts" / "build_daily.py"))
        bounds = build["edition_bounds"]
        bj = dt.timezone(dt.timedelta(hours=8))

        # 06:00:00 and delayed 07:30 both lock to [yesterday 17:00, today 06:00] (13h)
        s1, e1 = bounds(dt.datetime(2026, 12, 28, 6, 0, 0, tzinfo=bj))
        s2, e2 = bounds(dt.datetime(2026, 12, 28, 7, 30, 0, tzinfo=bj))
        self.assertEqual((s1, e1), (s2, e2))
        self.assertEqual(int((e1 - s1).total_seconds() // 3600), 13)
        self.assertEqual(e1.astimezone(bj).strftime("%Y-%m-%d %H:%M"), "2026-12-28 06:00")

        # 17:00:00 and delayed 17:45 both lock to [today 06:00, today 17:00] (11h)
        s3, e3 = bounds(dt.datetime(2026, 12, 28, 17, 0, 0, tzinfo=bj))
        s4, e4 = bounds(dt.datetime(2026, 12, 28, 17, 45, 0, tzinfo=bj))
        self.assertEqual((s3, e3), (s4, e4))
        self.assertEqual(int((e3 - s3).total_seconds() // 3600), 11)
        self.assertEqual(s3, e1)  # Adjacent windows without overlap or gap

        t_060000 = dt.datetime(2026, 12, 28, 6, 0, 0, tzinfo=bj).astimezone(dt.timezone.utc)
        t_060001 = dt.datetime(2026, 12, 28, 6, 0, 1, tzinfo=bj).astimezone(dt.timezone.utc)
        self.assertTrue(s1 < t_060000 <= e1)
        self.assertFalse(s3 < t_060000 <= e3)
        self.assertFalse(s1 < t_060001 <= e1)
        self.assertTrue(s3 < t_060001 <= e3)

    def test_t04_country_elastic_10_15_to_30_caps(self):
        cfg = json.loads((ROOT / "config" / "country_tiers.json").read_text(encoding="utf-8"))
        all_countries = [c for tier in cfg["tiers"].values() for c in tier]
        self.assertEqual(len(all_countries), 34)
        for c in all_countries:
            self.assertEqual(c["max"], 30, f"{c['name']} max must be 30")

        def make_ev(i, score):
            return {
                "id": f"ev-{i}",
                "title": f"Story {i}",
                "title_zh": f"测试事件标题{i}",
                "published_at": f"2026-12-28T08:{i % 60:02d}:00Z",
                "importance": score,
                "ai_assessment": {"event_key": f"evt-{i}"},
            }

        # 3 items -> stays 3 (no fake padding)
        few = [make_ev(i, 78) for i in range(3)]
        self.assertEqual(len(importer.select_b_country_events(few)), 3)
        self.assertEqual(len(select_country_events(few)), 3)

        # 24 items, only 8 national-major (>=80) and 16 routine/important (62..78) -> capped at normal target 15
        routine_day = [make_ev(i, 83 if i < 8 else 75) for i in range(24)]
        self.assertEqual(len(importer.select_b_country_events(routine_day)), 15)
        self.assertEqual(len(select_country_events(routine_day)), 15)

        # 26 items, 22 national-major (>=80) -> scales dynamically above 15 to 22!
        busy_major_day = [make_ev(i, 85 if i < 22 else 68) for i in range(26)]
        self.assertEqual(len(importer.select_b_country_events(busy_major_day)), 22)
        self.assertEqual(len(select_country_events(busy_major_day)), 22)

        # 45 items, 38 national-major (>=80) -> hard capped at 30!
        extreme_day = [make_ev(i, 88) for i in range(45)]
        self.assertEqual(len(importer.select_b_country_events(extreme_day)), 30)
        self.assertEqual(len(select_country_events(extreme_day)), 30)

    def test_multi_turn_dialog_screening_then_scoring_and_end_to_end_import(self):
        when = "2026-12-28 17:00"
        items = [
            {
                "id": "us-1",
                "title": "Senate passes landmark semiconductor export control bill",
                "summary": "Bipartisan vote advances export rules.",
                "source": "Reuters",
                "url": "https://example.com/us-1",
                "published_at": "2026-12-28T06:30:00Z",
                "country": "美国",
                "tier": "tier1",
                "section": "tier1",
                "category": "科技",
            },
            {
                "id": "us-dup",
                "title": "US Senate approves new chip export legislation",
                "summary": "Same vote reported by second outlet.",
                "source": "BBC World",
                "url": "https://example.com/us-dup",
                "published_at": "2026-12-28T06:40:00Z",
                "country": "美国",
                "tier": "tier1",
                "section": "tier1",
                "category": "科技",
            },
            {
                "id": "ua-1",
                "title": "Ukraine announces winter power grid reconstruction package",
                "summary": "Energy grid resilience program launched.",
                "source": "Associated Press",
                "url": "https://example.com/ua-1",
                "published_at": "2026-12-28T07:10:00Z",
                "country": "乌克兰",
                "tier": "tier3",
                "section": "tier3",
                "category": "能源",
            },
            {
                "id": "expired-1",
                "title": "Old archive report from last month",
                "summary": "Out of window.",
                "source": "Example",
                "url": "https://example.com/old",
                "published_at": "2026-11-01T00:00:00Z",
                "country": "英国",
                "tier": "tier1",
                "section": "tier1",
                "category": "政治",
            },
        ]
        batch_id = importer.batch_id_for([x["id"] for x in items])
        pack = {
            "schema_version": 2,
            "batch_id": batch_id,
            "candidate_count": len(items),
            "generated_beijing": when,
            "meta": {
                "generated_beijing": when,
                "window_hours": 11,
                "source_total": 120,
                "source_ok": 115,
                "tiers": {
                    "tier1": {"美国": {"country": "美国", "code": "US"}, "英国": {"country": "英国", "code": "GB"}},
                    "tier3": {"乌克兰": {"country": "乌克兰", "code": "UA"}},
                },
            },
            "items": items,
        }

        observed_turn_lengths = []
        turn_counter = {"screen": 0, "eval": 0}

        def fake_transport(messages, max_tokens=8192):
            observed_turn_lengths.append(len(messages))
            last_user = messages[-1]["content"]
            if "第1轮对话" in last_user:
                turn_counter["screen"] += 1
                # Intentionally omit row 4 on first turn to verify conversational follow-up recovery!
                return {
                    "screened": [
                        [1, "keep", "us-chip-export-bill", "美国参议院通过芯片出口管制法案，具实质政策影响"],
                        [2, "reject", "us-chip-export-bill", "与第1行参议院芯片法案属同一事件无增量重复报道"],
                        [3, "keep", "ua-grid-package", "乌克兰公布冬季电网重建方案，涉及基础设施安全"],
                    ]
                }, {"prompt_tokens": 900, "completion_tokens": 180, "total_tokens": 1080}
            if "缺少以下" in last_user:
                # Try returning 'keep' on an expired row—validator must enforce 'reject'!
                return {
                    "screened": [
                        [4, "keep", "old-uk-story", "尝试保留过期新闻应被时效规则自动拦截"],
                    ]
                }, {"prompt_tokens": 1100, "completion_tokens": 60, "total_tokens": 1160}
            if "第2轮对话" in last_user:
                turn_counter["eval"] += 1
                # Verify rejected rows 2 and 4 were NOT requested for scoring/translation!
                self.assertIn("[1, 3]", last_user)
                self.assertNotIn("2", last_user.split("待评分翻译行号：")[1].split("\n")[0])
                # Return residual English clause on row 3 first to verify conversational repair turn!
                return {
                    "evaluated": [
                        [1, 88, 0.93, "科技监管", "美国参议院通过半导体出口管制法案", "法案推进将直接影响跨境高端芯片供应链合规要求", []],
                        [3, 79, 0.86, "能源安全", "乌克兰 announces winter power grid package", "冬季电力修复关系民生与工业运转", []],
                    ]
                }, {"prompt_tokens": 1300, "completion_tokens": 210, "total_tokens": 1510}
            if "仍缺有效评分或合规简体中文标题" in last_user:
                return {
                    "evaluated": [
                        [3, 79, 0.86, "能源安全", "乌克兰宣布冬季电网重建一揽子计划", "冬季电力修复直接关系基础设施韧性与民生供应", []],
                    ]
                }, {"prompt_tokens": 1500, "completion_tokens": 110, "total_tokens": 1610}
            raise AssertionError("Unexpected prompt: " + last_user[:200])

        session = dialog.GeminiDialogSession(providers=[], transport=fake_transport)
        response, audit = dialog.run_dialog_review(pack, session=session, sheet_size=50)

        # Conversation history grew across stateful multi-turn dialog (2 -> 4 -> 6 -> 8 messages)
        self.assertEqual(observed_turn_lengths, [2, 4, 6, 8])
        self.assertEqual(audit["kept_count"], 2)
        self.assertEqual(audit["rejected_count"], 2)
        self.assertEqual(audit["http_requests"], 4)

        restored = restore(response, pack)
        check_quality(restored["items"], when, pack)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pack_file = root / "gemini_review_input.json"
            resp_file = root / "gemini_response.json"
            manifest_file = root / "manifest.json"
            a_file = root / "a_results.json"
            out_b = root / "b_daily.json"
            out_br = root / "b_results.json"
            out_cmp = root / "ab_comparison.json"

            pack_file.write_text(json.dumps(pack, ensure_ascii=False), encoding="utf-8")
            resp_file.write_text(json.dumps(response, ensure_ascii=False), encoding="utf-8")
            manifest_file.write_text(json.dumps({
                "schema_version": 1,
                "batch_id": batch_id,
                "candidate_count": len(items),
                "generated_beijing": when,
                "candidate_ids": [x["id"] for x in items],
            }, ensure_ascii=False), encoding="utf-8")
            a_file.write_text(json.dumps({
                "schema_version": 1,
                "variant": "A",
                "batch_id": batch_id,
                "status": "active",
                "candidate_count": len(items),
                "items": [
                    {"id": "us-1", "title": items[0]["title"], "title_zh": "美参院通过芯片法案", "decision": "keep", "score": 84, "category": "科技"},
                    {"id": "us-dup", "title": items[1]["title"], "title_zh": "美参院批准芯片立法", "decision": "reject", "score": 40, "category": "科技"},
                    {"id": "ua-1", "title": items[2]["title"], "title_zh": "乌克兰电网重建计划", "decision": "keep", "score": 76, "category": "能源"},
                    {"id": "expired-1", "title": items[3]["title"], "title_zh": "旧闻", "decision": "reject", "score": 10, "category": "政治"},
                ],
            }, ensure_ascii=False), encoding="utf-8")

            subprocess.run([
                sys.executable, str(ROOT / "scripts" / "apply_chatgpt_review.py"),
                "--input-pack", str(pack_file),
                "--response", str(resp_file),
                "--manifest", str(manifest_file),
                "--a-results", str(a_file),
                "--output", str(out_b),
                "--b-results", str(out_br),
                "--comparison", str(out_cmp),
            ], check=True)

            b_daily = json.loads(out_b.read_text(encoding="utf-8"))
            b_res = json.loads(out_br.read_text(encoding="utf-8"))
            comp = json.loads(out_cmp.read_text(encoding="utf-8"))

            self.assertEqual(b_daily["ai_editorial"]["status"], "manual_gemini_web_review")
            self.assertEqual(b_daily["ai_editorial"]["review_mode"], "automated_gemini_dialog")
            self.assertEqual(b_daily["ai_editorial"]["accepted_count"], 2)
            self.assertEqual(b_daily["ai_editorial"]["scored_count"], 2)
            self.assertEqual(b_res["method"], "automated_gemini_dialog")
            self.assertEqual(comp["status"], "ready")
            self.assertTrue(comp["same_batch"])
            self.assertEqual(comp["matched_count"], 4)
            self.assertEqual(comp["decision_agreement_rate"], 1.0)
            self.assertEqual(comp["mean_absolute_score_delta"], 3.5)


if __name__ == "__main__":
    unittest.main()
