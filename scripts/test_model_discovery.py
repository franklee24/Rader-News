#!/usr/bin/env python3
"""Offline unit tests for dynamic model discovery and model-not-found detection."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_discovery as md  # noqa: E402


def main():
    live = [
        "nvidia/nemotron-3.5-embed-8b",
        "nvidia/nemotron-3.5-lightning-30b-a3b",
        "nvidia/nemotron-3.5-lightning-30b-a3b",  # duplicate
        "qwen/qwen4-35b-a3b",
        "meta/llama-3.3-70b-instruct",
        "nvidia/nemotron-3.5-decision-8b",
    ]
    out = md.discover_models(
        "https://integrate.api.nvidia.com/v1", "k",
        md.NVIDIA_PRIORITY_MODELS, free_only=False, limit=6, live_ids=live,
    )
    assert out[0] == "nvidia/nemotron-3.5-lightning-30b-a3b", out
    assert "qwen/qwen4-35b-a3b" in out and "meta/llama-3.3-70b-instruct" in out, out
    assert all("embed" not in m and "decision-" not in m for m in out), out
    assert len(out) == len(set(out)) <= 6

    or_live = [
        "openai/gpt-4o",
        "nvidia/nemotron-3.5-super-vl:free",
        "qwen/qwen3-coder:free",
        "meta-llama/llama-3.3-70b-instruct:free",
    ]
    or_out = md.discover_models(
        "https://openrouter.ai/api/v1", "k",
        md.OPENROUTER_PRIORITY_FREE_MODELS, free_only=True, limit=5, live_ids=or_live,
    )
    assert or_out[0] == "nvidia/nemotron-3.5-super-vl:free", or_out
    assert all(m.endswith(":free") for m in or_out), or_out
    assert "openai/gpt-4o" not in or_out

    assert md.is_model_not_found_error('AI provider HTTP 404: {"detail":"Function id xyz not found"}')
    assert md.is_model_not_found_error("Dialog HTTP 410: model decommissioned")
    assert not md.is_model_not_found_error("AI provider HTTP 429: rate limit")
    assert not md.is_model_not_found_error("AI provider HTTP 401: invalid api key")
    print("Model discovery tests passed:", out[:3], or_out[:3])


if __name__ == "__main__":
    main()
