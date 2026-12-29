#!/usr/bin/env python3
"""Static contract and JavaScript syntax checks for article importance feedback."""
from pathlib import Path
import re
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
html = (root / "index.html").read_text(encoding="utf-8")
required = [
    '重要性评价',
    '更高',
    '尚可',
    '更低',
    'submitImportanceFeedback(\'higher\')',
    'submitImportanceFeedback(\'acceptable\')',
    'submitImportanceFeedback(\'lower\')',
    'localStorage.setItem(IMPORTANCE_FEEDBACK_KEY',
    'original_score:Number(e.score)||0',
    'IMPORTANCE_FEEDBACK_ENDPOINT',
    'rader-importance-feedback',
    'getImportanceVoterId',
    'shared-database',
    'flushPendingImportanceFeedback',
    'id="brandRefreshBtn"',
    'refreshRadarNews',
    'brandRadarSpin',
    'id="refreshToast"',
]
missing = [item for item in required if item not in html]
if missing:
    raise SystemExit("IMPORTANCE FEEDBACK CONTRACT FAILED; missing: " + ", ".join(missing))

calibration = (root / "scripts" / "apply_reader_feedback.py").read_text(encoding="utf-8")
for item in ("MIN_VOTES = 3", "MAX_ADJUSTMENT = 8", "higher_count", "reader_feedback_calibration"):
    if item not in calibration:
        raise SystemExit("READER FEEDBACK CALIBRATION CONTRACT FAILED; missing: " + item)

scripts = re.findall(r"<script>(.*?)</script>", html, flags=re.S)
if not scripts:
    raise SystemExit("No inline application script found")
with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8") as f:
    f.write("\n".join(scripts))
    f.flush()
    result = subprocess.run(["node", "--check", f.name], capture_output=True, text=True)
    if result.returncode:
        raise SystemExit("INLINE JAVASCRIPT SYNTAX FAILED:\n" + result.stderr)
print("Importance feedback UI contract and inline JavaScript syntax passed.")
