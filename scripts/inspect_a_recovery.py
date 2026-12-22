#!/usr/bin/env python3
"""Offline exact-snapshot planner. Does not call providers, publish, or authorize spend."""
import argparse
import collections
import hashlib
import json
import math
import re
import zipfile
from pathlib import Path

from editorial_policy import policy, fingerprint, MIN_CONFIDENCE
from gemini_sheet import freshness, verify_pack
from ai_news_enhance import is_foreign_title, usable_translation

FIELDS = ("id", "title", "summary", "country", "source", "published_at", "section")
EVIDENCE = ("title", "summary", "source", "published_at", "country", "url", "category")

def require(ok, message):
    if not ok:
        raise ValueError(message)

def finite_range(value, low, high):
    return type(value) in (int, float) and math.isfinite(value) and low <= value <= high

def load_archive(archive):
    with zipfile.ZipFile(archive) as z:
        def read(name):
            names = [n for n in z.namelist() if n.endswith("/" + name) or n == name]
            require(len(names) == 1, "missing or ambiguous archive member: " + name)
            return json.loads(z.read(names[0]))
        return read("gemini_review_input.json"), read("a_results.json")

def recovery(pack, audit, a_policy, b_policy):
    verify_pack(pack)
    shared = policy(pack.get("meta", {}).get("reader_guidance"))
    fp = fingerprint(shared)
    require(a_policy == b_policy == fp, "policy fingerprint differs: do not reuse")
    require(pack["batch_id"] == audit["batch_id"], "audit belongs to another batch")
    require(pack["generated_beijing"] == audit["generated_beijing"], "edition time differs")
    inputs = pack["items"]
    results = audit["items"]
    original = {r["id"]: r for r in inputs}
    records = {r["id"]: r for r in results}
    require(len(results) == len(records) == len(original), "audit missing or duplicate IDs")
    require(records.keys() == original.keys(), "audit ID set differs")
    valid, missing = [], []
    counts = collections.Counter()
    for item in inputs:
        key = item["id"]
        row = records[key]
        state = freshness(item, pack["generated_beijing"])
        req = {**{k:item[k] for k in FIELDS}, "time_check":state}
        why = []
        if row.get("decision") not in ("keep", "reject"):
            why.append("not_reviewed")
        if row.get("provenance", {}).get("method") != "live_api_response":
            why.append("not_live_a_response")
        if any(str(row.get(k) or "").strip() != str(item.get(k) or "").strip() for k in EVIDENCE):
            why.append("input_evidence_differs")
        if not finite_range(row.get("score"), 0, 100) or not finite_range(row.get("confidence"), 0, 1):
            why.append("invalid_numbers")
        if row.get("decision") == "keep" and (not finite_range(row.get("confidence"), MIN_CONFIDENCE, 1) or state != "eligible"):
            why.append("keep_gate")
        title = row.get("title_zh") or ""
        if not isinstance(title, str) or len(re.findall("[一-鿿]", title)) < 3 or (is_foreign_title(item["title"]) and not usable_translation(item["title"], title)):
            why.append("invalid_translation")
        if not all(isinstance(row.get(k),str) and row[k].strip() for k in ("reason_zh","screening_reason_zh","event_key")):
            why.append("invalid_reasons_or_event_key")
        if why:
            counts.update(why)
            missing.append({"id":key, "request":req, "recovery_reasons":why})
        else:
            valid.append(key)
    require(len(valid)+len(missing)==len(original), "recovery partition incomplete")
    return {"batch_id":pack["batch_id"],"generated_beijing":pack["generated_beijing"],
            "policy_sha256":fp,"policy_text":shared,
            "frozen_input_sha256":hashlib.sha256(json.dumps(pack, ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest(),
            "candidate_count":len(original),"provisionally_valid_ids":valid,"recovery":missing,"recovery_reason_counts":dict(counts),
            "note":"No provider calls or publication. Valid IDs are candidates for reuse only with verified original run logs and actual provider/model provenance. Full quality and paired release gates still required."}

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive",type=Path)
    p.add_argument("--a-policy",required=True,help="A_POLICY fingerprint from actual workflow log")
    p.add_argument("--b-policy",required=True,help="B_POLICY fingerprint from same-run handoff log")
    p.add_argument("--output",type=Path,required=True)
    o=p.parse_args()
    pack,audit=load_archive(o.archive)
    result=recovery(pack,audit,o.a_policy,o.b_policy)
    o.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("OFFLINE_RECOVERY", result["batch_id"],"total",result["candidate_count"],"provisional_valid",len(result["provisionally_valid_ids"]),"recovery",len(result["recovery"]),result["recovery_reason_counts"])

if __name__=="__main__":
    main()
