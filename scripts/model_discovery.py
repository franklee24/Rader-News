#!/usr/bin/env python3
"""Dynamic model discovery and ordered fallback lists for free OpenAI-compatible APIs.

Vendors frequently retire or rotate free-tier model IDs (e.g. HTTP 404 'Function id ...
not found' on NVIDIA NIM). Querying GET {base_url}/models at runtime and cascading across
multiple candidate models prevents a single deprecated model ID from halting production.
"""
import json
import os
import urllib.error
import urllib.request

NVIDIA_PRIORITY_MODELS = (
    "nvidia/nemotron-3.5-super-vl-120b-a12b",
    "nvidia/nemotron-3.5-lightning-30b-a3b",
    "nvidia/nemotron-3-ultra-550b-a55b",
    "nvidia/nemotron-3-super-120b-a12b",
    "qwen/qwen4-35b-a3b",
    "qwen/qwen3.5-397b-a17b",
    "meta/llama-3.3-70b-instruct",
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "z-ai/glm-5.3-flash",
    "deepseek-ai/deepseek-v4.1-flash",
)

OPENROUTER_PRIORITY_FREE_MODELS = (
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "nvidia/nemotron-3.5-super-vl:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "meta-llama/llama-3.3-70b-instruct:free",
    "qwen/qwen3-coder:free",
    "openai/gpt-oss-120b:free",
)

_EXCLUDED_MARKERS = (
    "embed", "rerank", "guard", "reward", "parse", "ocr", "asr", "tts",
    "diffusion", "flux", "sdxl", "whisper", "riva", "safety", "shield",
    "moderation", "bge-", "e5-", "clip", "detector", "segment", "audio",
    "voice", "speech", "image", "video", "decision-", "bolt-e4b",
)

_PREFERRED_FAMILY_MARKERS = (
    "nemotron", "qwen", "llama", "deepseek", "glm", "gpt-oss", "mistral", "gemma",
)


def is_usable_chat_model(model_id, free_only=False):
    mid = str(model_id or "").strip()
    if not mid:
        return False
    if free_only and not mid.endswith(":free"):
        return False
    low = mid.lower()
    if any(marker in low for marker in _EXCLUDED_MARKERS):
        return False
    return True


def is_model_not_found_error(message):
    """True when the error indicates a retired/unavailable model ID rather than auth or quota."""
    low = str(message or "").lower()
    return (
        "http 404" in low
        or "http 410" in low
        or "function id" in low
        or "function not found" in low
        or "model not found" in low
        or "does not exist" in low
        or "decommissioned" in low
        or "no longer available" in low
    )


def fetch_live_models(base_url, api_key, timeout=10):
    """Return deduplicated model IDs from GET {base_url}/models, or [] on any failure."""
    if not base_url or not api_key or os.getenv("RADAR_DISABLE_MODEL_DISCOVERY") == "1":
        return []
    url = base_url.rstrip("/") + "/models"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": "Bearer " + api_key,
            "User-Agent": "Radar-News/model-discovery",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, json.JSONDecodeError, ValueError):
        return []
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    seen = set()
    ids = []
    for row in rows:
        mid = str((row or {}).get("id") or "").strip() if isinstance(row, dict) else ""
        if mid and mid not in seen:
            seen.add(mid)
            ids.append(mid)
    return ids


def discover_models(base_url, api_key, priority, free_only=False, limit=10, live_ids=None, timeout=10):
    """Return ordered candidate model IDs combining live /models output with priority defaults."""
    if live_ids is None:
        live_ids = fetch_live_models(base_url, api_key, timeout=timeout)
    live_set = {m for m in live_ids if is_usable_chat_model(m, free_only=free_only)}

    ordered = []
    seen = set()

    def add(mid):
        if mid and mid not in seen and is_usable_chat_model(mid, free_only=free_only):
            seen.add(mid)
            ordered.append(mid)

    if live_set:
        # Prefer priority models confirmed live by the vendor right now.
        for mid in priority:
            if mid in live_set:
                add(mid)
        # Then append other strong chat families returned live.
        for mid in live_ids:
            if mid in live_set and any(fam in mid.lower() for fam in _PREFERRED_FAMILY_MARKERS):
                add(mid)
    # Always append remaining priority fallbacks in case /models is stale, incomplete, or offline.
    for mid in priority:
        add(mid)

    return ordered[:max(1, int(limit))]
