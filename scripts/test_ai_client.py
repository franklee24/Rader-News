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
    def test_blocked_budget_preserves_message_and_disallows_http(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"budget.json"
            path.write_text(json.dumps(dict(count=0, blocked=True, reason="reserved 120/120")))
            with patch.dict(os.environ, {"GROQ_API_KEY":"test","GEMINI_API_KEY":"test","AI_REQUEST_BUDGET_FILE":str(path)}, clear=True), patch("urllib.request.urlopen") as request:
                self.assertEqual(ai_client.provider_name(),"Groq API")
                with self.assertRaisesRegex(ai_client.AIRequestBudgetExceeded,"reserved 120/120"):
                    ai_client.chat_json("system",{"items":[]})
                request.assert_not_called()
                self.assertTrue(json.loads(path.read_text())['blocked'])

    def test_provider_name_matches_endpoint(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY":"test"}, clear=True):
            self.assertEqual(ai_client.provider_name(),"Gemini API")
            os.environ['AI_API_BASE_URL']="https://api.groq.com.example.org/v1"
            self.assertEqual(ai_client.provider_name(),"configured AI API")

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
