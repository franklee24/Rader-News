#!/usr/bin/env python3
"""Fail-closed validation for AI scoring and foreign-title translation before publication."""
import json
import re
from pathlib import Path

DAILY = Path("data/daily.json")


def displayed_events(data):
    rows = []
    for tier in data.get("tiers", {}).values():
        for country in tier.values():
            rows.extend(country.get("events", []))
    rows.extend(data.get("global_top", []))
    rows.extend(data.get("supplement", []))
    rows.extend(data.get("ai_news", []))
    unique = {}
    for event in rows:
        if isinstance(event, dict):
            key = str(event.get("id") or event.get("url") or event.get("title") or id(event))
            unique[key] = event
    return list(unique.values())


def is_english(title):
    title = str(title or "").strip()
    if not title or re.search(r"[\u3400-\u9fff]", title):
        return False
    letters = len(re.findall(r"[A-Za-z]", title))
    return letters >= 8 and letters / max(1, len(re.sub(r"\s+", "", title))) >= 0.45


def usable_translation(title, translated):
    title, translated = str(title or "").strip(), str(translated or "").strip()
    if not translated or translated == title or not re.search(r"[\u3400-\u9fff]", translated):
        return False
    if len(re.findall(r"[\u3400-\u9fff]", translated)) >= 4 and len(translated) >= 5:
        return True
    return len(translated) >= min(8, max(1, round(len(title) * 0.18)))


def main():
    data = json.loads(DAILY.read_text(encoding="utf-8"))
    events = displayed_events(data)
    if not events:
        raise SystemExit("AI PIPELINE GATE FAILED: no displayed events to validate")

    missing_score = []
    for event in events:
        assessment = event.get("ai_assessment")
        accepted = bool(isinstance(assessment, dict) and assessment.get("accepted") is True)
        try:
            score = float(assessment.get("proposed_score")) if isinstance(assessment, dict) else -1
        except (TypeError, ValueError):
            score = -1
        reason = str(assessment.get("reason_zh") or "").strip() if isinstance(assessment, dict) else ""
        if not accepted or not 0 <= score <= 100 or not reason:
            missing_score.append(event.get("title") or event.get("id") or "(untitled)")

    missing_translation = [
        event.get("title") or event.get("id") or "(untitled)"
        for event in events
        if is_english(event.get("title")) and not usable_translation(event.get("title"), event.get("title_zh"))
    ]

    editorial = data.get("ai_editorial") or {}
    print(f"AI_PIPELINE_AUDIT displayed={len(events)} scored_valid={len(events)-len(missing_score)} translation_required={sum(1 for e in events if is_english(e.get('title')))} translation_valid={sum(1 for e in events if is_english(e.get('title')) and usable_translation(e.get('title'), e.get('title_zh')))}")
    print(f"AI_EDITORIAL_STATUS={editorial.get('status')} candidate_count={editorial.get('candidate_count')} scored_count={editorial.get('scored_count')} failed_batches={editorial.get('failed_batches')}")

    if missing_score or missing_translation or editorial.get("status") != "active":
        if missing_score:
            print(f"AI scoring missing/invalid for {len(missing_score)} displayed events; examples: {missing_score[:10]}")
        if missing_translation:
            print(f"Chinese translation missing/invalid for {len(missing_translation)} foreign titles; examples: {missing_translation[:10]}")
        raise SystemExit("AI PIPELINE GATE FAILED: do not publish an edition with incomplete AI scoring or translation")
    print("AI PIPELINE GATE PASSED: every displayed event has accepted AI scoring and every foreign headline has a usable Chinese translation.")


if __name__ == "__main__":
    main()
