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
assert feedback_adjustment(1, 0, 2) == (-3, "applied", 3)
assert normalize_key("  Gemini  新模型! ") == "gemini-新模型"
assert level(90) == "全球重大" and level(59) == "一般动态"
print("Reader feedback calibration unit tests passed.")
