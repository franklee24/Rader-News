from editorial_policy import (
    COUNTRY_FLOOR, COUNTRY_MAJOR_FLOOR, COUNTRY_COVERAGE_FLOOR,
    COUNTRY_NORMAL_TARGET, COUNTRY_HARD_CAP, AI_FLOOR,
)
#!/usr/bin/env python3
"""Validate a full Gemini dialog/web review and build a separate B dataset without overwriting A."""
import argparse
from datetime import datetime, timedelta, timezone
from gemini_sheet import restore, check_quality
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RESPONSE = ROOT / "data" / "ai_review" / "gemini_response.json"
DEFAULT_OUTPUT = ROOT / "data" / "b_daily.json"
DEFAULT_B_RESULTS = ROOT / "data" / "ai_review" / "b_results.json"
DEFAULT_COMPARE = ROOT / "data" / "ab_comparison.json"

def clean(value, limit=1600):
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]

def is_foreign(title):
    title = str(title or "").strip()
    if not title or re.search(r"[\u3400-\u9fff]", title):
        return False
    letters = len(re.findall(r"[A-Za-z]", title))
    return letters >= 8 and letters / max(1, len(re.sub(r"\s+", "", title))) >= 0.45

def usable_zh(value):
    value = clean(value)
    return len(value) >= 4 and bool(re.search(r"[\u3400-\u9fff]", value))

def importance_level(score):
    return "全球重大" if score >= 90 else "国家重大" if score >= 80 else "重要事件" if score >= 70 else "值得关注" if score >= 60 else "一般动态"

def batch_id_for(ids):
    return hashlib.sha256("\n".join(sorted(str(x) for x in ids)).encode("utf-8")).hexdigest()[:20]

def validate(response):
    if not isinstance(response, dict) or response.get("schema_version") != 2:
        raise SystemExit("B import blocked: expected schema_version=2.")
    items = response.get("items")
    if not isinstance(items, list) or not items:
        raise SystemExit("B import blocked: response items missing or empty.")
    ids = [str(row.get("id") or "") for row in items if isinstance(row, dict)]
    if len(ids) != len(items) or any(not key for key in ids):
        raise SystemExit("B import blocked: every result must have a stable non-empty id.")
    if len(ids) != len(set(ids)):
        raise SystemExit("B import blocked: duplicate IDs in response.")
    actual_hash = batch_id_for(ids)
    expected_hash = str(response.get("batch_id") or "")
    if actual_hash != expected_hash:
        raise SystemExit("B import blocked: candidate coverage hash does not match batch_id; missing/modified/invented IDs likely.")
    if int(response.get("candidate_count", -1)) != len(items):
        raise SystemExit("B import blocked: candidate_count does not match returned rows.")
    clean_items = []
    for row in items:
        key = str(row["id"])
        decision = row.get("decision")
        if decision not in ("keep", "reject"):
            raise SystemExit(f"B import blocked: invalid decision for {key}.")
        has_score = row.get("score") is not None or row.get("confidence") is not None
        if decision == "keep" or has_score:
            try:
                if isinstance(row.get("score"), bool) or isinstance(row.get("confidence"), bool):
                    raise TypeError("boolean score/confidence")
                score = int(round(float(row.get("score"))))
                confidence = float(row.get("confidence"))
            except (TypeError, ValueError):
                raise SystemExit(f"B import blocked: invalid score/confidence for {key}.")
            if not 0 <= score <= 100 or not 0 <= confidence <= 1:
                raise SystemExit(f"B import blocked: invalid decision, score, or confidence for {key}.")
        else:
            score = None
            confidence = None
        if not clean(row.get("title")):
            raise SystemExit(f"B import blocked: original title missing for {key}.")
        for field in ("summary", "source", "url", "published_at", "country", "tier", "section", "category"):
            if field not in row:
                raise SystemExit(f"B import blocked: original metadata field {field} missing for {key}; preserve blank values instead of guessing.")
        if not clean(row.get("screening_reason_zh")):
            raise SystemExit(f"B import blocked: missing screening rationale for {key}.")
        translated = clean(row.get("title_zh"))
        if decision == "keep" or has_score:
            if not clean(row.get("reason_zh")) or not clean(row.get("category_zh")):
                raise SystemExit(f"B import blocked: missing score rationale or category for {key}.")
            if is_foreign(row.get("title")) and not usable_zh(translated):
                raise SystemExit(f"B import blocked: foreign-language headline lacks usable Chinese translation: {key}.")
        row = dict(row)
        row["score"] = score
        row["confidence"] = confidence
        row["title_zh"] = translated or clean(row.get("title"))
        row["category_zh"] = clean(row.get("category_zh") or "未入选")
        row["screening_reason_zh"] = clean(row.get("screening_reason_zh"), 240)
        row["reason_zh"] = clean(row.get("reason_zh") or "筛选阶段已剔除", 240)
        row["event_key"] = clean(row.get("event_key") or key, 120)
        row["facts_to_verify"] = [clean(x, 200) for x in (row.get("facts_to_verify") or [])[:2]]
        clean_items.append(row)
    return clean_items

