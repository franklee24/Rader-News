#!/usr/bin/env python3
"""Export the exact production candidate batch for a user-operated Gemini web conversation review."""
from gemini_sheet import export
import hashlib
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DAILY = ROOT / "data" / "daily.json"
OUT = ROOT / "data" / "ai_review"
MAX_ITEMS = max(1, int(os.getenv("GEMINI_WEB_REVIEW_MAX_ITEMS", "20000")))
def clean(value, limit=1200):
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]

def event_key(event):
    return clean(event.get("id") or event.get("url") or event.get("source_url") or event.get("title"))

def collect(data):
    rows = []
    for tier_name, tier in (data.get("tiers") or {}).items():
        for country, bucket in (tier or {}).items():
            for event in (bucket or {}).get("events", []):
                rows.append((event, clean(country), clean(tier_name), tier_name))
    for section in ("global_top", "supplement", "ai_news", "_ai_candidates"):
        for event in data.get(section, []) or []:
            country = clean(event.get("event_country") or event.get("country") or "GLOBAL")
            rows.append((event, country, clean(event.get("tier") or ""), section))
    result, seen = [], set()
    for event, country, tier, section in rows:
        if not isinstance(event, dict):
            continue
        key = event_key(event)
        title = clean(event.get("title"))
        if not key or key in seen:
            continue
        seen.add(key)
        source_names = event.get("source_names") or []
        result.append({
            "id": key, "title": title,
            "title_zh_existing": clean(event.get("title_zh")),
            "summary": clean(event.get("summary") or event.get("description")),
            "source": clean(event.get("source") or (source_names[0] if source_names else "")),
            "url": clean(event.get("url") or event.get("source_url")),
            "published_at": clean(event.get("published_at")),
            "country": country, "tier": tier, "section": section,
            "category": clean(event.get("category")),
            "review_part": len(result) // 100 + 1,
        })
        if len(result) >= MAX_ITEMS:
            break
    return result

def main():
    if not DAILY.exists():
        raise SystemExit("data/daily.json missing; run the production news collection step first.")
    data = json.loads(DAILY.read_text(encoding="utf-8"))
    items = collect(data)
    if not items:
        raise SystemExit("No candidate news items found; refusing to generate an empty review batch.")
    if len(items) >= MAX_ITEMS:
        raise SystemExit(f"Candidate batch hit GEMINI_WEB_REVIEW_MAX_ITEMS={MAX_ITEMS}; refusing silent truncation.")
    OUT.mkdir(parents=True, exist_ok=True)
    batch_id = hashlib.sha256("\n".join(sorted(row["id"] for row in items)).encode("utf-8")).hexdigest()[:20]
    meta = {
        "generated_beijing": data.get("generated_beijing") or data.get("generated_at") or "",
        "window_hours": data.get("window_hours", 24),
        "source_total": data.get("source_total", 0),
        "source_ok": data.get("source_ok", 0),
        "stats": data.get("stats") or {},
        "tiers": {tier: {country: {k: bucket.get(k) for k in ("country", "country_en", "code", "target_min", "target_max")}
                         for country, bucket in (countries or {}).items()}
                  for tier, countries in (data.get("tiers") or {}).items()},
    }
    pack = {"schema_version": 2, "batch_id": batch_id, "candidate_count": len(items),
            "generated_beijing": meta["generated_beijing"], "meta": meta, "items": items}
    guidance = Path("/tmp/radar_reader_rules.json")
    if guidance.exists():
        meta["reader_guidance"] = json.loads(guidance.read_text())
    (OUT / "gemini_review_input.json").write_text(json.dumps(pack, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    export(pack, OUT)
    print(f"GEMINI_WEB_REVIEW_BATCH batch_id={batch_id} candidates={len(items)}")
    print(f"CSV: {OUT / 'gemini_review_input.csv'}")
    print(f"JSON: {OUT / 'gemini_review_input.json'}")
    print(f"Prompt: {OUT / 'gemini_review_prompt.md'}")

if __name__ == "__main__":
    main()
