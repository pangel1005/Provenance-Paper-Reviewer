#!/usr/bin/env bash
# Validate the final code with the real API in one command (Claude Haiku 5.5; about $0.40 at list prices):
#   1. offline tests and the key-free --check (no API calls),
#   2. the v3 planted-error set (4 papers, 8 hard errors), scored: detection and the rubric label,
#   3. the starter collection (5 papers): time, cost, citations, errors.
# Both runs use the candidate final settings (EXTRA, default "--link-claims").
#
#   export ANTHROPIC_API_KEY=...        # never written to disk by this script
#   bash tools/validate_api.sh          # or: EXTRA="" bash tools/validate_api.sh   (without --link-claims)
#
# Results: outputs/validate_<stamp>/ (logs, scores, summaries). Stops at the first failing step.
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PY:-.venv/Scripts/python.exe}
[ -x "$PY" ] || PY=python
: "${ANTHROPIC_API_KEY:?set ANTHROPIC_API_KEY first}"
unset GEMINI_API_KEY GOOGLE_API_KEY  # the run must use Claude
COLL=${COLL:-../AI_Robotix_Hackathon_Papers}
V3=${V3:-../planted_test3}
EXTRA=${EXTRA---link-claims}
OUT=outputs/validate_$(date +%m%d_%H%M)
mkdir -p "$OUT"

echo "== 1/3 offline tests and key-free check"
"$PY" tests/test_offline.py > "$OUT/tests.log" 2>&1 || { tail -20 "$OUT/tests.log"; exit 1; }
grep -c '^ok' "$OUT/tests.log" | sed 's/$/ offline tests passed/'
"$PY" run_review.py --collection "$COLL" --check 2>&1 | tail -1

echo "== 2/3 v3 planted errors ($EXTRA)"
# shellcheck disable=SC2086
"$PY" run_review.py --collection "$V3/collection" --out "$OUT/v3" $EXTRA > "$OUT/v3.log" 2>&1 || { tail -20 "$OUT/v3.log"; exit 1; }
"$PY" evaluation/score_planted.py --out "$OUT/v3" --key "$V3/planted_answer_key.json" > "$OUT/v3.score.txt"
grep -E '^H[0-9]|^Recall' "$OUT/v3.score.txt" | cut -c1-150
"$PY" tools/summarize_run.py "$OUT/v3" > "$OUT/v3.summary.txt" || { cat "$OUT/v3.summary.txt"; exit 1; }
head -1 "$OUT/v3.summary.txt"

echo "== 3/3 starter collection ($EXTRA)"
# shellcheck disable=SC2086
"$PY" run_review.py --collection "$COLL" --out "$OUT/starter" $EXTRA > "$OUT/starter.log" 2>&1 || { tail -20 "$OUT/starter.log"; exit 1; }
"$PY" tools/summarize_run.py "$OUT/starter" | tee "$OUT/starter.summary.txt" | cut -c1-200

echo
echo "Done: $OUT  (compare with the saved Haiku v3 run: detected 8/8, claim labelled Contradicted 5/8)"
