#!/usr/bin/env python3
"""Offline contract tests for AI client and scoring fallback."""
import os
import sys
import unittest
import json
import tempfile
import urllib.error
from io import BytesIO
from email.message import Message
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import ai_client

class AIClientContractTests(unittest.TestCase):
    def setUp(self):
        ai_client.reset_provider_state_for_tests()

    def test_disabled_without_credentials(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(ai_client.configured())
            with self.assertRaisesRegex(RuntimeError,"AI disabled"):
                ai_client.chat_json("system", {"items":[]})

    def test_enabled_when_key_and_model_present(self):
        with patch.dict(os.environ, {"AI_API_KEY":"test-key","AI_MODEL":"test-model"}, clear=True):
            self.assertTrue(ai_client.configured())
            self.assertEqual(ai_client._base_url(), "https://api.openai.com/v1")

    def test_gemini_key_uses_gemini_endpoint_and_default_model(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY":"test-gemini-key"}, clear=True):
            self.assertTrue(ai_client.configured())
            self.assertEqual(ai_client._api_key(), "test-gemini-key")
            self.assertEqual(ai_client._model(), "gemini-3.5-flash-lite")
            self.assertEqual(ai_client._base_url(), "https://generativelanguage.googleapis.com/v1beta/openai")

    def test_explicit_generic_key_does_not_get_misrouted_to_gemini(self):
        with patch.dict(os.environ, {"AI_API_KEY":"test-key","GEMINI_API_KEY":"test-gemini-key","AI_MODEL":"test-model"}, clear=True):
            self.assertEqual(ai_client._base_url(), "https://api.openai.com/v1")


    def test_daily_quota_wins_over_mixed_rpm_error_details(self):
        detail = "You exceeded your current quota. Requests per minute and requests per day limits were exceeded; check your plan and billing details."
        self.assertTrue(ai_client._is_hard_quota_exhaustion(429, detail))
        self.assertFalse(ai_client._is_hard_quota_exhaustion(429, "Generate requests per minute exceeded"))


    def test_hard_daily_quota_stops_without_retry(self):
        with patch.dict(os.environ, {
            "GEMINI_API_KEY": "test-key",
            "AI_MIN_REQUEST_INTERVAL": "0",
            "AI_MAX_REQUESTS_PER_RUN": "80"
        }, clear=True):
            ai_client._REQUEST_COUNT = 0
            ai_client._LAST_REQUEST_AT = 0.0
            body = b'{"error":{"message":"You exceeded your current quota, please check your plan and billing details"}}'
            headers = Message()
            error = urllib.error.HTTPError(
                "https://example.invalid/chat/completions", 429,
                "Too Many Requests", headers, BytesIO(body)
            )
            with patch("urllib.request.urlopen", side_effect=error) as request, patch("time.sleep"):
                with self.assertRaises(ai_client.AIQuotaExhausted):
                    ai_client.chat_json("system", {"items": []})
                self.assertEqual(request.call_count, 1, "hard quota exhaustion must not retry")
                self.assertEqual(ai_client._REQUEST_COUNT, 1)

    def test_gemini_hard_quota_falls_back_to_groq_once(self):
        with patch.dict(os.environ, {
            "GEMINI_API_KEY": "test-gemini-key",
            "GROQ_API_KEY": "test-groq-key",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GROQ_MODEL": "openai/gpt-oss-120b",
            "AI_MIN_REQUEST_INTERVAL": "0",
            "AI_MAX_REQUESTS_PER_RUN": "10",
        }, clear=True):
            body = b'{"error":{"message":"You exceeded your current quota, please check your plan and billing details"}}'
            headers = Message()
            quota_error = urllib.error.HTTPError(
                "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
                429, "Too Many Requests", headers, BytesIO(body)
            )
            response = unittest.mock.Mock()
            response.__enter__.return_value.read.return_value = json.dumps({
                "model": "openai/gpt-oss-120b",
                "choices": [{"message": {"content": '{"ok": true}'}}],
            }).encode("utf-8")
            with patch("urllib.request.urlopen", side_effect=[quota_error, response]) as request:
                result = ai_client.chat_json("system", {"items": []})
            self.assertEqual(result, {"ok": True})
            self.assertEqual(request.call_count, 2)
            self.assertIn("generativelanguage.googleapis.com", request.call_args_list[0].args[0].full_url)
            self.assertIn("api.groq.com", request.call_args_list[1].args[0].full_url)
            self.assertEqual(ai_client.last_provider_info()["provider"], "Groq")
            self.assertEqual(ai_client._REQUEST_COUNT, 2)

    def test_shared_budget_survives_process_counter_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            budget_file = Path(tmp) / "shared-budget.json"
            budget_file.write_text(json.dumps({"count": 1}), encoding="utf-8")
            with patch.dict(os.environ, {
                "AI_API_KEY": "test-key",
                "AI_MODEL": "test-model",
                "AI_MIN_REQUEST_INTERVAL": "0",
                "AI_MAX_REQUESTS_PER_RUN": "1",
                "AI_REQUEST_BUDGET_FILE": str(budget_file),
            }, clear=True):
                # Simulate a new translation Python process with a fresh local counter.
                ai_client._REQUEST_COUNT = 0
                with patch("urllib.request.urlopen") as request:
                    with self.assertRaises(ai_client.AIRequestBudgetExceeded):
                        ai_client.chat_json("system", {"items": []})
                    request.assert_not_called()
                persisted = json.loads(budget_file.read_text(encoding="utf-8"))
                self.assertEqual(persisted["count"], 1)
        ai_client._REQUEST_COUNT = 0

    def test_shared_budget_missing_or_corrupt_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing-budget.json"
            with patch.dict(os.environ, {
                "AI_API_KEY": "test-key",
                "AI_MODEL": "test-model",
                "AI_MAX_REQUESTS_PER_RUN": "3",
                "AI_REQUEST_BUDGET_FILE": str(missing),
            }, clear=True), patch("urllib.request.urlopen") as request:
                ai_client._REQUEST_COUNT = 0
                with self.assertRaises(ai_client.AIRequestBudgetExceeded):
                    ai_client.chat_json("system", {"items": []})
                request.assert_not_called()
            corrupt = Path(tmp) / "corrupt-budget.json"
            corrupt.write_text("not-json", encoding="utf-8")
            with patch.dict(os.environ, {
                "AI_API_KEY": "test-key",
                "AI_MODEL": "test-model",
                "AI_MAX_REQUESTS_PER_RUN": "3",
                "AI_REQUEST_BUDGET_FILE": str(corrupt),
            }, clear=True), patch("urllib.request.urlopen") as request:
                with self.assertRaises(ai_client.AIRequestBudgetExceeded):
                    ai_client.chat_json("system", {"items": []})
                request.assert_not_called()
        ai_client._REQUEST_COUNT = 0

    def test_request_budget_prevents_extra_provider_calls(self):
        with patch.dict(os.environ, {
            "AI_API_KEY": "test-key", "AI_MODEL": "test-model",
            "AI_MIN_REQUEST_INTERVAL": "0", "AI_MAX_REQUESTS_PER_RUN": "1"
        }, clear=True):
            ai_client._REQUEST_COUNT = 1
            with patch("urllib.request.urlopen") as request:
                with self.assertRaises(ai_client.AIRequestBudgetExceeded):
                    ai_client.chat_json("system", {"items": []})
                request.assert_not_called()
        ai_client._REQUEST_COUNT = 0

if __name__=="__main__":
    unittest.main()
