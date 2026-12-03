#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODE="${ER_MODE:-paired24}"
BASE_SEED="${ER_BASE_SEED:-20401203}"
OUT_DIR="${ER_OUT_DIR:-$SCRIPT_DIR/results_${MODE}}"
export MATLAB_EXE="${MATLAB_EXE:-/home/jzm123/MATLAB/R2022b/bin/matlab}"
export PYTHONUNBUFFERED=1

mkdir -p "$OUT_DIR"

# Load LLM credentials silently from user home (never echo secrets!)
if [[ -f "$HOME/.agentic_ran_llm.env" ]]; then
    set -a
    # shellcheck disable=SC1090
    source "$HOME/.agentic_ran_llm.env"
    set +a
fi

MAX_ATTEMPTS=8
for attempt in $(seq 1 "$MAX_ATTEMPTS"); do
    echo "[$(date -Is)] Starting run_er_paired_v2.py mode=$MODE seed=$BASE_SEED attempt=$attempt/$MAX_ATTEMPTS"
    if python3 -u "$SCRIPT_DIR/run_er_paired_v2.py" \
        --mode "$MODE" \
        --base-seed "$BASE_SEED" \
        --out-dir "$OUT_DIR"; then
        echo "[$(date -Is)] Paired validation + independent Bootstrap audit PASSED."
        exit 0
    fi
    echo "[$(date -Is)] Attempt $attempt exited non-zero; episode checkpoints preserved, retrying after 10s..."
    sleep 10
done

echo "[$(date -Is)] FAILED after $MAX_ATTEMPTS attempts."
exit 1
