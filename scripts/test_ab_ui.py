#!/usr/bin/env python3
"""Static contract and JavaScript syntax check for the shipped Radar-News A/B UI."""
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
html = (ROOT / "index.html").read_text(encoding="utf-8")
required = (
    'id="variantA"', 'id="variantB"', 'id="variantCompare"',
    'id="abComparePanel"', "data/b_daily.json", "data/ab_comparison.json",
    "manual_gemini_web_review", "same_batch", "score_delta",
)
missing = [token for token in required if token not in html]
if "manual_chatgpt_review" in html:
    missing.append("stale manual_chatgpt_review UI gate")
if missing:
    raise SystemExit("AB UI contract failed; missing: " + ", ".join(missing))
scripts = re.findall(r"<script>(.*?)</script>", html, flags=re.S)
if not scripts:
    raise SystemExit("AB UI contract failed; no inline script found")
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / "radar-inline.js"
    path.write_text(scripts[-1], encoding="utf-8")
    result = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
    if result.returncode:
        raise SystemExit("Radar-News inline JavaScript syntax failed:\n" + result.stderr)
print("AB_UI_CONTRACT_PASSED: A/B switches, explicit B result gate, comparison data, and JavaScript syntax.")
