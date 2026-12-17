#!/usr/bin/env python3
"""Rule-pool-driven AI screening, importance scoring, and title translation."""
import json
import hashlib
import os
import time
import re
import unicodedata
from pathlib import Path
from ai_client import configured, chat_json, AIQuotaExhausted, AIRequestBudgetExceeded, last_provider_info

ROOT = Path(__file__).resolve().parents[1]
DAILY = ROOT / "data" / "daily.json"
RULE_POOL = ROOT / "config" / "rule_pool.json"
BATCH = max(2, min(100, int(os.getenv("AI_BATCH_SIZE", "80"))))
MIN_CONFIDENCE = float(os.getenv("AI_MIN_CONFIDENCE", "0.55"))

def batch_id_from_ids(ids):
    """Stable candidate-batch ID shared by A and B."""
    return hashlib.sha256("\n".join(sorted(str(value) for value in ids)).encode("utf-8")).hexdigest()[:20]

BASE_SYSTEM = """You are Radar-News's evidence-grounded editor. Apply the supplied rule pool explicitly.
For every item, perform THREE independent tasks: (1) screening: decide whether the item should remain
in this news briefing under the screening rules; (2) importance scoring from 0-100; (3) translate
foreign-language headlines into accurate, readable Simplified Chinese. Never treat scoring as screening.
Do not reject merely because a story is political, foreign, unfamiliar, academic, or about a less famous
publisher. Reject only when a specific screening rule supports rejection (e.g. duplicate, demonstrably
low-signal human-interest item, irrelevant result from a topic-targeted feed, unusable/unsupported item).
If no applicable rejection rule is present, accept. Explain acceptance/rejection briefly in Chinese.
Use the user's supplied scoring rules as the sole editorial standard. For each accepted story,
independently judge its importance from the evidence provided and score 0-100. Do not inherit,
average, adjust, or use any precomputed/deterministic score as a starting point, feature, tie-breaker,
or hidden prior. Any prior score included in data is untrusted legacy metadata and must be ignored.
Country, nationality, political identity, ideology, and publisher fame are not scoring bonuses/penalties.
Evidence confidence is separate from importance. When per-story reader feedback is supplied, interpret 'higher' as evidence the previous score was too low, 'lower' as too high, and 'acceptable' as no correction; use it to calibrate your independent score for that story. Never apply a fixed arithmetic adjustment. For AI/LLM stories, explicitly value new applications (including practical applications/deployments), demonstrated capability frontiers, and material competition/market changes. Do not award points merely for mentioning AI.
Research is not automatically penalized for being pre-commercial. Do not invent facts or motives.
Return ONLY valid JSON: {"items":[{"id":"exact input id","accepted":true,"screening_reason_zh":"简体中文理由",
"score":0,"confidence":0.0,"reason_zh":"简体中文评分理由","event_key":"normalized event key",
"translation_zh":"简体中文标题"}]}. accepted must be boolean; score 0..100; confidence 0..1.
For titles already in Simplified Chinese, return translation_zh equal to the original title. For foreign
titles, return a faithful Chinese translation and preserve names, numbers, negation, and uncertainty.
Do not include markdown fences or extra prose."""

def event_key(e):
    return str(e.get("id") or e.get("url") or e.get("source_url") or e.get("title") or "")

def normalize_feedback_key(value):
    value = unicodedata.normalize("NFKC", str(value or "")).strip().lower()
    return re.sub(r"[^\w]+", "-", value, flags=re.UNICODE).strip("-")[:240] or "unknown"

def load_reader_feedback():
    path = Path("/tmp/rader_feedback_summary.json")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows = payload.get("items", []) if isinstance(payload, dict) else []
    except (OSError, json.JSONDecodeError):
        return {}
    result = {}
    for row in rows:
        if not isinstance(row, dict) or not row.get("event_key"):
            continue
        try:
            counts = {name: max(0, int(row.get(field, 0) or 0))
                      for name, field in (("higher", "higher_count"), ("acceptable", "acceptable_count"), ("lower", "lower_count"))}
        except (TypeError, ValueError):
            continue
        if sum(counts.values()) >= 3:
            result[normalize_feedback_key(row["event_key"])] = counts
    return result

