#!/usr/bin/env python3
"""Rule-pool-driven AI screening, importance scoring, and title translation."""
import json
import hashlib
import os
import threading
import time
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from ai_client import configured, chat_json, AIQuotaExhausted, AIRequestBudgetExceeded, _model
from model_discovery import (
    NVIDIA_PRIORITY_MODELS,
    OPENROUTER_PRIORITY_FREE_MODELS,
    discover_models,
    is_model_not_found_error,
)

ROOT = Path(__file__).resolve().parents[1]
DAILY = ROOT / "data" / "daily.json"
RULE_POOL = ROOT / "config" / "rule_pool.json"
BATCH = max(2, min(100, int(os.getenv("AI_BATCH_SIZE", "80"))))


def batch_id_from_ids(ids):
    """Stable candidate-batch ID shared by A and B."""
    return hashlib.sha256("\n".join(sorted(str(value) for value in ids)).encode("utf-8")).hexdigest()[:20]

from editorial_policy import (
    EDITORIAL, policy, fingerprint, COUNTRY_FLOOR, COUNTRY_MAJOR_FLOOR,
    COUNTRY_COVERAGE_FLOOR, COUNTRY_NORMAL_TARGET, COUNTRY_HARD_CAP,
    AI_FLOOR, MIN_CONFIDENCE,
)
from gemini_sheet import freshness
from prepare_chatgpt_review import collect
from apply_chatgpt_review import distinct_events
COUNTRY_MINIMUM = COUNTRY_NORMAL_TARGET


def select_country_events(events, ceiling=COUNTRY_HARD_CAP, aliases=None):
    """Show up to 10-15 qualifying stories normally, scaling up to 30 when major news (>=70) warrants it."""
    hard_limit = min(COUNTRY_HARD_CAP, max(1, int(ceiling or COUNTRY_HARD_CAP)))
    ranked = distinct_events(
        [event for event in events if event.get("published_at") and event["importance"] >= COUNTRY_COVERAGE_FLOOR],
        hard_limit,
        aliases or {},
    )
    major = [event for event in ranked if event["importance"] >= COUNTRY_MAJOR_FLOOR]
    return ranked[:min(hard_limit, max(COUNTRY_MINIMUM, len(major)))]


