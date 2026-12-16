#!/usr/bin/env python3
"""Fail-closed validation of rule-pool AI screening, scoring, and translation."""
import json
import re
from pathlib import Path

DAILY = Path("data/daily.json")

def event_key(event):
    return str(event.get("id") or event.get("url") or event.get("source_url") or event.get("title") or "")

def displayed_events(data):
    rows = []
    for tier in data.get("tiers", {}).values():
        for country in tier.values():
            rows.extend(country.get("events", []))
    for field in ("global_top", "supplement", "ai_news"):
        rows.extend(data.get(field, []))
    unique = {}
    for event in rows:
        if isinstance(event, dict):
            key = event_key(event)
            if key and key not in unique:
                unique[key] = event
    return list(unique.values())

def is_foreign(title):
    title = str(title or "").strip()
    if not title or re.search(r"[\u3400-\u9fff]", title):
        return False
    letters = len(re.findall(r"[A-Za-z]", title))
    return letters >= 8 and letters / max(1, len(re.sub(r"\s+", "", title))) >= 0.45

def usable_translation(title, translated):
    title, translated = str(title or "").strip(), str(translated or "").strip()
    if not translated or translated == title or not re.search(r"[\u3400-\u9fff]", translated):
        return False
    return len(translated) >= 5 and len(re.findall(r"[\u3400-\u9fff]", translated)) >= 3

def main():
    data = json.loads(DAILY.read_text(encoding="utf-8"))
    events = displayed_events(data)
    if not events:
        raise SystemExit("AI PIPELINE GATE FAILED: no displayed events")
    missing_screen, missing_score, missing_translation = [], [], []
    for event in events:
        key = event_key(event)
        screening = event.get("ai_screening")
        assessment = event.get("ai_assessment")
        if not isinstance(screening, dict) or screening.get("accepted") is not True:
            missing_screen.append(key)
        accepted = isinstance(assessment, dict) and assessment.get("accepted") is True
        try:
            score = float(assessment.get("proposed_score")) if isinstance(assessment, dict) else -1
        except (TypeError, ValueError):
            score = -1
        reason = str(assessment.get("reason_zh") or "").strip() if isinstance(assessment, dict) else ""
        if not accepted or not 0 <= score <= 100 or not reason:
            missing_score.append(key)
        if is_foreign(event.get("title")):
            if not usable_translation(event.get("title"), event.get("title_zh")):
                missing_translation.append(key)
            if event.get("translation_model") != "AI rule-pool translation":
                missing_translation.append(key + " (no AI provenance)")
    editorial = data.get("ai_editorial") or {}
    print("AI_PIPELINE_AUDIT displayed=%d screened=%d scored=%d foreign_translation_valid=%d" %
          (len(events), len(events)-len(missing_screen), len(events)-len(missing_score),
           sum(1 for e in events if is_foreign(e.get("title")) and usable_translation(e.get("title"),e.get("title_zh")))))
    print("AI_EDITORIAL_STATUS=%s candidates=%s screened=%s scored=%s translated=%s failures=%s" %
          (editorial.get("status"), editorial.get("candidate_count"), editorial.get("screened_count"),
           editorial.get("scored_count"), editorial.get("translated_count"), editorial.get("failed_items")))
    if missing_screen or missing_score or missing_translation or editorial.get("status") != "active":
        if missing_screen: print("AI screening missing:", len(missing_screen), "examples:", missing_screen[:5])
        if missing_score: print("AI scoring missing/invalid:", len(missing_score), "examples:", missing_score[:5])
        if missing_translation: print("AI translation missing/invalid/provenance absent:", len(missing_translation), "examples:", missing_translation[:5])
        raise SystemExit("AI PIPELINE GATE FAILED: do not publish incomplete or fallback-only AI output")
    print("AI PIPELINE GATE PASSED: all visible stories have rule-pool AI screening, scoring, and foreign-title translation.")

if __name__ == "__main__":
    main()
