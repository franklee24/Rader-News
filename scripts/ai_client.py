#!/usr/bin/env python3
"""OpenAI-compatible AI client with bounded cross-provider failover.

Provider order is explicit: custom AI_API_KEY (when both key and model are set),
Gemini API, Groq, then OpenRouter. Hard quota exhaustion disables that provider
for the remainder of this process so every batch does not waste another request.
No credential values are ever logged.
"""
import json
import os
import urllib.request
import urllib.error
import time
from pathlib import Path
from urllib.parse import urlsplit

class AIQuotaExhausted(RuntimeError):
    """No configured provider could accept a request due to quota exhaustion."""

class AIRequestBudgetExceeded(RuntimeError):
    """Local/shared AI request safety budget reached."""

_MIN_REQUEST_INTERVAL = max(0.0, float(os.getenv("AI_MIN_REQUEST_INTERVAL", "10.0")))
_LAST_REQUEST_AT = 0.0
_REQUEST_COUNT = 0
_DISABLED_PROVIDERS = set()
_LAST_PROVIDER_INFO = {}

def _request_budget():
    try:
        return max(1, int(os.getenv("AI_MAX_REQUESTS_PER_RUN", "80")))
    except (TypeError, ValueError):
        return 80

def _reserve_request_slot():
    """Reserve every HTTP attempt from the process or shared workflow budget."""
    global _REQUEST_COUNT
    budget = _request_budget()
    budget_file = os.getenv("AI_REQUEST_BUDGET_FILE")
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
                    str(payload.get("reason") or "Daily AI quota-day budget already reserved; no API calls allowed.")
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

def _all_providers():
    """Return configured providers with provider-specific model names and endpoints."""
    providers = []
    generic_key = os.getenv("AI_API_KEY")
    generic_model = os.getenv("AI_MODEL")
    if generic_key and generic_model:
        providers.append({
            "name": "custom OpenAI-compatible API", "key": generic_key,
            "base_url": (os.getenv("AI_API_BASE_URL") or "https://api.openai.com/v1").rstrip("/"),
            "model": generic_model, "env_name": "custom",
        })
    gemini_key = os.getenv("GEMINI_API_KEY")
    if gemini_key:
        providers.append({
            "name": "Gemini API", "key": gemini_key,
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
            "model": os.getenv("GEMINI_MODEL") or "gemini-3.5-flash-lite",
            "env_name": "gemini",
        })
    groq_key = os.getenv("GROQ_API_KEY")
    if groq_key:
        providers.append({
            "name": "Groq", "key": groq_key,
            "base_url": "https://api.groq.com/openai/v1",
            "model": os.getenv("GROQ_MODEL") or "openai/gpt-oss-120b",
            "env_name": "groq",
        })
    openrouter_key = os.getenv("OPENROUTER_API_KEY")
    if openrouter_key:
        providers.append({
            "name": "OpenRouter", "key": openrouter_key,
            "base_url": (os.getenv("OPENROUTER_API_BASE_URL") or "https://openrouter.ai/api/v1").rstrip("/"),
            "model": os.getenv("OPENROUTER_MODEL") or "openrouter/free",
            "env_name": "openrouter",
        })
    return providers

def _providers():
    return [p for p in _all_providers() if p["name"] not in _DISABLED_PROVIDERS]

def configured():
    # Credentials that were disabled by hard quota still count as configured: the caller
    # must receive AIQuotaExhausted rather than misreporting that credentials are absent.
    return bool(_all_providers())

def _api_key():
    providers = _providers() or _all_providers()
    return providers[0]["key"] if providers else None

def _model():
    providers = _providers() or _all_providers()
    return providers[0]["model"] if providers else None

def _base_url():
    providers = _providers() or _all_providers()
    return providers[0]["base_url"] if providers else "https://api.openai.com/v1"

def last_provider_info():
    """Describe the last successful request without exposing credentials."""
    return dict(_LAST_PROVIDER_INFO)

def reset_provider_state_for_tests():
    """Reset process-local state; only used by offline contract tests."""
    global _LAST_REQUEST_AT, _REQUEST_COUNT, _LAST_PROVIDER_INFO
    _LAST_REQUEST_AT = 0.0
    _REQUEST_COUNT = 0
    _LAST_PROVIDER_INFO = {}
    _DISABLED_PROVIDERS.clear()

def _is_hard_quota_exhaustion(code, detail):
    if code != 429:
        return False
    text = str(detail or "").lower().replace("-", "_").replace(" ", "_")
    hard_quota = any(marker in text for marker in (
        "you_exceeded_your_current_quota", "check_your_plan_and_billing",
        "per_day", "perday", "requests_per_day", "daily_request",
        "daily_quota", "billing", "limit: 0"
    ))
    if hard_quota:
        return True
    rate_limited = any(marker in text for marker in (
        "per_minute", "perminute", "requests_per_minute", "rpm", "tokens_per_minute", "tpm"
    ))
    return not rate_limited

