#!/usr/bin/env python3
"""Reserve a bounded Gemini API request budget per Pacific quota day.

One production attempt reserves 60 HTTP attempts, including all retries across
scoring and translation. Two normal editions reserve at most 120 per Pacific
calendar day. The reservation is committed before any provider request.
"""
import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

DEFAULT_STATE = Path("data/ai_review/gemini_daily_budget.json")
DEFAULT_LOCAL = Path("/tmp/radar-ai-request-budget.json")
QUOTA_ZONE = ZoneInfo("America/Los_Angeles")

def quota_day_now():
    return datetime.now(QUOTA_ZONE).date().isoformat()

def initial_state(day):
    return {
        "schema_version": 1,
        "quota_timezone": "America/Los_Angeles",
        "quota_date": day,
        "max_attempts_per_quota_day": 120,
        "reserved_attempts": 0,
        "hard_quota_exhausted": False,
        "blocked_reason": "",
        "reservations": [],
    }

def reserve(state_path, local_path, run_id, run_attempt, event_name, quota_day=None,
            max_daily=120, per_run=60):
    day = quota_day or quota_day_now()
    if not state_path.exists():
        state = initial_state(day)
        changed = True
    else:
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise SystemExit(f"Quota budget state is unreadable; refusing API calls: {exc}")
        if not isinstance(state, dict) or state.get("schema_version") != 1:
            raise SystemExit("Quota budget state is invalid; refusing API calls.")
        if state.get("quota_date") != day:
            state = initial_state(day)
            changed = True
        else:
            changed = False
    state.setdefault("reservations", [])
    reservation_id = f"{run_id}:{run_attempt}"
    matching = next((x for x in state["reservations"] if x.get("reservation_id") == reservation_id), None)
    if state.get("hard_quota_exhausted"):
        allowed = False
        reason = state.get("blocked_reason") or "Google reported hard daily/project quota exhaustion; retry after the next Pacific quota reset."
    elif matching:
        allowed = True
        reason = "This GitHub run attempt already holds one 60-attempt reservation."
    elif int(state.get("reserved_attempts", 0)) + per_run > max_daily:
        allowed = False
        reason = f"Radar-News has already reserved {state.get('reserved_attempts', 0)}/{max_daily} attempts for the current Pacific quota day; no API calls will be made."
    else:
        allowed = True
        reason = "Daily quota-day budget reserved."
        state["reserved_attempts"] = int(state.get("reserved_attempts", 0)) + per_run
        state["max_attempts_per_quota_day"] = max_daily
        state["reservations"].append({
            "reservation_id": reservation_id,
            "run_id": str(run_id),
            "run_attempt": int(run_attempt),
            "event": event_name,
            "reserved_attempts": per_run,
            "reserved_at_utc": datetime.now(timezone.utc).isoformat(),
        })
        changed = True
    state_path.parent.mkdir(parents=True, exist_ok=True)
    if changed:
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    local_path.parent.mkdir(parents=True, exist_ok=True)
    local_path.write_text(json.dumps({
        "count": 0,
        "blocked": not allowed,
        "reason": reason,
        "quota_date": day,
        "reservation_id": reservation_id,
        "reserved_attempts": state.get("reserved_attempts", 0),
        "max_attempts_per_quota_day": max_daily,
    }, ensure_ascii=False) + "\n", encoding="utf-8")
    return {
        "allowed": allowed, "changed": changed, "quota_date": day,
        "reservation_id": reservation_id,
        "reserved_attempts": int(state.get("reserved_attempts", 0)),
        "max_daily": max_daily, "per_run": per_run, "reason": reason,
        "state": state,
    }

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--local-budget", type=Path, default=DEFAULT_LOCAL)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--run-attempt", required=True, type=int)
    parser.add_argument("--event", default="unknown")
    parser.add_argument("--quota-day", default=None, help="test override; defaults to current America/Los_Angeles date")
    parser.add_argument("--max-daily", type=int, default=120)
    parser.add_argument("--per-run", type=int, default=60)
    parser.add_argument("--github-output", type=Path, default=None)
    args = parser.parse_args()
    result = reserve(args.state, args.local_budget, args.run_id, args.run_attempt,
                     args.event, args.quota_day, args.max_daily, args.per_run)
    print("GEMINI_DAILY_BUDGET allowed=%s quota_date=%s reserved=%d/%d reservation=%s reason=%s" % (
        str(result["allowed"]).lower(), result["quota_date"], result["reserved_attempts"],
        result["max_daily"], result["reservation_id"], result["reason"]))
    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as handle:
            for key in ("allowed", "changed", "quota_date", "reservation_id", "reserved_attempts", "max_daily", "reason"):
                value = result[key]
                handle.write(f"{key}={str(value).lower() if isinstance(value, bool) else value}\n")

if __name__ == "__main__":
    main()
