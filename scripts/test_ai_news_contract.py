#!/usr/bin/env python3
"""Regression contract for daily AI/LLM news coverage and shared importance scoring."""
import datetime as dt
import runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
build = runpy.run_path(str(ROOT / "scripts" / "build_daily.py"))
scoring = runpy.run_path(str(ROOT / "scripts" / "score_importance.py"))
ai_editorial = runpy.run_path(str(ROOT / "scripts" / "ai_news_enhance.py"))
prompt = ai_editorial["BASE_SYSTEM"].lower()
source_ai = (ROOT / "scripts" / "ai_news_enhance.py").read_text(encoding="utf-8")
source_client = (ROOT / "scripts" / "ai_client.py").read_text(encoding="utf-8")
workflow = (ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
assert ai_editorial["BATCH"] >= 30, "AI batch cap must avoid hundreds of tiny requests for the full candidate pool"
def verify_retry_order():
    import tempfile, json, contextlib, io
    from unittest.mock import patch
    import ai_news_enhance as editor
    calls = []
    def respond(system, payload, **kwargs):
        ids = [r["id"] for r in payload["items"]]
        calls.append(ids)
        return {"items": [dict(id=k, accepted=True, score=85, confidence=.9,
            reason_zh="重大经济数据", screening_reason_zh="官方发布", event_key=k,
            translation_zh="经济数据发布") for k in ids if k != "b" or len(calls)>2]}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        daily = root / "daily.json"
        rows = [dict(id=k, title="经济数据发布"+k, published_at="2026-12-18T09:00:00Z") for k in "abcd"]
        daily.write_text(json.dumps(dict(generated_beijing="2026-12-18 18:00",
            tiers={"tier1":{"中国":{"events":rows}}}, supplement=[], global_top=[], _ai_candidates=[])))
        with patch.multiple(editor, ROOT=root, DAILY=daily, BATCH=2, configured=lambda:True, chat_json=respond), patch.object(editor.time,"sleep"), contextlib.redirect_stdout(io.StringIO()):
            editor.main()
        assert calls == [["a","b"],["c","d"],["b"]], calls
        audit=json.loads((root/"data/ai_review/a_results.json").read_text())
        assert audit["screened_count"]==4 and not audit["unprocessed_candidate_ids"]
verify_retry_order()
assert "AI_PIPELINE_CIRCUIT_BREAKER" in source_ai, "persistent provider failures must stop early with diagnostics"
assert "'10.0'" in source_client, "Gemini requests must be paced below free-tier RPM and with TPM margin"
assert "AI_MAX_REQUESTS_PER_RUN" in source_client and "AIQuotaExhausted" in source_client, "client must cap requests and stop immediately when daily quota is exhausted"
assert "AI_BATCH_SIZE: '80'" in workflow, "production workflow must use quota-efficient AI batch size"
assert "AI_MAX_REQUESTS_PER_RUN: '60'" in workflow, "production workflow must cap each run's Gemini requests"
assert "Reserve daily Gemini quota budget before any AI calls" in workflow, "persistent quota-day reservation must run before collection and AI calls"
assert "--max-daily 120" in workflow and "--per-run 60" in workflow, "at most two 60-attempt editions may reserve quota per Pacific day"
assert "Reserve daily Gemini quota budget before any AI calls" in workflow and "AI_REQUEST_BUDGET_FILE: /tmp/radar-ai-request-budget.json" in workflow, "production must use persistent daily reservation and shared per-run request budget"
assert "AI_REQUEST_BUDGET_FILE: /tmp/radar-ai-request-budget.json" in workflow and workflow.count("AI_REQUEST_BUDGET_FILE: /tmp/radar-ai-request-budget.json") >= 3, "scoring and translation must share one per-edition budget file"
assert "python scripts/reserve_gemini_daily_budget.py" in workflow and "cat /tmp/radar-ai-request-budget.json" in workflow, "edition budget must be reserved and initialized before AI calls"
assert "timeout-minutes: 30" in workflow, "news collection must not stall production indefinitely"
assert "precomputed/deterministic score" in prompt, "AI must ignore deterministic baseline scores"
assert '"rule_score":int(e.get("importance") or 0)' not in source_ai, "baseline score must not be passed to AI"
assert 'run: python scripts/score_importance.py' not in workflow, "deterministic scoring must not run before AI"
assert "report['_ai_candidates']=ai_events" in (ROOT / "scripts" / "build_daily.py").read_text(encoding="utf-8"), "AI must receive the full AI-news candidate pool"
assert "new applications" in prompt, "AI scoring prompt must value new applications"
assert "capability frontiers" in prompt, "AI scoring prompt must value new capability heights"
assert "material competition" in prompt, "AI scoring prompt must value meaningful competition"
assert "research is not automatically penalized" in prompt, "academic research must not receive a fixed category penalty"
assert "political identity" in prompt, "political neutrality rule missing"

feeds = build["AI_FEEDS"]
feed_names = {feed[0] for feed in feeds}
assert len(feeds) >= 25, f"AI/LLM source pool unexpectedly shrank: {len(feeds)}"
for expected in ("OpenAI News", "Google DeepMind", "Anthropic News Watch",
                 "NVIDIA AI Blog", "Alibaba Qwen", "DeepSeek",
                 "Reuters AI", "Financial Times AI", "TechCrunch AI",
                 "arXiv cs.AI", "arXiv cs.CL", "小互 AI 解读"):
    assert expected in feed_names, f"AI/LLM source missing: {expected}"

is_ai_related = build["is_ai_related"]
assert is_ai_related({"title": "OpenAI releases a new reasoning model"})
assert is_ai_related({"title": "New large language model benchmark results"})
assert not is_ai_related({"title": "Local football club wins weekend match",
                          "description": "The coach said AI once helped with training"})

now = dt.datetime.now(dt.timezone.utc)
def fixture(title, category, published_at, country="AI / LLM"):
    return {
        "title": title, "description": title, "category": category,
        "event_country": country, "published_at": published_at,
        "source_authority": 80, "source_count": 2,
        "sources": [{"source": "Publisher A"}, {"source": "Publisher B"}],
    }

fresh = fixture("Major AI model release changes enterprise capabilities",
                "AI/LLM", now.isoformat())
stale = fixture("Major AI model release changes enterprise capabilities",
                "AI/LLM", (now - dt.timedelta(days=5)).isoformat())
fresh_score = scoring["score"](dict(fresh))["importance"]
stale_score = scoring["score"](dict(stale))["importance"]
assert fresh_score > stale_score, (
    f"fresh AI news must outrank an otherwise identical stale item: fresh={fresh_score}, stale={stale_score}"
)
assert 0 <= fresh_score <= 100
assert scoring["score"](dict(fresh))["importance_model"] == scoring["score"](
    dict(fixture("Major central bank changes interest-rate policy", "宏观经济", now.isoformat()))
)["importance_model"], "AI and mainstream news must use the same importance model"

# Academic research must not receive a fixed penalty simply because the source is arXiv.
paper = fixture("A new method improves feature selection for Siamese Networks", "科技", now.isoformat(), country="GLOBAL")
paper_arxiv = dict(paper)
paper_arxiv["sources"] = [{"source": "arXiv", "link": "https://arxiv.org/abs/2610.39499"}]
paper_arxiv["source_count"] = 1
paper_publisher = dict(paper)
paper_publisher["sources"] = [{"source": "Research publisher", "link": "https://example.com/research"}]
paper_publisher["source_count"] = 1
assert scoring["score"](paper_arxiv)["importance"] == scoring["score"](paper_publisher)["importance"], (
    "academic source/type must not apply a fixed importance penalty"
)

# Country and political identity are not direct score factors.
same_us = fixture("Central bank announces a major interest-rate policy change", "宏观经济", now.isoformat(), country="美国")
same_other = fixture("Central bank announces a major interest-rate policy change", "宏观经济", now.isoformat(), country="巴西")
assert scoring["score"](same_us)["importance"] == scoring["score"](same_other)["importance"], (
    "the same event must receive the same deterministic score across countries"
)

# AI/LLM stories should explicitly detect applications, capability frontiers, and competition.
ai_breakthrough = fixture(
    "A new AI model sets a coding benchmark, launches a healthcare agent, and intensifies competition",
    "AI/LLM", now.isoformat(), country="GLOBAL"
)
scored_ai = scoring["score"](ai_breakthrough)
signals = scored_ai.get("ai_news_signals", {})
assert signals.get("new_applications", 0) > 0, f"new AI application not detected: {signals}"
assert signals.get("capability_frontier", 0) > 0, f"AI capability frontier not detected: {signals}"
assert signals.get("competition", 0) > 0, f"AI competition not detected: {signals}"

print(f"AI/LLM regression tests passed: {len(feeds)} configured feeds; neutral scoring, research parity, freshness, and AI innovation signals verified.")
