#!/usr/bin/env python3
"""Optional OpenAI-compatible client for Radar-News AI translation and editorial scoring.

Enabled only when AI_API_KEY and AI_MODEL are configured. Never silently sends news to
an external service without an explicit repository secret. All callers must retain fallback
behavior when the provider is unavailable.
"""
import json
import os
import threading
import urllib.request
import urllib.error
import time
from pathlib import Path

class AIQuotaExhausted(RuntimeError):
    """Non-retryable provider quota exhaustion (e.g. daily requests/billing limit)."""

class AIRequestBudgetExceeded(RuntimeError):
    """Radar-News safety budget reached; no further provider call is allowed."""

# Keep a conservative margin below the Gemini free-tier RPM limit.
_MIN_REQUEST_INTERVAL = max(0.0, float(os.getenv('AI_MIN_REQUEST_INTERVAL', '10.0')))
_LAST_REQUEST_AT = 0.0
_REQUEST_COUNT = 0
_CLIENT_LOCK = threading.Lock()

def _request_budget():
    try:
        return max(1, int(os.getenv("AI_MAX_REQUESTS_PER_RUN", "80")))
    except (TypeError, ValueError):
        return 80

def _reserve_request_slot(budget_file=None, budget=None, local_counter=True):
    """Reserve one HTTP attempt in either a process-local or shared workflow budget."""
    global _REQUEST_COUNT
    with _CLIENT_LOCK:
        budget = int(budget) if budget else _request_budget()
        budget_file = budget_file or os.getenv("AI_REQUEST_BUDGET_FILE")
        if budget_file:
            path = Path(budget_file)
            if not path.exists():
                raise AIRequestBudgetExceeded(
                    "Shared AI request budget file is missing; refusing provider calls until the workflow initializes it."
                )
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if payload.get("blocked"):
                    raise AIRequestBudgetExceeded(
                        str(payload.get("reason") or "Daily Gemini quota-day budget already reserved; no API calls allowed.")
                    )
                count = int(payload.get("count", -1))
            except Exception as exc:
                raise AIRequestBudgetExceeded(
                    "Shared AI request budget file is unreadable; refusing additional provider calls."
                ) from exc
            if count < 0 or count >= budget:
                raise AIRequestBudgetExceeded(
                    "Shared AI request budget reached (%d/%d attempts across pipeline steps)." % (count, budget)
                )
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps({"count": count + 1}), encoding="utf-8")
            tmp.replace(path)
            _REQUEST_COUNT += 1
            return count + 1
        if _REQUEST_COUNT >= budget:
            raise AIRequestBudgetExceeded(
                "AI request safety budget reached (%d attempts); refusing additional provider calls" % budget
            )
        _REQUEST_COUNT += 1
        return _REQUEST_COUNT

def _is_hard_quota_exhaustion(code, detail):
    if code != 429:
        return False
    text = str(detail or "").lower().replace("-", "_").replace(" ", "_")
    # If the provider reports a daily/billing exhaustion alongside an RPM violation,
    # the hard quota takes precedence: repeated retries cannot restore daily quota.
    hard_quota = any(marker in text for marker in (
        "you_exceeded_your_current_quota", "check_your_plan_and_billing",
        "per_day", "perday", "requests_per_day", "daily_request",
        "daily_quota", "free_models_per_day", "billing", "limit:_0", "limit:0",
        "insufficient_quota", "quota_exceeded_for_day", "neurons_per_day",
        "you_have_used_up", "daily_free_allocation",
    ))
    if hard_quota:
        return True
    rate_limited = any(marker in text for marker in (
        "per_minute", "perminute", "requests_per_minute", "rpm",
        "tokens_per_minute", "tpm", "per_second", "rps",
        "rate_limit", "too_many_requests", "try_again_in", "temporarily_rate_limited",
    ))
    if rate_limited:
        return False
    return False

def configured():
    # Supports generic OpenAI-compatible, Groq, or dedicated Gemini credentials.
    return bool((os.getenv("AI_API_KEY") or os.getenv("GROQ_API_KEY") or os.getenv("GEMINI_API_KEY")) and _model())

def _api_key():
    # Explicit generic credentials take precedence; otherwise prefer Groq, then Gemini.
    return os.getenv("AI_API_KEY") or os.getenv("GROQ_API_KEY") or os.getenv("GEMINI_API_KEY")

def _model():
    return (os.getenv("AI_MODEL") or os.getenv("GEMINI_MODEL") or
            ("openai/gpt-oss-120b" if os.getenv("GROQ_API_KEY") and not os.getenv("AI_API_KEY") else
             ("gemini-3.5-flash-lite" if os.getenv("GEMINI_API_KEY") and not os.getenv("AI_API_KEY") and not os.getenv("GROQ_API_KEY") else None)))

def _base_url():
    default = ("https://api.groq.com/openai/v1"
               if os.getenv("GROQ_API_KEY") and not os.getenv("AI_API_KEY")
               else ("https://generativelanguage.googleapis.com/v1beta/openai"
                     if os.getenv("GEMINI_API_KEY") and not os.getenv("AI_API_KEY")
                     else "https://api.openai.com/v1"))
    return (os.getenv("AI_API_BASE_URL") or default).rstrip("/")