def make_event(item):
    score = item["score"]
    kept = item["decision"] == "keep"
    event = {
        "id": item["id"], "title": clean(item.get("title")),
        "title_zh": item["title_zh"], "summary": clean(item.get("summary")),
        "source": clean(item.get("source")), "url": clean(item.get("url")),
        "source_url": clean(item.get("url")), "published_at": clean(item.get("published_at")),
        "event_country": clean(item.get("country") or "GLOBAL"),
        "category": item["category_zh"], "importance": score,
        "importance_level": importance_level(score),
        "importance_model": "Gemini web conversation manual editorial review",
        "translation_model": "Gemini web conversation manual handoff" if is_foreign(item.get("title")) else "not_required",
        "ai_assessment": {
            "accepted": kept, "confidence": item["confidence"],
            "reason_zh": item["reason_zh"], "screening_reason_zh": item["screening_reason_zh"],
            "event_key": item["event_key"], "decision": item["decision"],
            "facts_to_verify": item["facts_to_verify"],
        },
        "ai_screening": {"accepted": kept, "reason_zh": item["screening_reason_zh"], "rule_pool": "Gemini web conversation review"},
        "manual_review_provenance": {
            "provider": "Gemini web UI; user-mediated file handoff",
            "method": "manual_cloud_chat_handoff",
            "batch_id": item.get("_batch_id", ""),
            "reviewed": True,
        },
    }
    return event

def distinct_events(events, limit, aliases):
    """Rank by Gemini score, presenting each event only once per list."""
    seen, headlines, output = set(), set(), []
    for event in sorted(events, key=lambda e: (e["importance"], e["published_at"]), reverse=True):
        if len(output) >= limit:
            break
        key = event["ai_assessment"]["event_key"].strip().casefold()
        key = aliases.get(key, key)
        title = event["title_zh"].strip().casefold()
        if key in seen or title in headlines:
            continue
        seen.add(key)
        headlines.add(title)
        output.append(event)
    return output


def select_b_country_events(events, ceiling=COUNTRY_HARD_CAP, aliases=None):
    """Display 10-15 qualifying stories normally, scaling up to 30 when major stories (>=70) exceed 15."""
    hard_limit = min(COUNTRY_HARD_CAP, max(1, int(ceiling or COUNTRY_HARD_CAP)))
    ranked = distinct_events(
        [e for e in events if e["importance"] >= COUNTRY_COVERAGE_FLOOR],
        hard_limit,
        aliases or {},
    )
    major = [e for e in ranked if e["importance"] >= COUNTRY_MAJOR_FLOOR]
    return ranked[:min(hard_limit, max(COUNTRY_NORMAL_TARGET, len(major)))]


def _ordinary_local_investigation(event):
    text = f"{event.get('title', '')} {event.get('title_zh', '')} {event.get('summary', '')}"
    low = text.lower()
    inv_terms = ("接受审查调查", "纪律审查", "监察调查", "涉嫌严重违纪违法", "under investigation", "corruption investigation")
    top_terms = ("政治局", "中央政治局", "中央委员", "中央候补委员", "中共中央", "中央军委", "国家主席", "国务院总理", "systemic corruption", "politburo", "prime minister", "president of china")
    return any(k in low for k in inv_terms) and not any(k in low for k in top_terms)


