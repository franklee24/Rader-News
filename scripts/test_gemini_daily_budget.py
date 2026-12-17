#!/usr/bin/env python3
"""Tests for Pacific-day Gemini request reservations."""
import importlib.util
import json
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("reserve_budget", ROOT / "scripts/reserve_gemini_daily_budget.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        state, local = root/"daily.json", root/"local.json"
        a = module.reserve(state, local, "run-a", 1, "schedule", "2026-12-17")
        assert a["allowed"] and a["reserved_attempts"] == 60
        assert json.loads(local.read_text())["blocked"] is False
        # A second normal edition during the same Pacific quota date may reserve another 60.
        b = module.reserve(state, local, "run-b", 1, "schedule", "2026-12-17")
        assert b["allowed"] and b["reserved_attempts"] == 120
        # A third/manual run cannot reserve more attempts on the same quota date.
        c = module.reserve(state, local, "run-c", 1, "workflow_dispatch", "2026-12-17")
        assert not c["allowed"] and c["reserved_attempts"] == 120
        assert json.loads(local.read_text())["blocked"] is True
        # The next Pacific date starts a new quota window.
        d = module.reserve(state, local, "run-d", 1, "schedule", "2026-12-18")
        assert d["allowed"] and d["reserved_attempts"] == 60
        # A hard quota error poisons the rest of the Pacific day.
        state_data = json.loads(state.read_text())
        state_data["hard_quota_exhausted"] = True
        state_data["blocked_reason"] = "hard quota exhausted"
        state.write_text(json.dumps(state_data), encoding="utf-8")
        e = module.reserve(state, local, "run-e", 1, "schedule", "2026-12-18")
        assert not e["allowed"] and "hard quota exhausted" in e["reason"]
        # The same reservation is idempotent and does not reserve another 60.
        state2, local2 = root/"idempotent.json", root/"idempotent-local.json"
        first = module.reserve(state2, local2, "run-same", 1, "schedule", "2026-12-17")
        repeat = module.reserve(state2, local2, "run-same", 1, "schedule", "2026-12-17")
        assert first["allowed"] and repeat["allowed"] and repeat["reserved_attempts"] == 60
        assert len(repeat["state"]["reservations"]) == 1
    print("PASS: 60 per run, 120 per Pacific quota day, third-run rejection, daily reset, hard-quota poison, and idempotent reservation")

if __name__ == "__main__":
    main()
