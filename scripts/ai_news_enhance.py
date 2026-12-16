#!/usr/bin/env python3
"""AI editorial rescoring with deterministic fallback to the existing rule score."""
import json
import os
import time
from pathlib import Path
from ai_client import configured, chat_json

ROOT = Path(__file__).resolve().parents[1]
DAILY = ROOT / "data" / "daily.json"
BATCH = max(5, min(25, int(os.getenv("AI_BATCH_SIZE", "20"))))
SYSTEM = """You are an evidence-grounded, politically neutral editor for a global news briefing.
Score each supplied news EVENT from 0 to 100 for reader information value. Judge the event and the
information it gives readers, not sensational wording, the country, political identity, party,
ideology, nationality, prestige of a named person, or the publisher's fame.

Use these weighted dimensions:
- Reader information value: 30 points. Does this materially help readers understand an event,
  learn something important, see a meaningful change, or make a better-informed decision?
- Actual or potential impact: 25 points. Consider scale, severity, people affected, and plausible
  consequences for technology, industry, economy, society, security, or daily life.
- Novelty and substantive progress: 20 points. Distinguish genuinely new findings, decisions,
  releases, applications, and developments from routine updates or recycled coverage.
- Importance and lasting significance: 15 points. Consider strategic relevance and whether the
  event may have durable effects beyond the immediate news cycle.
- Timeliness and need to know now: 10 points. Consider whether the development is current and
  warrants attention now; recency alone is not importance.

Use the same standard across countries and political viewpoints. Do not add or subtract points just
because an event concerns a particular country, political leader, party, ideology, or official role.
Political news can score highly when the event itself has meaningful consequences, but never due
to political preference or identity. Do not infer motives or facts not present in the supplied
title/summary.

For AI/LLM news, pay special attention to three dimensions:
1. NEW APPLICATIONS: new practical use cases and deployments in areas such as coding, agents,
   healthcare, science, education, finance, robotics, enterprise workflows, and consumer products.
2. NEW HEIGHTS / CAPABILITY FRONTIERS: meaningful advances in reasoning, coding, multimodality,
   context length, model efficiency, inference speed, benchmarks, agent autonomy, reliability, or
   other demonstrated capabilities. Consider whether the result represents a real step forward,
   not merely marketing claims.
3. NEW COMPETITION: meaningful competition among models, labs, platforms, and products, including
   launches, open-weight releases, benchmark shifts, pricing changes, market-share moves, funding,
   partnerships, acquisitions, and strategic positioning. Focus on what materially changes for
   users, developers, or the market, not company rivalry as spectacle.
Do not award points merely because a story mentions AI or a well-known lab. Score the actual
application, capability change, competitive significance, evidence, and reader value.

Research papers and academic work have no category-based penalty or score ceiling. Evaluate them
by originality, methodological credibility, potential significance, and evidence strength. Do not
penalize a finding solely because it is not yet commercialized, deployed, clinically validated, or
regulator-approved. Do distinguish hypotheses, preliminary results, replicated findings, and
demonstrated real-world effects; potential significance can still be high when evidence supports it.

Keep NEWS IMPORTANCE separate from EVIDENCE CONFIDENCE. A potentially important breaking claim
may have high importance but low confidence. Do not treat source count or publisher prestige as an
importance bonus; confidence should reflect what the supplied information supports. Duplicate
coverage of one event should have similar scores unless one item contains a material new development.
Preserve rule_score only as a weak prior, and change it when the event warrants. A low confidence
response should be flagged for fallback/review rather than silently treated as an authoritative AI
score.

Return JSON exactly as:
{"items":[{"id":"same input id","score":0,"confidence":0.0,"reason_zh":"简体中文、最多45字的可核验理由","event_key":"简短规范化事件键","translation_zh":"准确简体中文标题"}]}
Scores/confidence are numeric; confidence is 0..1. Never invent sources or facts."""
def all_events(d):
    rows=[]
    for tier in d.get("tiers", {}).values():
        for country in tier.values():
            rows.extend(country.get("events", []))
    rows.extend(d.get("global_top", []))
    rows.extend(d.get("supplement", []))
    rows.extend(d.get("ai_news", []))
    # Shared objects can appear in more than one displayed surface; deduplicate by object identity.
    seen=set(); out=[]
    for e in rows:
        if id(e) not in seen:
            seen.add(id(e)); out.append(e)
    return out