def _decode_json_response(data):
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("AI provider returned no choices")
    message = choices[0].get("message", {})
    content = message.get("content", "")
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    content = str(content).strip()
    if content.startswith("```"):
        content = content.strip("``").strip()
        if content.lower().startswith("json"):
            content = content[4:].strip()
    result = json.loads(content)
    if not isinstance(result, dict):
        raise RuntimeError("AI provider response must be a JSON object")
    return result

def chat_json(system_prompt, user_payload, max_tokens=3000, timeout=45):
    """Call configured provider(s), failing over on quota/provider errors."""
    global _LAST_REQUEST_AT, _LAST_PROVIDER_INFO
    providers = _providers()
    if not providers:
        if _all_providers():
            disabled = ", ".join(sorted(_DISABLED_PROVIDERS))
            raise AIQuotaExhausted("All configured AI providers are disabled after quota exhaustion: " + disabled)
        raise RuntimeError("AI disabled: configure GEMINI_API_KEY, GROQ_API_KEY, OPENROUTER_API_KEY, or AI_API_KEY plus AI_MODEL")
    failures = []
    quota_failures = []
    for provider in providers:
        data = None
        provider_error = None
        body = {
            "model": provider["model"],
            "temperature": 0,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)}
            ]
        }
        headers = {
            "Authorization": "Bearer " + provider["key"],
            "Content-Type": "application/json",
            "User-Agent": "Radar-News/AI-quality"
        }
        if provider["env_name"] == "openrouter":
            headers["HTTP-Referer"] = os.getenv("OPENROUTER_HTTP_REFERER", "https://franklee24.github.io/Rader-News/")
            headers["X-Title"] = "Radar-News"
        req = urllib.request.Request(
            provider["base_url"] + "/chat/completions",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST"
        )
        for attempt in range(5):
            _reserve_request_slot()
            wait_for = _MIN_REQUEST_INTERVAL - (time.monotonic() - _LAST_REQUEST_AT)
            if wait_for > 0:
                time.sleep(wait_for)
            _LAST_REQUEST_AT = time.monotonic()
            try:
                with urllib.request.urlopen(req, timeout=timeout) as response:
                    data = json.loads(response.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                detail = exc.read(4000).decode("utf-8", "replace")
                provider_error = "AI provider %s HTTP %s: %s" % (provider["name"], exc.code, detail[:1000])
                if _is_hard_quota_exhaustion(exc.code, detail):
                    _DISABLED_PROVIDERS.add(provider["name"])
                    quota_failures.append(provider_error[:900])
                    print("AI_PROVIDER_DISABLED provider=%s reason=hard_quota; trying next configured provider" % provider["name"])
                    break
                if exc.code not in (408, 429, 500, 502, 503, 504) or attempt == 4:
                    failures.append(provider_error[:900])
                    break
                retry_after = exc.headers.get("Retry-After")
                try:
                    delay = min(60.0, max(1.0, float(retry_after))) if retry_after else min(60.0, 2.0 ** attempt * 2)
                except (TypeError, ValueError):
                    delay = min(60.0, 2.0 ** attempt * 2)
                time.sleep(delay)
            except (TimeoutError, urllib.error.URLError, OSError) as exc:
                provider_error = "AI provider %s network error: %s" % (provider["name"], str(exc)[:300])
                if attempt == 4:
                    failures.append(provider_error[:900])
                    break
                time.sleep(min(30.0, 2.0 ** attempt))
        if data is None:
            if provider_error and not any(provider_error.startswith("AI provider %s HTTP" % provider["name"]) and provider["name"] in _DISABLED_PROVIDERS for _ in [0]):
                if provider_error not in failures and not any(provider_error in q for q in quota_failures):
                    failures.append(provider_error[:900])
            continue
        try:
            result = _decode_json_response(data)
        except Exception as exc:
            failures.append("AI provider %s returned invalid JSON: %s" % (provider["name"], str(exc)[:300]))
            continue
        actual_model = str(data.get("model") or provider["model"])
        _LAST_PROVIDER_INFO = {"provider": provider["name"], "model": actual_model, "base_url": provider["base_url"]}
        print("AI_PROVIDER_SELECTED provider=%s model=%s endpoint=%s" % (
            provider["name"], actual_model, urlsplit(provider["base_url"]).hostname or "configured"))
        if failures or quota_failures:
            print("AI_PROVIDER_FALLBACK selected=%s model=%s previous_provider_failures=%d previous_quota_failures=%d" % (
                provider["name"], actual_model, len(failures), len(quota_failures)))
        return result
    if quota_failures:
        detail = " | ".join(quota_failures + failures)[:1800]
        raise AIQuotaExhausted("All usable AI providers exhausted or failed after quota exhaustion; " + detail)
    raise RuntimeError("All configured AI providers failed: " + " | ".join(failures)[:1800])