BASE_SYSTEM = EDITORIAL
OUTPUT = """Return ONLY valid JSON: {"items":[{"id":"exact input id","accepted":true,"screening_reason_zh":"简体中文理由",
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
    guidance = Path("/tmp/radar_reader_rules.json")
    shared = policy(json.loads(guidance.read_text()) if guidance.exists() else None)
    source_rows = {r["id"]:r for r in collect(d)}
    d["policy_sha256"] = fingerprint(shared)
    print("A_POLICY",d["policy_sha256"])
    if not configured():
        d["ai_editorial"] = {"status":"disabled", "provider":"configured AI client",
            "candidate_count":len(events), "scored_count":0, "screened_count":0,
            "translated_count":0, "errors":["AI credentials/model not configured"]}
        DAILY.write_text(json.dumps(d, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
        raise SystemExit("AI PIPELINE BLOCKED: configure GEMINI_API_KEY or AI_API_KEY and model; no AI success claimed")

    system = shared + "\n" + OUTPUT + "\nKeep both specific Chinese reasons concise (up to 25 Chinese characters each); return every complete row and full translated headline."
    decisions = {}
    errors = []
    provider_name = "Gemini API" if os.getenv("GEMINI_API_KEY") and not os.getenv("AI_API_KEY") else "configured AI API"
    provider_model = _model()
    primary_errors = []
    fatal_provider_error = None

    previous = Path('/tmp/previous_edition.json')
    if previous.exists():
        prior = json.loads(previous.read_text())
        d['previous_generated_beijing'] = prior.get('generated_beijing','') if prior.get('generated_beijing','') < d.get('generated_beijing','') else prior.get('previous_generated_beijing','')

    # Retry malformed/partial responses; pool failed rows into smaller batches so one bad response
    # does not discard otherwise valid items. A single-item failure is recorded for the final gate.
    state_lock = threading.Lock()
    retry_rows = []
    def process_batch(batch, depth=0):
        nonlocal fatal_provider_error
        with state_lock:
            if fatal_provider_error:
                return
        ids = [event_key(e) for e in batch]
        payload = {"rule_pool_name": rules.get("name"), "items": [
            {**{k:source_rows[event_key(e)][k] for k in ("id","title","summary","country","source","published_at","section")},
             "time_check": freshness(source_rows[event_key(e)],d["generated_beijing"])
            } for e in batch]}
        batch_provider_err = None
        try:
            retry_system = system if depth == 0 else system + "\nRetry: return every requested ID. Translate every foreign headline into natural simplified Chinese, including rejected items. Preserve names and numbers; do not copy the original foreign headline as the translation."
            result = chat_json(retry_system, payload, max_tokens=min(18000, 1600 + 250 * len(batch)), timeout=60)
            returned = {str(x.get("id")):x for x in result.get("items",[]) if isinstance(x,dict)}
            missing = []
            accepted_map = {}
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
                    if x["accepted"] and (confidence < MIN_CONFIDENCE or freshness(source_rows[key],d["generated_beijing"])!="eligible"):
                        raise ValueError("confidence below configured minimum")
                    accepted_map[key] = {"accepted":x["accepted"], "score":score, "confidence":round(confidence,2),
                        "reason_zh":reason[:120], "screening_reason_zh":screen_reason[:120],
                        "event_key":str(x.get("event_key") or key)[:100], "translation_zh":translation,
                        "provider":provider_name,"model":provider_model}
                except (ValueError, TypeError) as exc:
                    missing.append((e, str(exc)))
            with state_lock:
                decisions.update(accepted_map)
                if missing:
                    # Retry only items whose result was missing/invalid. Reprocessing successful
                    # items wastes scarce provider quota and can turn one malformed response into
                    # a request storm.
                    if depth < 3:
                        retry_rows.extend(item for item, _ in missing)
                    else:
                        for e, why in missing:
                            errors.append(f"{event_key(e)[:60]}: {why}")
        except Exception as exc:
            message = str(exc)
            # Provider/network failures are batch-level outages (quota, auth, model, timeout).
            # Splitting those batches into individual calls multiplies requests and can exhaust
            # the provider quota; ai_client already retries transient errors with backoff.
            if isinstance(exc, (AIQuotaExhausted, AIRequestBudgetExceeded)):
                with state_lock:
                    fatal_provider_error = message[:500]
                    errors.append(f"{','.join(ids)[:80]}: {message[:240]}")
                print("AI_PIPELINE_STOP", type(exc).__name__, message[:300], flush=True)
                batch_provider_err = message[:240]
            elif isinstance(exc, RuntimeError) and (
                message.startswith("AI provider HTTP ")
                or message.startswith("AI provider network error:")
            ):
                http = re.match(r"^AI provider HTTP ([0-9]{3})(?=:| |$)", message)
                code = http.group(1) if http else "network_error"
                with state_lock:
                    errors.append(f"{','.join(ids)[:80]}: {message[:240]}")
                    if code in ("401", "403", "404", "413"):
                        fatal_provider_error = f"non-retryable HTTP {code}: {message[:240]}"
                # Preserve the status even if downstream auditing fails; never log the provider body here.
                print("AI_PROVIDER_FAILURE", "status=" + code, f"batch_size={len(ids)}", flush=True)
                batch_provider_err = message[:240]
            elif len(batch) > 1 and depth < 3:
                # Split only response/JSON/schema failures, where smaller output can recover.
                with state_lock:
                    retry_rows.extend(batch)
            else:
                with state_lock:
                    errors.append(f"{','.join(ids)[:80]}: {message[:180]}")
        time.sleep(0.1)
        return batch_provider_err

    # Free-model provider pool. When alternative free providers are configured, every
    # provider (including the Gemini primary, bounded by its daily reservation) pulls
    # work from one shared queue concurrently, so a slow/503 provider never blocks the
    # edition and the full 2,000-3,000 item candidate pool finishes well inside the job.
    cf_account = os.getenv("RADAR_CF_ACCOUNT_ID") or os.getenv("CLOUDFLARE_ACCOUNT_ID") or os.getenv("CF_ACCOUNT_ID")
    cf_token = os.getenv("RADAR_CF_API_TOKEN") or os.getenv("CLOUDFLARE_API_TOKEN") or os.getenv("CF_API_TOKEN")
    # (name, key, base_url, model, request cap, workers, chunks per request)
    alternatives = [
        ("NVIDIA", os.getenv("RADAR_NVIDIA_FALLBACK_KEY"), "https://integrate.api.nvidia.com/v1", "nvidia/nemotron-3.5-super-vl-120b-a12b", 260, 4, 2),
        ("OpenRouter", os.getenv("RADAR_OPENROUTER_FALLBACK_KEY"), "https://openrouter.ai/api/v1", "nvidia/nemotron-3-ultra-550b-a55b:free", 160, 2, 2),
        ("Cloudflare", cf_token if cf_account else None, f"https://api.cloudflare.com/client/v4/accounts/{cf_account}/ai/v1" if cf_account else "", "@cf/openai/gpt-oss-20b", 120, 1, 1),
        ("Groq", os.getenv("RADAR_GROQ_FALLBACK_KEY"), "https://api.groq.com/openai/v1", "openai/gpt-oss-120b", 120, 1, 1),
    ]
    pool_mode = any(alt[1] and alt[2] for alt in alternatives)

    if not pool_mode:
        consecutive_provider_failures = 0
        primary_breaker_threshold = 2
        # Complete the first pass before pooling invalid rows across batches.
        pending = events
        for depth in range(4):
            if not pending or fatal_provider_error or consecutive_provider_failures >= primary_breaker_threshold:
                break
            width = BATCH if depth == 0 else max(1, BATCH // (2 ** depth))
            retry_rows = []
            print("AI_REVIEW_PASS", depth, "pending", len(pending), "width", width)
            for start in range(0, len(pending), width):
                error_start = len(errors)
                process_batch(pending[start:start+width], depth)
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
                if consecutive_provider_failures >= primary_breaker_threshold:
                    remaining = len(pending) - min(len(pending), start + width)
                    detail = provider_errors[-1][:220] if provider_errors else "provider/network errors"
                    errors.append(
                        f"provider circuit breaker opened after {consecutive_provider_failures} consecutive failed batches; "
                        f"{remaining} candidate items not attempted; last error: {detail}"
                    )
                    print(f"AI_PIPELINE_CIRCUIT_BREAKER opened after {consecutive_provider_failures} consecutive provider failures; remaining candidates:", remaining)
                    break

            pending = [e for e in retry_rows if event_key(e) not in decisions]
    else:
        import collections
        chunk_size = max(4, int(os.getenv("AI_POOL_CHUNK", "12")))
        deadline = time.monotonic() + max(120, int(os.getenv("AI_POOL_DEADLINE_SECONDS", "1500")))
        members = []
        if configured():
            try:
                primary_cap = int(os.getenv("AI_MAX_REQUESTS_PER_RUN", "60"))
            except ValueError:
                primary_cap = 60
            members.append({"name": provider_name, "model": provider_model, "workers": 1,
                            "chunks": max(1, BATCH // chunk_size),
                            "endpoint": {"name": provider_name, "api_key": os.getenv("AI_API_KEY") or os.getenv("GROQ_API_KEY") or os.getenv("GEMINI_API_KEY"),
                                         "base_url": __import__("ai_client")._base_url(), "model": provider_model,
                                         "budget_file": os.getenv("AI_REQUEST_BUDGET_FILE"), "max_requests": primary_cap,
                                         "min_interval": float(os.getenv("AI_MIN_REQUEST_INTERVAL", "10.0")), "max_retries": 2}})
        fallback_interval = float(os.getenv("AI_FALLBACK_MIN_INTERVAL", "1.0"))
        for name, key, url, model, cap, workers, chunks in alternatives:
            if not key or not url:
                continue
            if name == "OpenRouter" and not model.endswith(":free"):
                continue
            if name == "NVIDIA":
                models = discover_models(url, key, (model,) + NVIDIA_PRIORITY_MODELS, free_only=False, limit=10)
            elif name == "OpenRouter":
                models = discover_models(url, key, (model,) + OPENROUTER_PRIORITY_FREE_MODELS, free_only=True, limit=8)
            else:
                models = [model]
            initial_model = models[0]
            budget_path = Path("/tmp/radar-" + name.lower() + "-recovery-budget.json")
            budget_path.write_text(json.dumps({"count": 0}))
            members.append({"name": name, "model": initial_model, "models": models, "model_idx": 0,
                            "workers": workers, "chunks": chunks,
                            "endpoint": {"name": name, "api_key": key, "base_url": url, "model": initial_model,
                                         "budget_file": str(budget_path), "max_requests": cap,
                                         "min_interval": fallback_interval, "max_retries": 2}})
        for m in members:
            m.setdefault("models", [m["model"]])
            m.setdefault("model_idx", 0)
            m.update(disabled=False, cooldown_until=0.0, streak=0, calls=0, ok=0, reason="")
        work = collections.deque({"rows": events[i:i + chunk_size], "depth": 0, "tries": 0}
                                 for i in range(0, len(events), chunk_size))
        cond = threading.Condition()
        inflight = [0]
        pool_errors = []
        print("AI_POOL_START candidates", len(events), "chunks", len(work), "providers",
              ",".join(f"{m['name']}x{m['workers']}" for m in members), flush=True)

        def rescue_translation_ai(title, endpoint):
            """Tiny single-item AI translation request used only after full-batch retries fail."""
            try:
                resp = chat_json(
                    "Translate the following news headline into natural, faithful Simplified Chinese. "
                    'Preserve names, numbers, negation, and uncertainty. Return ONLY JSON: {"translation_zh":"..."}',
                    {"title": str(title or "")},
                    max_tokens=300,
                    timeout=35,
                    provider=endpoint,
                )
                return str(resp.get("translation_zh") or "").strip()
            except Exception:
                return ""

        def validate(batch, result, pname, pmodel, depth=0, endpoint=None):
            returned = {str(x.get("id")): x for x in result.get("items", []) if isinstance(x, dict)}
            good, bad = {}, []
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
                        if depth >= 2:
                            if not x["accepted"]:
                                # Rejected items are removed from all published surfaces; do not block
                                # an entire 2,000+ story edition on an untranslatable rejected headline.
                                print(f"AI_POOL_REJECT_UNTRANSLATED id={key[:24]} title={str(e.get('title'))[:60]!r}", flush=True)
                            else:
                                rescued = rescue_translation_ai(e.get("title"), endpoint) if endpoint else ""
                                if usable_translation(e.get("title"), rescued):
                                    translation = rescued
                                else:
                                    print(
                                        f"AI_POOL_TRANSLATION_RETRY id={key[:24]} depth={depth} "
                                        f"title={str(e.get('title'))[:60]!r} got={translation[:40]!r}",
                                        flush=True,
                                    )
                                    raise ValueError("foreign headline translation missing/invalid")
                        else:
                            raise ValueError("foreign headline translation missing/invalid")
                    if x["accepted"] and (confidence < MIN_CONFIDENCE or freshness(source_rows[key], d["generated_beijing"]) != "eligible"):
                        raise ValueError("confidence below configured minimum")
                    good[key] = {"accepted": x["accepted"], "score": score, "confidence": round(confidence, 2),
                                 "reason_zh": reason[:120], "screening_reason_zh": screen_reason[:120],
                                 "event_key": str(x.get("event_key") or key)[:100], "translation_zh": translation,
                                 "provider": pname, "model": pmodel}
                except (ValueError, TypeError) as exc:
                    bad.append((e, str(exc)))
            return good, bad

        def requeue(chunk, failed_rows=None, why=""):
            rows = [e for e in (failed_rows if failed_rows is not None else chunk["rows"]) if event_key(e) not in decisions]
            if not rows:
                return
            if failed_rows is not None:
                if chunk["depth"] >= 5:
                    pool_errors.extend(f"{event_key(e)[:60]}: {why}" for e in rows)
                    return
                step = max(1, len(rows) // 2) if chunk["depth"] >= 1 else len(rows)
                for i in range(0, len(rows), step):
                    work.append({"rows": rows[i:i + step], "depth": chunk["depth"] + 1, "tries": 0})
            elif chunk["tries"] >= 10:
                pool_errors.extend(f"{event_key(e)[:60]}: provider attempts exhausted ({why[:80]})" for e in rows)
            else:
                work.appendleft({"rows": rows, "depth": chunk["depth"], "tries": chunk["tries"] + 1})

        def worker(member):
            while True:
                with cond:
                    while True:
                        now = time.monotonic()
                        if member["disabled"] or now > deadline:
                            cond.notify_all()
                            return
                        if work:
                            cd_left = member["cooldown_until"] - now
                            if cd_left > 0:
                                cond.wait(min(5.0, cd_left))
                                continue
                            break
                        # No queued work right now; keep waiting while any request is in flight
                        # or another provider still has pending items to recover after cooldown.
                        if inflight[0] > 0:
                            cond.wait(2)
                            continue
                        cond.notify_all()
                        return
                    taken = [work.popleft() for _ in range(min(member["chunks"], len(work)))]
                    inflight[0] += 1
                batch = [e for c in taken for e in c["rows"] if event_key(e) not in decisions]
                error = None
                fatal = False
                model_missing = False
                good, bad = {}, []
                used_endpoint = dict(member["endpoint"])
                used_model = used_endpoint["model"]
                if batch:
                    payload = {"rule_pool_name": rules.get("name"), "items": [
                        {**{k: source_rows[event_key(e)][k] for k in ("id", "title", "summary", "country", "source", "published_at", "section")},
                         "time_check": freshness(source_rows[event_key(e)], d["generated_beijing"])} for e in batch]}
                    depth = max(c["depth"] for c in taken)
                    retry_system = system if depth == 0 else system + "\nRetry: return every requested ID. Translate every foreign headline into natural simplified Chinese, including rejected items. Preserve names and numbers; do not copy the original foreign headline as the translation."
                    try:
                        member["calls"] += 1
                        result = chat_json(retry_system, payload, max_tokens=min(16000, 1400 + 230 * len(batch)),
                                           timeout=int(os.getenv("AI_POOL_TIMEOUT", "75")), provider=used_endpoint)
                        good, bad = validate(batch, result, member["name"], used_model, depth=depth, endpoint=used_endpoint)
                    except (AIQuotaExhausted, AIRequestBudgetExceeded) as exc:
                        error, fatal = str(exc)[:200], True
                    except Exception as exc:
                        error = str(exc)[:200]
                        model_missing = is_model_not_found_error(error)
                        fatal = bool(re.match(r"^AI provider HTTP (401|403|413)", error))
                with cond:
                    inflight[0] -= 1
                    if error:
                        for c in taken:
                            requeue(c, why=error)
                        if model_missing:
                            models = member.get("models") or [used_model]
                            if used_model == member["endpoint"]["model"]:
                                next_idx = member.get("model_idx", 0) + 1
                                if next_idx < len(models):
                                    next_model = models[next_idx]
                                    member["model_idx"] = next_idx
                                    member["model"] = next_model
                                    member["endpoint"]["model"] = next_model
                                    member["streak"] = 0
                                    print(
                                        "AI_POOL_MODEL_FAILOVER", member["name"],
                                        f"from={used_model}", f"to={next_model}",
                                        flush=True,
                                    )
                                else:
                                    member["disabled"] = True
                                    member["reason"] = f"all models 404/unavailable; last={used_model}: {error[:120]}"
                                    print("AI_POOL_PROVIDER_DISABLED", member["name"], "all_models_404", error[:160], flush=True)
                        else:
                            member["streak"] += 1
                            if fatal:
                                member["disabled"] = True
                                member["reason"] = error
                                print("AI_POOL_PROVIDER_DISABLED", member["name"], "fatal", error[:160], flush=True)
                            elif member["streak"] >= 4:
                                # Cooldown instead of permanent disablement so transient 429/503 spikes
                                # never strand hundreds of remaining candidates.
                                member["cooldown_until"] = time.monotonic() + 20.0
                                member["streak"] = 0
                                member["reason"] = f"transient cooldown: {error[:140]}"
                                print("AI_POOL_PROVIDER_COOLDOWN", member["name"], "seconds=20", error[:140], flush=True)
                    else:
                        member["streak"] = 0
                        member["ok"] += 1
                        decisions.update(good)
                        if bad:
                            bad_by_depth = {}
                            for e, why in bad:
                                bad_by_depth.setdefault(id(e), (e, why))
                            rows = [e for e, _ in bad_by_depth.values()]
                            requeue({"rows": rows, "depth": max(c["depth"] for c in taken), "tries": 0},
                                    failed_rows=rows, why=bad[0][1])
                    cond.notify_all()
                if len(decisions) and member["ok"] and member["ok"] % 10 == 0 and not error:
                    print("AI_POOL_PROGRESS", member["name"], "decided", len(decisions), "/", len(events), flush=True)

        threads = [threading.Thread(target=worker, args=(m,), daemon=True)
                   for m in members for _ in range(m["workers"])]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        leftover = [e for e in events if event_key(e) not in decisions]
        print("AI_POOL_DONE decided", len(decisions), "/", len(events), "leftover", len(leftover),
              "calls", {m["name"]: f"{m['ok']}/{m['calls']}" for m in members}, flush=True)
        if leftover:
            errors.extend(pool_errors[:50] or [f"{len(leftover)} candidates unprocessed (pool deadline or all providers disabled)"])
            for m in members:
                if m["reason"]:
                    errors.append(f"{m['name']} status: {m['reason'][:160]}")

    # Keep all original candidates for the audit, not for display. A partial run stays blocked.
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
    unprocessed_ids = sorted(event_key(e) for e in events if event_key(e) not in decisions)

    def reviewed_keepers(rows):
        # Base scores or an older assessment do not authorize a current-edition listing.
        return [e for e in rows if decisions.get(event_key(e), {}).get("accepted") is True]

    for tier in d.get("tiers", {}).values():
        for country in tier.values():
            country["events"] = reviewed_keepers(country.get("events", []))
    for section in ("global_top", "supplement", "ai_news", "_ai_candidates"):
        d[section] = reviewed_keepers(d.get(section, []))
    # Re-rank visible sections using AI scores, never the pre-AI deterministic baseline.
    for name,tier in d.get("tiers", {}).items():
        for country in tier.values():
            ceiling=COUNTRY_HARD_CAP
            country.update(target_min=COUNTRY_MINIMUM, target_max=ceiling, selection_score_threshold=COUNTRY_COVERAGE_FLOOR)
            country["events"] = select_country_events(country["events"], ceiling)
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
    # The AI—not the deterministic baseline—chooses the final AI/LLM top 30.
    ai_candidates = [e for e in d.get("_ai_candidates", [])
                     if (decisions.get(event_key(e)) or {}).get("accepted") is True
                     and int(e.get("importance", 0) or 0) >= AI_FLOOR]
    ai_candidates.sort(key=lambda e: (int(e.get("importance", 0) or 0), e.get("published_at") or ""), reverse=True)
    # 30 is a ceiling, not a quota: publish only stories that pass the AI quality floor.
    d["ai_news"] = distinct_events(ai_candidates,30,{})
    d["ai_news_count"] = len(d["ai_news"])
    d["ai_news_status"] = "ready" if d["ai_news"] else "empty"
    d.pop("_ai_candidates", None)
    # Rebuild final visible-event inventory and enforce that no visible event missed any task.
    final_events = all_events(d)
    missing = [event_key(e) for e in final_events if event_key(e) not in decisions or
        (decisions[event_key(e)]["accepted"] and not isinstance(e.get("ai_assessment"),dict))]
    status = "active" if not errors and not missing and not unprocessed_ids and screened == len(events) else "partial"
    d["ai_editorial"] = {"status":status, "provider":" / ".join(sorted({x["provider"] for x in decisions.values()})),
        "model":"per-item",
        "rule_pool":rules.get("name"), "candidate_count":len(events), "screened_count":screened,
        "scored_count":scored, "translated_count":translated, "rejected_count":removed,
        "failed_items":max(len(errors), len(unprocessed_ids)), "unprocessed_items":len(unprocessed_ids), "errors":errors[:20],
        "fallback":"Unreviewed candidates are excluded from all lists and retained in the audit; partial results cannot publish."}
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
                "provider": (decision or {}).get("provider", "not_completed"),
                "model": (decision or {}).get("model", "not_completed"),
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
        "translated_count": translated, "failed_count": len(unprocessed_ids),
        "provider": " / ".join(sorted({x["provider"] for x in decisions.values()})),
        "model": "per-item",
        "primary_errors": primary_errors[:20],
        "provider_counts": {p:sum(x["provider"]==p for x in decisions.values()) for p in {x["provider"] for x in decisions.values()}},
        "items": result_items,
        "errors": errors[:20],
        "unprocessed_items": len(unprocessed_ids),
        "unprocessed_candidate_ids": unprocessed_ids,
    }
    (review_dir / "a_results.json").write_text(json.dumps(a_result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("AI_AB_A_RESULT batch_id=%s status=%s candidates=%d" % (batch_id, status, len(result_items)))
    d["importance_model"] = {"version":"Rule-pool AI", "principle":"Screening, importance, and translation are separate AI outputs governed by config/rule_pool.json"}
    DAILY.write_text(json.dumps(d, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    unprocessed_count = len(unprocessed_ids)
    if unprocessed_ids:
        print("AI_PIPELINE_UNPROCESSED_IDS", json.dumps(unprocessed_ids[:20]),
              f"showing {min(20, unprocessed_count)}/{unprocessed_count}; full list in a_results.json")
    failed_count = max(len(errors), unprocessed_count)
    print("AI_PIPELINE_RESULT status=%s candidates=%d screened=%d scored=%d translated=%d rejected=%d failures=%d unprocessed=%d" %
        (status,len(events),screened,scored,translated,removed,failed_count,unprocessed_count))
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
