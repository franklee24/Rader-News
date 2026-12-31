#!/usr/bin/env python3
"""Regression tests for Radar-News scheduling, watchdog, deploy serialization, and 429 handling."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ai_client  # noqa: E402
import gemini_dialog_review as b_dialog  # noqa: E402


def test_watchdogs_and_checkpoints():
    scheduler = (ROOT / ".github" / "workflows" / "reliable-scheduler.yml").read_text(encoding="utf-8")
    cron_health = (ROOT / ".github" / "workflows" / "cron-health.yml").read_text(encoding="utf-8")
    daily = (ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")

    assert "workflow_dispatch:" in daily
    assert "cron: '0 22,9 * * *'" in daily

    match = re.search(r"(?m)^\s*checkpoints=\(([^)]+)\)", scheduler)
    assert match, "reliable-scheduler checkpoints missing"
    cps = list(map(int, match.group(1).split()))
    assert cps == sorted(set(cps)), f"checkpoints must be sorted and unique: {cps}"
    for required in (360, 375, 480, 510, 540, 1020, 1035):
        assert required in cps, f"missing required Beijing checkpoint {required}: {cps}"

    # Backup cron watchdog must match the actual scheduler dispatch syntax,
    # restart reliable-scheduler if stopped, and verify BOTH A and B data files.
    assert re.search(
        r'gh workflow run daily\.yml --repo (?:"\$REPO"|franklee24/Rader-News) --ref main',
        scheduler,
    ), "scheduler dispatch syntax mismatch"
    assert "Restarted stopped reliable-scheduler chain" in cron_health
    assert "data/daily.json" in cron_health and "data/b_daily.json" in cron_health
    assert "data/daily.json" in scheduler and "data/b_daily.json" in scheduler
    assert "RECOVER_A" in scheduler and "RECOVER_B" in scheduler
    assert "RECOVER_A" in cron_health and "RECOVER_B" in cron_health


def test_rebase_and_pages_serialization():
    for name in ("daily.yml", "a-recover-batch.yml", "b-auto-gemini-dialog.yml"):
        text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        assert "git rebase -X ours" not in text, f"{name} still uses inverted -X ours in git rebase"
        assert "git rebase -X theirs origin/main" in text, f"{name} missing -X theirs rebase"
        assert "group: pages" in text, f"{name} must serialize GitHub Pages deployments"


def test_429_rate_limit_classification():
    # Transient rate limits must NOT permanently disable a provider.
    for msg in (
        "Rate limit reached for model `openai/gpt-oss-120b`",
        "Too Many Requests: temporarily rate-limited upstream",
        "Generate requests per minute exceeded",
        "Please try again in 12s",
    ):
        assert not ai_client._is_hard_quota_exhaustion(429, msg), msg
        assert not b_dialog._is_hard_quota(429, msg), msg

    # True daily/billing exhaustion MUST trigger immediate hard-quota stop.
    for msg in (
        "You exceeded your current quota, please check your plan and billing details",
        "Rate limit exceeded: free-models-per-day",
        "Daily quota exceeded (limit: 0)",
        "insufficient_quota: billing account suspended",
        "AiError: you have used up your daily free allocation",
    ):
        assert ai_client._is_hard_quota_exhaustion(429, msg), msg
        assert b_dialog._is_hard_quota(429, msg), msg


def test_syntax_of_embedded_watchdog_python():
    for name in ("reliable-scheduler.yml", "cron-health.yml"):
        text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        py = text.split("<<'PY'\n")[1].split("\n          PY")[0]
        py = "\n".join(line[10:] if line.startswith("          ") else line for line in py.splitlines())
        compile(py, f"{name}:embedded", "exec")


if __name__ == "__main__":
    test_watchdogs_and_checkpoints()
    test_rebase_and_pages_serialization()
    test_429_rate_limit_classification()
    test_syntax_of_embedded_watchdog_python()
    print("Automation health tests passed: watchdogs, checkpoints, rebase strategy, Pages serialization, and 429 handling verified.")