def make_daily(response, items):
    meta = response.get("meta") or {}
    source_total = int(meta.get("source_total") or 0)
    source_ok = int(meta.get("source_ok") or 0)
    tiers_meta = meta.get("tiers") or {}
    tiers = {}
    for tier_name, countries in tiers_meta.items():
        tiers[tier_name] = {}
        for country, details in (countries or {}).items():
            bucket = dict(details or {})
            bucket.update({"country": bucket.get("country") or country, "events": [], "count": 0})
            tiers[tier_name][country] = bucket
    alias_file = ROOT / "config" / "b_event_aliases.json"
    aliases = json.loads(alias_file.read_text(encoding="utf-8")).get(response["batch_id"], {}) if alias_file.exists() else {}
    accepted = []
    ai_news = []
    supplement = []
    for item in items:
        item["_batch_id"] = response["batch_id"]
        if item["decision"] != "keep":
            continue
        event = make_event(item)
        # The homepage also ranks across country lists. Preserve the raw review separately.
        key = event["ai_assessment"]["event_key"].strip().casefold()
        if key in aliases:
            event["ai_assessment"]["event_key"] = aliases[key]
        tier = clean(item.get("tier"))
        country = clean(item.get("country") or "GLOBAL")
        section = clean(item.get("section"))
        is_ai = section in ("ai_news", "_ai_candidates") or "AI / LLM" in country or "人工智能" in event["category"] or event["category"].lower() in ("ai", "ai/llm")
        if is_ai:
            ai_news.append(event)
        elif tier in ("tier1", "tier2", "tier3", "tier4"):
            tiers.setdefault(tier, {})
            if country not in tiers[tier]:
                tiers[tier][country] = {"country": country, "events": [], "count": 0, "target_max": COUNTRY_HARD_CAP}
            tiers[tier][country]["events"].append(event)
        else:
            supplement.append(event)
        accepted.append(event)
    for name, tier in tiers.items():
        for bucket in tier.values():
            limit = COUNTRY_HARD_CAP
            bucket.update(
                target_min=COUNTRY_NORMAL_TARGET,
                target_max=limit,
                selection_score_threshold=COUNTRY_COVERAGE_FLOOR,
            )
            bucket["events"] = select_b_country_events(bucket["events"], limit, aliases)
            bucket["count"] = len(bucket["events"])
    for name in tiers:
        tiers[name] = {country: bucket for country, bucket in tiers[name].items() if bucket.get("events")}
    general = [e for e in accepted if e not in ai_news and not _ordinary_local_investigation(e)]
    supplement = distinct_events(supplement, 30, aliases)
    # Keep the full review for audit, but never fill today's list with older AI stories.
    stamp = response.get("generated_beijing") or meta.get("generated_beijing")
    if stamp:
        end = datetime.fromisoformat(stamp)
        if not end.tzinfo:
            end = end.replace(tzinfo=timezone(timedelta(hours=8)))
        def in_window(event):
            try:
                t = datetime.fromisoformat(event["published_at"].replace("Z", "+00:00"))
                return bool(t.tzinfo) and end - timedelta(hours=24) <= t < end + timedelta(minutes=1)
            except (TypeError, ValueError):
                return False
        ai_news = [event for event in ai_news if in_window(event)]
        general = [event for event in general if in_window(event)]
    global_top = distinct_events(general, 10, aliases)
    ai_news = distinct_events([e for e in ai_news if e["importance"]>=AI_FLOOR], 30, aliases)
    prior = ""
    hours = meta.get("window_hours")
    if stamp and hours in (11, 13):
        # Use the production slot even if the previous deployment was delayed.
        prior = (end - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M")
    elif stamp and DEFAULT_OUTPUT.exists():
        previous = json.loads(DEFAULT_OUTPUT.read_text(encoding="utf8"))
        prev_stamp = previous.get("generated_beijing") or ""
        prior = prev_stamp if prev_stamp < stamp else previous.get("previous_generated_beijing","")
        if prev_stamp and prev_stamp < stamp:
            extra = []
            for e in previous.get("ai_news", []):
                if e.get("carried") or e.get("importance",0)<80 or not e.get("published_at"):
                    continue
                t = datetime.fromisoformat(e["published_at"].replace("Z","+00:00"))
                if t.tzinfo and end-timedelta(hours=36)<=t<end and e.get("ai_assessment",{}).get("event_key"):
                    extra.append(dict(e,carried=True))
            keys = {e["ai_assessment"]["event_key"] for e in ai_news}
            extra = [e for e in extra if e["ai_assessment"]["event_key"] not in keys]
            ai_news = distinct_events(ai_news+extra[:5],30,aliases)
    stats = dict(meta.get("stats") or {})
    stats["events"] = sum(bucket.get("count", 0) for tier in tiers.values() for bucket in tier.values())
    stats["tier1_events"] = sum(bucket.get("count", 0) for bucket in tiers.get("tier1", {}).values())
    stats["supplement_events"] = len(supplement)
    is_auto_dialog = response.get("review_mode") == "automated_gemini_dialog"
    provider_label = (
        response.get("provider_summary") or "Gemini multi-turn dialog (automated table workflow)"
        if is_auto_dialog
        else "Gemini web conversation UI (manual file handoff)"
    )
    editorial_block = {
        "status": "manual_gemini_web_review",
        "review_mode": "automated_gemini_dialog" if is_auto_dialog else "manual_cloud_chat_handoff",
        "provider": provider_label,
        "batch_id": response["batch_id"],
        "candidate_count": len(items),
        "screened_count": len(items),
        "scored_count": sum(1 for x in items if x.get("score") is not None),
        "accepted_count": sum(1 for x in items if x["decision"] == "keep"),
        "rejected_count": sum(1 for x in items if x["decision"] == "reject"),
        "translated_count": sum(1 for x in items if is_foreign(x.get("title")) and usable_zh(x.get("title_zh"))),
        "provenance": "automated_gemini_dialog" if is_auto_dialog else "manual_cloud_chat_handoff",
    }
    if response.get("dialog_audit"):
        editorial_block["dialog_audit"] = response["dialog_audit"]
    return {
        "generated_beijing": response.get("generated_beijing") or meta.get("generated_beijing") or "",
        "previous_generated_beijing": prior,
        "window_hours": meta.get("window_hours", 24),
        "version": "B-gemini-dialog-auto" if is_auto_dialog else "B-manual-cloud-chat",
        "source_mode": (
            "same production candidate batch; reviewed via stateful multi-turn Gemini dialog"
            if is_auto_dialog
            else "same production candidate batch; manually reviewed in a cloud chat UI"
        ),
        "source_total": source_total, "source_ok": source_ok, "stats": stats,
        "tiers": tiers, "global_top": global_top, "supplement": supplement,
        "ai_news": ai_news[:30], "ai_news_count": len(ai_news[:30]),
        "ai_news_status": "ready" if ai_news else "empty",
        "ai_editorial": editorial_block,
        "importance_model": {
            "version": "Gemini multi-turn dialog review" if is_auto_dialog else "Gemini web manual review",
            "batch_id": response["batch_id"],
        },
    }

def make_comparison(a_path, b_result):
    if not a_path.exists():
        return {"schema_version": 1, "status": "waiting_for_a", "same_batch": False,
                "batch_id": b_result["batch_id"], "a_status": "unavailable",
                "b_status": b_result.get("status"), "items": []}
    try:
        a = json.loads(a_path.read_text(encoding="utf-8"))
    except Exception:
        return {"schema_version": 1, "status": "waiting_for_a", "same_batch": False,
                "batch_id": b_result["batch_id"], "a_status": "unreadable",
                "b_status": b_result.get("status"), "items": []}
    if a.get("batch_id") != b_result.get("batch_id"):
        return {
            "schema_version": 1, "status": "batch_mismatch", "same_batch": False,
            "batch_id": b_result.get("batch_id"), "a_batch_id": a.get("batch_id"),
            "b_batch_id": b_result.get("batch_id"), "a_status": a.get("status"),
            "b_status": b_result.get("status"),
            "a_candidate_count": a.get("candidate_count", 0),
            "b_candidate_count": b_result.get("candidate_count", 0),
            "matched_count": 0, "a_kept_count": None, "b_kept_count": b_result.get("accepted_count"),
            "decision_agreement_count": None, "decision_agreement_rate": None,
            "mean_absolute_score_delta": None, "items": [],
            "note": "A and B results are from different candidate batches; score deltas were intentionally suppressed.",
        }
    a_map = {str(x.get("id")): x for x in a.get("items", []) if isinstance(x, dict) and x.get("id")}
    b_map = {str(x.get("id")): x for x in b_result.get("items", []) if isinstance(x, dict) and x.get("id")}
    if (a.get("status") != "active" or set(a_map) != set(b_map)
            or len(a_map) != len(a.get("items", []))
            or any(x.get("decision") not in ("keep","reject") or x.get("score") is None for x in a_map.values())):
        return {"schema_version": 1, "status": "a_not_active", "same_batch": True,
                "batch_id": b_result["batch_id"], "a_status": a.get("status"), "b_batch_id": b_result["batch_id"],
                "b_status": b_result["status"], "matched_count": 0, "items": []}
    matched = []
    for key in a_map.keys() & b_map.keys():
        aa, bb = a_map[key], b_map[key]
        if aa.get("score") is None or bb.get("score") is None:
            delta = None
        else:
            delta = int(bb.get("score", 0)) - int(aa.get("score", 0))
        matched.append({
            "id": key, "title": bb.get("title") or aa.get("title") or "",
            "title_zh_a": aa.get("title_zh") or "", "title_zh_b": bb.get("title_zh") or "",
            "source": bb.get("source") or aa.get("source") or "",
            "published_at": bb.get("published_at") or aa.get("published_at") or "",
            "url": bb.get("url") or aa.get("url") or "",
            "a_decision": aa.get("decision", "failed"), "b_decision": bb.get("decision"),
            "a_score": aa.get("score"), "b_score": bb.get("score"), "score_delta": delta,
            "a_screening_reason": aa.get("screening_reason_zh", ""),
            "b_screening_reason": bb.get("screening_reason_zh", ""),
            "a_reason": aa.get("reason_zh", ""), "b_reason": bb.get("reason_zh", ""),
            "a_category": aa.get("category", ""), "b_category": bb.get("category_zh", ""),
        })
    scored = [x for x in matched if x.get("score_delta") is not None]
    accepted_a = sum(1 for x in a_map.values() if x.get("decision") == "keep")
    accepted_b = sum(1 for x in b_map.values() if x.get("decision") == "keep")
    decision_agreement = sum(1 for x in matched if x["a_decision"] in ("keep", "reject") and x["a_decision"] == x["b_decision"])
    absolute = [abs(x["score_delta"]) for x in scored]
    same_batch = a.get("batch_id") == b_result.get("batch_id")
    matched.sort(key=lambda x: (abs(x.get("score_delta") or 0), x.get("published_at") or ""), reverse=True)
    return {
        "schema_version": 1, "status": "ready" if same_batch and a.get("status") == "active" else "batch_mismatch" if not same_batch else "a_not_active",
        "same_batch": same_batch, "batch_id": b_result.get("batch_id"),
        "a_batch_id": a.get("batch_id"), "b_batch_id": b_result.get("batch_id"),
        "a_status": a.get("status"), "b_status": b_result.get("status"),
        "a_candidate_count": a.get("candidate_count", len(a_map)),
        "b_candidate_count": b_result.get("candidate_count", len(b_map)),
        "matched_count": len(matched), "a_kept_count": accepted_a, "b_kept_count": accepted_b,
        "decision_agreement_count": decision_agreement,
        "decision_agreement_rate": round(decision_agreement / max(1, len(matched)), 4),
        "mean_absolute_score_delta": round(sum(absolute) / max(1, len(absolute)), 2) if absolute else None,
        "items": matched,
    }

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--response", type=Path, default=DEFAULT_RESPONSE)
    parser.add_argument("--input-pack", type=Path, help="Original immutable gemini_review_input.json")
    parser.add_argument("--manifest", type=Path, default=None)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--b-results", type=Path, default=DEFAULT_B_RESULTS)
    parser.add_argument("--comparison", type=Path, default=DEFAULT_COMPARE)
    parser.add_argument("--a-results", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not args.response.exists():
        raise SystemExit(f"B response file missing: {args.response}")
    response = json.loads(args.response.read_text(encoding="utf-8"))
    pack_path = args.input_pack or args.response.with_name('gemini_review_input.json')
    pack = None
    if args.input_pack or response.get('schema_version') == 3:
        if not pack_path.is_file():
            raise SystemExit("B import blocked: supply original --input-pack for compact results.")
        pack = json.loads(pack_path.read_text(encoding='utf-8'))
    if response.get('schema_version') == 3:
        response = restore(response, pack)
    items = validate(response)
    review_root = ROOT / "data" / "ai_review"
    if args.manifest:
        manifest_path = args.manifest
    else:
        historical_manifest = review_root / "manifests" / (str(response["batch_id"]) + ".json")
        latest_manifest = review_root / "chatgpt_review_manifest.json"
        manifest_path = historical_manifest if historical_manifest.exists() else latest_manifest
    if not manifest_path.exists():
        raise SystemExit("B import blocked: no persisted candidate manifest is available for this response batch.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected_batch = str(manifest.get("batch_id") or "")
    expected_count = int(manifest.get("candidate_count", -1))
    expected_ids = manifest.get("candidate_ids")
    if expected_ids is None:
        expected_ids = [str(row.get("id") or "") for row in (manifest.get("items") or []) if isinstance(row, dict)]
    response_ids = [str(row.get("id") or "") for row in items]
    if response.get("batch_id") != expected_batch:
        raise SystemExit("B import blocked: response batch_id does not match its persisted candidate manifest.")
    if len(items) != expected_count or set(response_ids) != set(str(x) for x in expected_ids):
        raise SystemExit("B import blocked: response IDs/count do not exactly match its persisted candidate manifest.")
    if manifest.get("generated_beijing") != response.get("generated_beijing"):
        raise SystemExit("B import blocked: capture timestamp mismatch.")
    check_quality(response["items"], response["generated_beijing"], pack)
    if not any(x["decision"] == "keep" for x in items):
        raise SystemExit("B import blocked: no accepted items, review before replacing a live edition.")
    is_auto_dialog = response.get("review_mode") == "automated_gemini_dialog"
    b_result = {
        "schema_version": 1, "variant": "B", "batch_id": response["batch_id"],
        "status": "active",
        "provider": (
            response.get("provider_summary") or "Gemini multi-turn dialog (automated table workflow)"
            if is_auto_dialog
            else "Gemini web conversation UI (manual file handoff)"
        ),
        "method": "automated_gemini_dialog" if is_auto_dialog else "manual_cloud_chat_handoff",
        "generated_beijing": response.get("generated_beijing") or "",
        "candidate_count": len(items), "screened_count": len(items),
        "scored_count": sum(1 for x in items if x.get("score") is not None),
        "accepted_count": sum(1 for x in items if x["decision"] == "keep"),
        "rejected_count": sum(1 for x in items if x["decision"] == "reject"),
        "items": items,
    }
    daily = make_daily(response, items)
    if args.a_results:
        a_results_path = args.a_results
    else:
        historical_a = review_root / ("a_results_" + str(response["batch_id"]) + ".json")
        latest_a = review_root / "a_results.json"
        a_results_path = historical_a if historical_a.exists() else latest_a
    comparison = make_comparison(a_results_path, b_result)
    if args.dry_run:
        print("B_IMPORT_DRY_RUN batch_id=%s candidates=%d kept=%d rejected=%d" % (
            response["batch_id"], len(items), b_result["accepted_count"], b_result["rejected_count"]))
        print("AB_COMPARE status=%s same_batch=%s matched=%s" % (
            comparison.get("status"), comparison.get("same_batch"), comparison.get("matched_count", 0)))
        return
    for path, payload in ((args.output, daily), (args.b_results, b_result), (args.comparison, comparison)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("B_IMPORT_RESULT status=active batch_id=%s candidates=%d kept=%d rejected=%d" % (
        response["batch_id"], len(items), b_result["accepted_count"], b_result["rejected_count"]))
    print("AB_COMPARE status=%s same_batch=%s matched=%d mean_absolute_score_delta=%s" % (
        comparison.get("status"), comparison.get("same_batch"), comparison.get("matched_count", 0),
        comparison.get("mean_absolute_score_delta")))

if __name__ == "__main__":
    main()