def all_event_objects(d):
    rows = []
    for tier in d.get("tiers", {}).values():
        for country in tier.values():
            rows.extend(country.get("events", []))
    for field in ("global_top", "supplement", "ai_news", "_ai_candidates"):
        rows.extend(d.get(field, []))
    return [e for e in rows if isinstance(e, dict)]

def all_events(d):
    unique = {}
    for e in all_event_objects(d):
        key = event_key(e)
        if key and key not in unique:
            unique[key] = e
    return list(unique.values())

def is_foreign_title(title):
    import re
    title = str(title or "").strip()
    if not title or re.search(r"[\u3400-\u9fff]", title):
        return False
    letters = len(re.findall(r"[A-Za-z]", title))
    return letters >= 8 and letters / max(1, len(re.sub(r"\s+", "", title))) >= 0.45

def usable_translation(title, translated):
    import re
    title, translated = str(title or "").strip(), str(translated or "").strip()
    if not translated or translated == title or not re.search(r"[\u3400-\u9fff]", translated):
        return False
    return len(translated) >= 5 and len(re.findall(r"[\u3400-\u9fff]", translated)) >= 3

def remove_rejected(d, decisions):
    """Remove rejected event keys from every published surface, including copied duplicates."""
    removed = 0
    for tier in d.get("tiers", {}).values():
        for country in tier.values():
            old = country.get("events", [])
            country["events"] = [e for e in old if decisions.get(event_key(e), {}).get("accepted") is not False]
            removed += len(old) - len(country["events"])
            country["count"] = len(country["events"])
    for field in ("global_top", "supplement", "ai_news", "_ai_candidates"):
        old = d.get(field, [])
        d[field] = [e for e in old if decisions.get(event_key(e), {}).get("accepted") is not False]
        removed += len(old) - len(d[field])
    return removed

