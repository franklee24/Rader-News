#!/usr/bin/env python3
"""Unit tests for conservative reader-feedback score calibration."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from apply_reader_feedback import feedback_adjustment, level, normalize_key

assert feedback_adjustment(1, 0, 0) == (0, "insufficient_sample", 1)
assert feedback_adjustment(1, 1, 1) == (0, "no_clear_direction", 3)
assert feedback_adjustment(3, 0, 0) == (8, "applied", 3)
assert feedback_adjustment(0, 0, 3) == (-8, "applied", 3)
assert feedback_adjustment(2, 1, 0) == (5, "applied", 3)
assert feedback_adjustment(0, 1, 2) == (-5, "applied", 3)
assert normalize_key("  Gemini  新模型! ") == "gemini-新模型"
assert level(90) == "全球重大" and level(59) == "一般动态"

from editorial_policy import policy
from reader_rules import examples, split_preference_signals, synthesize_preference_profile

raw_items = [
    {"event_key": "ai-agent-production-deployment", "title": "开源编程智能体在大型代码库实测落地", "higher_count": 1, "acceptable_count": 0, "lower_count": 0},
    {"event_key": "ai-ceo-marketing-panel", "title": "某科技高管出席圆桌畅谈未来愿景", "higher_count": 0, "acceptable_count": 0, "lower_count": 1},
    {"event_key": "fed-rate-decision", "title": "美联储宣布维持基准利率不变", "higher_count": 0, "acceptable_count": 2, "lower_count": 0},
]
rows = examples(raw_items)
assert len(rows) == 3
signals = split_preference_signals(rows)
assert len(signals["higher"]) == 1 and len(signals["lower"]) == 1 and len(signals["acceptable"]) == 1

def fake_chat(prompt, max_tokens=2500):
    if '"labels"' in prompt:
        return {"labels": [9, 10, 0]}, "mock-gemini"
    return {
        "summary_zh": "偏好有真实落地数据与工程增量的技术及宏观政策，反感空泛公关表态。",
        "boost_screening_and_scoring": ["AI与科技报道含真实实测部署、开源代码或明确政策细则时优先保留(keep)并上调重要性"],
        "tighten_screening_and_lower_scoring": ["无具体产品/政策落地的会议发言、公关愿景表态从严筛除(reject)或压低分数"],
    }, "mock-gemini"

profile = synthesize_preference_profile(rows, chat_fn=fake_chat)
assert profile["status"] == "active" and profile["id"] == "reader-preference-90d"
assert len(profile["boost_screening_and_scoring"]) == 1
assert len(profile["tighten_screening_and_lower_scoring"]) == 1
merged_policy = policy(profile)
assert "reader-preference-90d" in merged_policy and "优先保留(keep)" in merged_policy and "从严筛除(reject)" in merged_policy

print("Reader feedback calibration and fine-grained preference synthesis unit tests passed.")
