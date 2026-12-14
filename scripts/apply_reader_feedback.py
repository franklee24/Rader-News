#!/usr/bin/env python3
"""Apply recent reader importance feedback to the current daily edition.

Feedback is advisory, anonymous and capped. A minimum sample size and a neutral
category prevent one click from materially moving the published score.
"""
from __future__ import annotations
import json
import re
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DAILY = ROOT / "data" / "daily.json"
SUMMARY = Path("/tmp/rader_feedback_summary.json")
MIN_VOTES = 3
MAX_ADJUSTMENT = 8
MIN_DIRECTION_RATIO = 0.34


def normalize_key(value: object) -> str:
    value = unicodedata.normalize("NFKC", str(value or "")).strip().lower()
    return re.sub(r"[^\w]+", "-", value, flags=re.UNICODE).strip("-")[:240] or "unknown"


def event_key(event: dict) -> str:
    assessment = event.get("ai_assessment") or {}
    return normalize_key(assessment.get("event_key") or event.get("event_key")
                         or event.get("title_zh") or event.get("title") or event.get("id"))


def all_events(data: dict) -> list[dict]:
    rows = []
    for tier in data.get("tiers", {}).values():
        for country in tier.values():
            rows.extend(country.get("events", []))
    for field in ("global_top", "supplement", "ai_news"):
        rows.extend(data.get(field, []))
    seen, result = set(), []
    for item in rows:
        if isinstance(item, dict) and id(item) not in seen:
            seen.add(id(item))
            result.append(item)
    return result


def level(score: int) -> str:
    return ("全球重大" if score >= 90 else "国家重大" if score >= 80 else
            "重要事件" if score >= 70 else "值得关注" if score >= 60 else "一般动态")


def feedback_adjustment(higher: int, acceptable: int, lower: int) -> tuple[int, str, int]:
    total = higher + acceptable + lower
    if total < MIN_VOTES:
        return 0, "insufficient_sample", total
    ratio = (higher - lower) / total
    if abs(ratio) < MIN_DIRECTION_RATIO:
        return 0, "no_clear_direction", total
    adjustment = max(-MAX_ADJUSTMENT, min(MAX_ADJUSTMENT,
                      int(round(MAX_ADJUSTMENT * ratio))))
    return adjustment, "applied" if adjustment else "no_clear_direction", total


def main() -> None:
    data = json.loads(DAILY.read_text(encoding="utf-8"))
    try:
        payload = json.loads(SUMMARY.read_text(encoding="utf-8"))
        summaries = payload.get("items", []) if isinstance(payload, dict) else []
    except (OSError, json.JSONDecodeError):
        summaries = []

    by_key = {}
    for row in summaries:
        if not isinstance(row, dict) or not row.get("event_key"):
            continue
        key = normalize_key(row["event_key"])
        try:
            higher = max(0, int(row.get("higher_count", 0)))
            acceptable = max(0, int(row.get("acceptable_count", 0)))
            lower = max(0, int(row.get("lower_count", 0)))
        except (TypeError, ValueError):
            continue
        by_key[key] = {"higher": higher, "acceptable": acceptable, "lower": lower,
                       "total": higher + acceptable + lower}

    changed = 0
    matched = 0
    for event in all_events(data):
        key = event_key(event)
        feedback = by_key.get(key)
        if not feedback:
            continue
        matched += 1
        adjustment, calibration, total = feedback_adjustment(
            feedback["higher"], feedback["acceptable"], feedback["lower"])
        before = max(0, min(100, int(round(float(event.get("importance", 0) or 0)))))
        after = max(0, min(100, before + adjustment))
        event["reader_feedback"] = {
            "higher": feedback["higher"],
            "acceptable": feedback["acceptable"],
            "lower": feedback["lower"],
            "total": total,
            "adjustment": adjustment,
            "calibration": calibration,
        }
        if adjustment:
            event["importance_before_reader_feedback"] = before
            event["importance"] = after
            event["importance_level"] = level(after)
            prior_model = str(event.get("importance_model") or "AI/rule score")
            event["importance_model"] = prior_model + " + reader feedback calibration"
            changed += 1

    data["reader_feedback_calibration"] = {
        "status": "active" if by_key else "no_feedback",
        "feedback_event_keys": len(by_key),
        "matched_current_events": matched,
        "adjusted_current_events": changed,
        "minimum_votes": MIN_VOTES,
        "maximum_adjustment": MAX_ADJUSTMENT,
        "direction_ratio_threshold": MIN_DIRECTION_RATIO,
        "policy": "Only matching event keys; at least 3 votes; net higher/lower direction must be at least 34% of all votes; capped at +/-8 points. '尚可' is neutral.",
    }
    DAILY.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Reader feedback calibration:", json.dumps(data["reader_feedback_calibration"], ensure_ascii=False))


if __name__ == "__main__":
    main()
