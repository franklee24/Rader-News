#!/usr/bin/env python3
"""Export the exact production candidate batch for a user-operated Gemini web conversation review."""
import csv
import hashlib
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DAILY = ROOT / "data" / "daily.json"
OUT = ROOT / "data" / "ai_review"
MAX_ITEMS = max(1, int(os.getenv("GEMINI_WEB_REVIEW_MAX_ITEMS", "20000")))
FIELDS = ["id", "title", "title_zh_existing", "summary", "source", "url",
          "published_at", "country", "tier", "section", "category", "review_part"]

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
        raise SystemExit(f"Candidate batch hit CHATGPT_REVIEW_MAX_ITEMS={MAX_ITEMS}; refusing silent truncation.")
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
    (OUT / "gemini_review_input.json").write_text(json.dumps(pack, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with (OUT / "gemini_review_input.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(items)
    prompt = f"""# Radar-News 双方案 B：Gemini 网页对话式新闻编辑

本批次 ID：{batch_id}
候选新闻总数：{len(items)}
采集时间（北京时间）：{meta["generated_beijing"]}

请在 Gemini 网页中使用附件 gemini_review_input.csv 对**全部候选行**逐条执行新闻编辑，不要仅处理前几条，不要为了凑够数量而保留低价值新闻。若可用，请使用数据分析/代码工具分批处理文件，并将最终完整 JSON 保存为可下载的 gemini_response.json，不要在聊天正文中粘贴数千条结果。

## 任务
1. 根据输入证据和新闻编辑规则池进行筛选。只有存在明确理由（重复、明显无关、低信号、无法核实且不可用等）才拒绝；不因国家、政治立场、媒体名气或非主流来源而自动拒绝。结果必须是 keep 或 reject，不要按数量配额凑数。
2. 对每条新闻独立给出 0–100 重要性分数；分数不是是否入选的替代品。
3. 给出简体中文分类（如国际政治、宏观经济、科技与 AI、安全与国防、医疗健康、社会民生、商业、科学研究或其他；按内容判断，不必强行套类）。
4. 对外文标题忠实翻译为简体中文，保留人物、机构、数字、归因和不确定性；不要把资产规模写成已发生损失或缴纳税额。
5. 给出中文筛选理由、评分理由；证据不充分时降低 confidence，并在 facts_to_verify 中列明最多 2 项待核实事实。不可编造事实。

## 输出格式（严格）
只创建有效 UTF-8 JSON 文件，顶层必须为：
{{
  "schema_version": 2,
  "batch_id": "{batch_id}",
  "candidate_count": {len(items)},
  "generated_beijing": "{meta["generated_beijing"]}",
  "items": [
    {{
      "id": "原样保留输入 id",
      "title": "逐字保留输入 title",
      "summary": "逐字保留输入 summary，可为空",
      "source": "逐字保留输入 source，可为空",
      "url": "逐字保留输入 url，可为空",
      "published_at": "逐字保留输入 published_at，可为空",
      "country": "逐字保留输入 country",
      "tier": "逐字保留输入 tier，可为空",
      "section": "逐字保留输入 section",
      "category": "逐字保留输入 category，可为空",
      "decision": "keep 或 reject",
      "score": 0,
      "confidence": 0.0,
      "category_zh": "简体中文分类",
      "title_zh": "简体中文标题",
      "screening_reason_zh": "简体中文筛选理由，不超过 60 字",
      "reason_zh": "简体中文评分理由，不超过 60 字",
      "event_key": "简短且稳定的事件归类键",
      "facts_to_verify": []
    }}
  ]
}}

必须做到：输入每一个 id 恰好对应一个输出对象；不得新增、遗漏、改写、重复任何 id。为每个对象原样回填输入 CSV 的 title、summary、source、url、published_at、country、tier、section、category 字段（缺失值保持空，不得猜测），这样结果文件可单独导入和审计。

如果单次输出无法承载全部结果，不要截断或谎称已完成。按 CSV 的 review_part 列分批，分别创建 JSON 文件 `gemini_response_part_001.json`、`gemini_response_part_002.json` 等。每个分片仍需输出完整的每条字段，并将顶层设为：schema_version=2、batch_id=本批完整原始 batch_id、candidate_count=完整候选总数、generated_beijing=原采集时间、part_index=从 1 开始、parts_total=分片总数、part_candidate_count=本分片 items 数、part_ids_hash=SHA-256(本分片所有 id 排序后用真实换行符连接的 UTF-8 字节，再取前 20 位十六进制)、items=本分片结果。每个分片必须非空、ID 不重复，且所有分片合并后必须覆盖原始 CSV 每一个 ID 恰好一次。每条结果只能有 decision=keep/reject，score 为 0–100 数值，confidence 为 0–1 数值。输入标题本身已是简体中文时可保留；外文标题必须翻译。对于疑似同一事件的多条报道，event_key 应一致或高度一致。不要参考输入中的既有标题译文作为准确性依据，也不要使用任何既有规则分数来决定筛选或新分数。

这是人工交接路径：不要声称调用了 API；完成后交付 gemini_response.json 文件。
"""
    (OUT / "gemini_review_prompt.md").write_text(prompt, encoding="utf-8")
    print(f"GEMINI_WEB_REVIEW_BATCH batch_id={batch_id} candidates={len(items)}")
    print(f"CSV: {OUT / 'chatgpt_review_input.csv'}")
    print(f"JSON: {OUT / 'chatgpt_review_input.json'}")
    print(f"Prompt: {OUT / 'chatgpt_review_prompt.md'}")

if __name__ == "__main__":
    main()