def main():
    if not DAILY.exists():
        raise SystemExit("AI PIPELINE ERROR: data/daily.json does not exist")
    d = json.loads(DAILY.read_text(encoding="utf-8"))
    events = all_events(d)
    if not events:
        raise SystemExit("AI PIPELINE ERROR: no candidate events")
    if not RULE_POOL.exists():
        raise SystemExit("AI PIPELINE ERROR: config/rule_pool.json missing")
    rules = json.loads(RULE_POOL.read_text(encoding="utf-8"))
    if not configured():
        d["ai_editorial"] = {"status":"disabled", "provider":"configured AI client",
            "candidate_count":len(events), "scored_count":0, "screened_count":0,
            "translated_count":0, "errors":["AI credentials/model not configured"]}
        DAILY.write_text(json.dumps(d, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
        raise SystemExit("AI PIPELINE BLOCKED: configure Gemini, Groq, OpenRouter, or AI_API_KEY plus AI_MODEL; no AI success claimed")

    system = BASE_SYSTEM + "\n\nACTIVE RULE POOL (source of truth):\n" + json.dumps(rules, ensure_ascii=False)
    decisions = {}
    errors = []
    fatal_provider_error = None
    reader_feedback = load_reader_feedback()
    # Retry malformed/partial responses; recursively split failed batches so one bad response
    # does not discard otherwise valid items. A single-item failure is recorded for the final gate.
    def process_batch(batch, depth=0):
        nonlocal fatal_provider_error
        if fatal_provider_error:
            return
        ids = [event_key(e) for e in batch]
        payload = {"rule_pool_name": rules.get("name"), "items": [
            {"id":event_key(e), "title":e.get("title",""),
             "existing_translation":e.get("title_zh",""),
             "summary":e.get("summary") or e.get("description") or "",
             "category":e.get("category",""), "country":e.get("event_country") or e.get("country") or "",
             "source":e.get("source",""), "published_at":e.get("published_at",""),
             "reader_feedback": next((reader_feedback[k] for k in (
                 normalize_feedback_key(event_key(e)), normalize_feedback_key(e.get("title_zh")), normalize_feedback_key(e.get("title"))
             ) if k in reader_feedback), None),
             "is_ai_llm_news": bool(e.get("code") == "GLOBAL" and (e.get("category") == "AI" or "AI" in str(e.get("event_country",""))))
            } for e in batch]}
        try:
            result = chat_json(system, payload, max_tokens=min(18000, 1600 + 250 * len(batch)), timeout=60)
            provider_info = last_provider_info()
            returned = {str(x.get("id")):x for x in result.get("items",[]) if isinstance(x,dict)}
            missing = []
            for e in batch:
                key = event_key(e)
                x = returned.get(key)
                try:
                    if not x or not isinstance(x.get("accepted"), bool):
                        raise ValueError("missing boolean accepted decision")
                    score = int(round(float(x.get("score"))))
                    confidence = float(x.get("confidence"))
                    reason = str(x.get("reason_zh") or "").strip()
                    screen_reason = str(x.get("screening_reason_zh") or "").strip()
                    translation = str(x.get("translation_zh") or "").strip()
                    if not 0 <= score <= 100 or not 0 <= confidence <= 1 or not reason or not screen_reason:
                        raise ValueError("invalid score/confidence/reason")
                    if is_foreign_title(e.get("title")) and not usable_translation(e.get("title"), translation):
                        raise ValueError("foreign headline translation missing/invalid")
                    if confidence < MIN_CONFIDENCE:
                        raise ValueError("confidence below configured minimum")
                    decisions[key] = {"accepted":x["accepted"], "score":score, "confidence":round(confidence,2),
                        "reason_zh":reason[:120], "screening_reason_zh":screen_reason[:120],
                        "event_key":str(x.get("event_key") or key)[:100], "translation_zh":translation,
                        "provider":provider_info.get("provider", "unknown"),
                        "model":provider_info.get("model", "unknown")}
                except (ValueError, TypeError) as exc:
                    missing.append((e, str(exc)))
            if missing:
                # Retry only items whose result was missing/invalid. Reprocessing successful
                # items wastes scarce provider quota and can turn one malformed response into
                # a request storm.
                if depth < 3:
                    process_batch([item for item, _ in missing], depth + 1)
                else:
                    for e, why in missing:
                        errors.append(f"{event_key(e)[:60]}: {why}")
        except Exception as exc:
            message = str(exc)
            # Provider/network failures are batch-level outages (quota, auth, model, timeout).
            # Splitting those batches into individual calls multiplies requests and can exhaust
            # the provider quota; ai_client already retries transient errors with backoff.
            if isinstance(exc, (AIQuotaExhausted, AIRequestBudgetExceeded)):
                fatal_provider_error = message[:500]
                errors.append(f"{','.join(ids)[:80]}: {message[:240]}")
                print("AI_PIPELINE_STOP", type(exc).__name__, message[:300])
            elif isinstance(exc, RuntimeError) and (
                message.startswith("AI provider HTTP ")
                or message.startswith("AI provider network error:")
            ):
                errors.append(f"{','.join(ids)[:80]}: {message[:240]}")
            elif len(batch) > 1 and depth < 3:
                # Split only response/JSON/schema failures, where smaller output can recover.
                mid = max(1, len(batch)//2)
                process_batch(batch[:mid], depth+1)
                process_batch(batch[mid:], depth+1)
            else:
                errors.append(f"{','.join(ids)[:80]}: {message[:180]}")
        time.sleep(0.1)

    consecutive_provider_failures = 0
    for start in range(0, len(events), BATCH):
        error_start = len(errors)
        process_batch(events[start:start+BATCH])
        batch_errors = errors[error_start:]
        if fatal_provider_error:
            print("AI_PIPELINE_ABORTED_EARLY:", fatal_provider_error[:300])
            break
        provider_errors = [message for message in batch_errors
                           if "AI provider HTTP " in message or "AI provider network error:" in message]
        if provider_errors:
            consecutive_provider_failures += 1
        else:
            consecutive_provider_failures = 0
        # If the provider is consistently rejecting requests (e.g. exhausted quota or
        # invalid credentials/model), stop early instead of spending hours retrying every
        # remaining batch. The final gate still blocks publication.
        if consecutive_provider_failures >= 3:
            remaining = len(events) - min(len(events), start + BATCH)
            detail = provider_errors[-1][:220] if provider_errors else "provider/network errors"
            errors.append(
                f"provider circuit breaker opened after {consecutive_provider_failures} consecutive failed batches; "
                f"{remaining} candidate items not attempted; last error: {detail}"
            )
            print("AI_PIPELINE_CIRCUIT_BREAKER opened after 3 consecutive provider failures; remaining candidates:", remaining)
            break

    # Never publish a partial run as successful. Keep deterministic importance untouched for failed items;
    # the validator blocks publication because the editorial status remains partial.
    scored = screened = translated = 0
    for e in events:
        key = event_key(e)
        x = decisions.get(key)
        if not x:
            e["ai_assessment"] = {"accepted":False, "pipeline_error":"AI result missing/invalid"}
            continue
        e["ai_assessment"] = {"accepted":x["accepted"], "confidence":x["confidence"],
            "reason_zh":x["reason_zh"], "screening_reason_zh":x["screening_reason_zh"],
            "event_key":x["event_key"], "proposed_score":x["score"]}
        e["ai_screening"] = {"accepted":x["accepted"], "reason_zh":x["screening_reason_zh"], "rule_pool":rules.get("name")}
        screened += 1
        if x["accepted"]:
            e["rule_importance"] = int(e.get("importance") or 0)
            e["importance"] = x["score"]
            e["importance_level"] = ("全球重大" if x["score"]>=90 else "国家重大" if x["score"]>=80 else "重要事件" if x["score"]>=70 else "值得关注" if x["score"]>=60 else "一般动态")
            e["importance_model"] = "Rule-pool AI scoring"
            scored += 1
        else:
            e["importance_model"] = "Rule-pool AI screening: rejected"
        if is_foreign_title(e.get("title")):
            e["title_zh"] = x["translation_zh"]
            e["title_zh_ai"] = x["translation_zh"]
            e["translation_model"] = "AI rule-pool translation"
            translated += 1
        elif not e.get("title_zh"):
            e["title_zh"] = x["translation_zh"] or e.get("title","")

    # Propagate the exact decision to copied event objects used by separate UI surfaces
    # (e.g. country section and GLOBAL TOP); otherwise a duplicate could bypass AI provenance.
    for copy in all_event_objects(d):
        key = event_key(copy)
        x = decisions.get(key)
        if not x:
            continue
        copy["ai_assessment"] = {"accepted":x["accepted"], "confidence":x["confidence"],
            "reason_zh":x["reason_zh"], "screening_reason_zh":x["screening_reason_zh"],
            "event_key":x["event_key"], "proposed_score":x["score"]}
        copy["ai_screening"] = {"accepted":x["accepted"], "reason_zh":x["screening_reason_zh"], "rule_pool":rules.get("name")}
        if x["accepted"]:
            copy["rule_importance"] = int(copy.get("rule_importance", copy.get("importance") or 0))
            copy["importance"] = x["score"]
            copy["importance_level"] = ("全球重大" if x["score"]>=90 else "国家重大" if x["score"]>=80 else "重要事件" if x["score"]>=70 else "值得关注" if x["score"]>=60 else "一般动态")
            copy["importance_model"] = "Rule-pool AI scoring"
        else:
            copy["importance_model"] = "Rule-pool AI screening: rejected"
        if is_foreign_title(copy.get("title")):
            copy["title_zh"] = x["translation_zh"]
            copy["title_zh_ai"] = x["translation_zh"]
            copy["translation_model"] = "AI rule-pool translation"
        elif not copy.get("title_zh"):
            copy["title_zh"] = x["translation_zh"] or copy.get("title","")

    removed = remove_rejected(d, decisions)
    # Re-rank visible sections using AI scores, never the pre-AI deterministic baseline.
    for tier in d.get("tiers", {}).values():
        for country in tier.values():
            country["events"].sort(key=lambda e: (int(e.get("importance", 0) or 0), e.get("published_at") or ""), reverse=True)
            # Country target_max is a ceiling, never a quota; omit accepted but low-value items below 50.
            quality_floor = int(country.get("selection_score_threshold", 50) or 50)
            ceiling = max(1, int(country.get("target_max", 20) or 20))
            country["events"] = [e for e in country["events"] if int(e.get("importance", 0) or 0) >= quality_floor][:ceiling]
            country["count"] = len(country["events"])
    d["supplement"].sort(key=lambda e: (int(e.get("importance", 0) or 0), e.get("published_at") or ""), reverse=True)
    visible_pool = []
    seen_visible = set()
    for tier in d.get("tiers", {}).values():
        for country in tier.values():
            for event in country.get("events", []):
                key = event_key(event)
                if key and key not in seen_visible:
                    seen_visible.add(key); visible_pool.append(event)
    for event in d.get("supplement", []):
        key = event_key(event)
        if key and key not in seen_visible:
            seen_visible.add(key); visible_pool.append(event)
    visible_pool.sort(key=lambda e: (int(e.get("importance", 0) or 0), e.get("published_at") or ""), reverse=True)
    d["global_top"] = visible_pool[:20]
    # The AI—not the deterministic baseline—chooses the final AI/LLM top 20.
    ai_candidates = [e for e in d.get("_ai_candidates", [])
                     if (decisions.get(event_key(e)) or {}).get("accepted") is True
                     and int(e.get("importance", 0) or 0) >= 50]
    ai_candidates.sort(key=lambda e: (int(e.get("importance", 0) or 0), e.get("published_at") or ""), reverse=True)
    # 20 is a ceiling, not a quota: publish only stories that pass the AI quality floor.
    d["ai_news"] = ai_candidates[:20]
    d["ai_news_count"] = len(d["ai_news"])
    d["ai_news_status"] = "ready" if d["ai_news"] else "empty"
    d.pop("_ai_candidates", None)
    # Rebuild final visible-event inventory and enforce that no visible event missed any task.
    final_events = all_events(d)
    missing = [event_key(e) for e in final_events if event_key(e) not in decisions or
        (decisions[event_key(e)]["accepted"] and not isinstance(e.get("ai_assessment"),dict))]
    status = "active" if not errors and not missing and screened == len(events) else "partial"
    providers_used = sorted({str(x.get("provider")) for x in decisions.values() if x.get("provider")})
    models_used = sorted({str(x.get("model")) for x in decisions.values() if x.get("model")})
    d["ai_editorial"] = {"status":status,
        "provider": providers_used[0] if len(providers_used) == 1 else ("mixed" if providers_used else "none"),
        "providers_used": providers_used, "models_used": models_used,
        "model": models_used[0] if len(models_used) == 1 else ("mixed" if models_used else "none"),
        "rule_pool":rules.get("name"), "candidate_count":len(events), "screened_count":screened,
        "scored_count":scored, "translated_count":translated, "rejected_count":removed,
        "failed_items":max(len(errors), sum(1 for event in events if event_key(event) not in decisions)), "unprocessed_items":sum(1 for event in events if event_key(event) not in decisions), "errors":errors[:20],
        "fallback":"Rule score is retained for failed AI results; publication gate blocks partial runs."}
    # Save a fully auditable A-variant result for later same-batch comparison with B.
    # This includes rejected and failed candidates, not only stories visible on the website.
    result_items = []
    for event in events:
        key = event_key(event)
        decision = decisions.get(key)
        row = {
            "id": key, "title": event.get("title", ""),
            "title_zh": (decision or {}).get("translation_zh") or event.get("title_zh") or "",
            "summary": event.get("summary") or event.get("description") or "",
            "source": event.get("source") or "",
            "url": event.get("url") or event.get("source_url") or "",
            "published_at": event.get("published_at") or "",
            "country": event.get("event_country") or event.get("country") or "",
            "tier": next((tier_name for tier_name, tier in d.get("tiers", {}).items()
                          if any((bucket.get("events") or []) and any(event_key(x) == key for x in bucket.get("events", []))
                                 for bucket in tier.values())), ""),
            "section": event.get("section") or "",
            "category": event.get("category") or "",
            "decision": ("keep" if decision and decision.get("accepted") else "reject" if decision else "failed"),
            "score": decision.get("score") if decision else None,
            "confidence": decision.get("confidence") if decision else None,
            "screening_reason_zh": decision.get("screening_reason_zh", "") if decision else "",
            "reason_zh": decision.get("reason_zh", "") if decision else "",
            "event_key": decision.get("event_key", key) if decision else key,
            "provenance": {
                "provider": decision.get("provider") if decision else None,
                "model": decision.get("model") if decision else None,
                "rule_pool": rules.get("name"),
                "screening": bool(decision),
                "scoring": bool(decision and decision.get("accepted")),
                "translation": bool(decision and (not is_foreign_title(event.get("title")) or usable_translation(event.get("title"), decision.get("translation_zh")))),
                "method": "live_api_response" if decision else "not_completed",
            },
        }
        result_items.append(row)
    batch_id = batch_id_from_ids(row["id"] for row in result_items)
    review_dir = ROOT / "data" / "ai_review"
    review_dir.mkdir(parents=True, exist_ok=True)
    a_result = {
        "schema_version": 1, "variant": "A", "batch_id": batch_id,
        "status": status, "generated_beijing": d.get("generated_beijing") or d.get("generated_at") or "",
        "candidate_count": len(events), "screened_count": screened, "scored_count": scored,
        "translated_count": translated, "failed_count": failed_count if "failed_count" in locals() else sum(1 for x in result_items if x["decision"] == "failed"),
        "provider": providers_used[0] if len(providers_used) == 1 else ("mixed" if providers_used else "none"),
        "providers_used": providers_used,
        "model": models_used[0] if len(models_used) == 1 else ("mixed" if models_used else "none"),
        "models_used": models_used,
        "items": result_items,
        "errors": errors[:20],
        "unprocessed_items": sum(1 for row in result_items if row["decision"] == "failed"),
    }
    (review_dir / "a_results.json").write_text(json.dumps(a_result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("AI_AB_A_RESULT batch_id=%s status=%s candidates=%d screened=%d providers=%s models=%s" %
          (batch_id, status, len(result_items), screened, ",".join(providers_used), ",".join(models_used)))
    d["importance_model"] = {"version":"Rule-pool AI", "principle":"Screening, importance, and translation are separate AI outputs governed by config/rule_pool.json"}
    DAILY.write_text(json.dumps(d, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    unprocessed_count = sum(1 for event in events if event_key(event) not in decisions)
    failed_count = max(len(errors), unprocessed_count)
    print("AI_PIPELINE_RESULT status=%s candidates=%d screened=%d scored=%d translated=%d rejected=%d failures=%d unprocessed=%d providers=%s models=%s" %
        (status,len(events),screened,scored,translated,removed,failed_count,unprocessed_count,
         ",".join(providers_used),",".join(models_used)))
    if errors:
        print("AI_PIPELINE_ERROR_SUMMARY count=%d" % len(errors))
        for message in errors[:12]:
            print("AI_PIPELINE_ERROR", message[:320])
        if len(errors) > 12:
            print("AI_PIPELINE_ERROR additional_errors=%d" % (len(errors)-12))
    if status != "active":
        raise SystemExit("AI PIPELINE BLOCKED: incomplete AI results; publication must not proceed")

if __name__ == "__main__":
    main()