def main():
    d=json.loads(DAILY.read_text(encoding="utf-8"))
    events=all_events(d)
    if not configured():
        d["ai_editorial"]={"status":"disabled","provider":"OpenAI-compatible API","reason":"AI_API_KEY/AI_MODEL secrets not configured; deterministic rule scoring and existing translation fallbacks remain active."}
        DAILY.write_text(json.dumps(d,ensure_ascii=False,indent=2),encoding="utf-8")
        print("AI editorial scoring skipped: API credentials not configured; rules remain active.")
        return
    # Give every country a fair chance to receive AI scoring, then use remaining slots
    # for the strongest rule-ranked candidates. All AI/LLM items are always included so new
    # applications, capability frontiers, and competition are not crowded out by country news.
    country_groups=[]
    for tier_name,tier in d.get("tiers",{}).items():
        for country_name,c in tier.items():
            rows=sorted(c.get("events",[]),key=lambda x:int(x.get("importance",0)),reverse=True)
            if rows:
                country_groups.append(rows)
    supplement=sorted(d.get("supplement",[]),key=lambda x:int(x.get("importance",0)),reverse=True)
    ai=d.get("ai_news",[])
    selected=[]; seen=set()
    def add_candidate(e):
        key=str(e.get("id") or e.get("url") or e.get("title") or id(e))
        if key not in seen:
            seen.add(key); selected.append(e)
    # Round-robin the top 3 from each country before global fill; no country gets a score bonus.
    for rank in range(3):
        for rows in country_groups:
            if rank < len(rows):
                add_candidate(rows[rank])
    # Fill remaining scoring slots by rule score from all country and supplement candidates.
    pool=[e for rows in country_groups for e in rows]+supplement
    for e in sorted(pool,key=lambda x:int(x.get("importance",0)),reverse=True):
        add_candidate(e)
    # AI/LLM is a dedicated editorial priority; always score all its daily candidates.
    for e in ai:
        add_candidate(e)
    success=failed=0; errors=[]
    for start in range(0,len(selected),BATCH):
        chunk=selected[start:start+BATCH]
        payload={"items":[{"id":str(e.get("id") or e.get("url") or e.get("title") or i),
            "title":e.get("title",""),"summary":e.get("summary") or e.get("description") or "",
            "category":e.get("category",""),"country":e.get("event_country") or e.get("country") or "",
            "source":e.get("source",""),"published_at":e.get("published_at",""),
            "rule_score":int(e.get("importance",0))} for i,e in enumerate(chunk)]}
        try:
            result=chat_json(SYSTEM,payload,max_tokens=3500)
            returned={str(x.get("id")):x for x in result.get("items",[]) if isinstance(x,dict)}
            batch_missing = 0
            for i,e in enumerate(chunk):
                key=str(e.get("id") or e.get("url") or e.get("title") or i)
                x=returned.get(key)
                if not x:
                    batch_missing += 1
                    continue
                try: score=max(0,min(100,int(round(float(x.get("score"))))))
                except (TypeError,ValueError):
                    batch_missing += 1
                    continue
                try: confidence=max(0.0,min(1.0,float(x.get("confidence",0))))
                except (TypeError,ValueError): confidence=0.0
                e["ai_assessment"]={"confidence":round(confidence,2),"reason_zh":str(x.get("reason_zh",""))[:120],"event_key":str(x.get("event_key",""))[:100],"proposed_score":score}
                if confidence < 0.55:
                    e["importance_model"]="V25 rule fallback (AI confidence below 0.55)"
                    e["ai_assessment"]["accepted"]=False
                    batch_missing += 1
                    continue
                e["rule_importance"]=int(e.get("importance",0))
                e["importance"]=score
                e["importance_level"]=("全球重大" if score>=90 else "国家重大" if score>=80 else "重要事件" if score>=70 else "值得关注" if score>=60 else "一般动态")
                e["importance_model"]="AI editorial + V24 rules"
                e["ai_assessment"]["accepted"]=True
                zh=str(x.get("translation_zh","")).strip()
                if zh and any("\u3400" <= ch <= "\u9fff" for ch in zh) and len(zh)>=4:
                    e["title_zh_ai"]=zh
                success+=1
            if batch_missing:
                failed += 1
                errors.append(f"batch {start // BATCH + 1}: {batch_missing} missing, invalid, or low-confidence items")
                print(f"AI scoring batch incomplete: {batch_missing} items need retry/review.")
        except Exception as exc:
            failed+=1; errors.append(str(exc)[:250])
            print("AI scoring batch fallback:",str(exc)[:250])
        time.sleep(0.15)
    # Resort all lists whose ranking uses importance.
    for tier in d.get("tiers",{}).values():
        for c in tier.values():
            c["events"].sort(key=lambda e:(int(e.get("importance",0)),e.get("published_at") or ""),reverse=True)
    d["ai_news"].sort(key=lambda e:(int(e.get("importance",0)),e.get("published_at") or ""),reverse=True)
    d["ai_editorial"]={"status":"partial" if failed else "active","provider":"OpenAI-compatible API","model":os.environ.get("AI_MODEL"),
        "candidate_count":len(selected),"scored_count":success,"failed_batches":failed,"errors":errors[:3],
        "fallback":"V25 rule score retained for missing, invalid, or low-confidence AI responses; low-confidence proposed score and reason are retained for audit."}
    d["importance_model"]={"version":"AI+V25","principle":"AI-led, country-neutral reader-value scoring; rule score is fallback only; credibility is separate from importance; AI/LLM emphasizes applications, capability frontiers, and competition"}
    DAILY.write_text(json.dumps(d,ensure_ascii=False,indent=2),encoding="utf-8")
    print("AI editorial scoring:",success,"accepted;",failed,"failed batches;",len(selected),"candidates.")

if __name__=="__main__": main()