_PROVIDER_LAST_REQUEST = {}

def chat_json(system_prompt, user_payload, max_tokens=3000, timeout=45, provider=None):
    """Call an OpenAI-compatible chat-completions endpoint and return parsed JSON.

    ``provider`` optionally pins an explicit endpoint (api_key, base_url, model,
    budget_file, max_requests, min_interval, max_retries, name) so several free
    providers can run concurrently in one process without mutating os.environ.
    """
    if provider is None and not configured():
        raise RuntimeError("AI disabled: configure GEMINI_API_KEY, or AI_API_KEY with AI_MODEL repository secrets")
    if provider:
        model = provider["model"]
        base_url = provider["base_url"].rstrip("/")
        api_key = provider["api_key"]
        budget_file = provider.get("budget_file")
        budget = provider.get("max_requests")
        pace_key = provider.get("name") or base_url
    else:
        model, base_url, api_key = _model(), _base_url(), _api_key()
        budget_file, budget, pace_key = None, None, "__default__"
    body = {
        "model": model,
        "temperature": 0,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)}
        ]
    }
    if base_url.startswith("https://api.groq.com/") and model.startswith("openai/gpt-oss-"):
        body["reasoning_effort"] = "low"
    if base_url.startswith("https://integrate.api.nvidia.com/") and any(
        k in model.lower() for k in ("nemotron", "qwen", "glm", "deepseek")
    ):
        body["chat_template_kwargs"] = {"enable_thinking": False}
    if base_url.startswith("https://openrouter.ai/"):
        if not model.endswith(":free"):
            raise AIRequestBudgetExceeded("Only explicitly free OpenRouter models are allowed")
        body["reasoning"] = {"enabled": False}
    req = urllib.request.Request(
        base_url + "/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + api_key,
            "Content-Type": "application/json",
            "User-Agent": "Radar-News/AI-quality"
        },
        method="POST"
    )
    global _LAST_REQUEST_AT, _REQUEST_COUNT
    data = None
    last_error = None
    try:
        max_retries = max(1, int((provider or {}).get("max_retries") or os.getenv("AI_MAX_RETRIES", "5")))
    except (TypeError, ValueError):
        max_retries = 5
    try:
        interval_value = (provider or {}).get("min_interval")
        if interval_value is None:
            interval_value = os.getenv("AI_MIN_REQUEST_INTERVAL", str(_MIN_REQUEST_INTERVAL))
        min_interval = max(0.0, float(interval_value))
    except (TypeError, ValueError):
        min_interval = _MIN_REQUEST_INTERVAL
    for attempt in range(max_retries):
        # Reserve every HTTP attempt (including retries) from the shared edition budget.
        _reserve_request_slot(budget_file, budget)
        with _CLIENT_LOCK:
            now = time.monotonic()
            target_time = max(now, _PROVIDER_LAST_REQUEST.get(pace_key, 0.0) + min_interval)
            wait_for = target_time - now
            _PROVIDER_LAST_REQUEST[pace_key] = target_time
            _LAST_REQUEST_AT = target_time
        if wait_for > 0:
            time.sleep(wait_for)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                data = json.loads(response.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as exc:
            detail = exc.read(1000).decode("utf-8", "replace")
            last_error = RuntimeError("AI provider HTTP %s: %s" % (exc.code, detail))
            if _is_hard_quota_exhaustion(exc.code, detail):
                raise AIQuotaExhausted(
                    "AI provider reports exhausted daily/project quota or billing limit; "
                    "stopping immediately without retries. Details: %s" % detail[:500]
                ) from exc
            # Authentication, invalid model, and malformed-request errors are not retryable.
            if exc.code not in (408, 429, 500, 502, 503, 504) or attempt == max_retries - 1:
                raise last_error from exc
            retry_after = exc.headers.get("Retry-After")
            try:
                delay = min(60.0, max(1.0, float(retry_after))) if retry_after else min(60.0, 2.0 ** attempt * 2)
            except (TypeError, ValueError):
                delay = min(60.0, 2.0 ** attempt * 2)
            time.sleep(delay)
        except (TimeoutError, urllib.error.URLError, OSError) as exc:
            last_error = RuntimeError("AI provider network error: %s" % str(exc)[:300])
            if attempt == max_retries - 1:
                raise last_error from exc
            time.sleep(min(30.0, 2.0 ** attempt))
    if data is None:
        raise last_error or RuntimeError("AI provider request failed without a response")
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("AI provider returned no choices")
    content = choices[0].get("message", {}).get("content", "")
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    content = str(content).strip()
    if content.startswith("```"):
        content = content.strip("`")
        if content.lower().startswith("json"):
            content = content[4:].strip()
    result = json.loads(content)
    if not isinstance(result, dict):
        raise RuntimeError("AI provider response must be a JSON object")
    return result
