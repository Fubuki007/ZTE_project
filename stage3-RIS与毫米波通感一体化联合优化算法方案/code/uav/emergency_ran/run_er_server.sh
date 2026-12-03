#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROFILE="${ER_PROFILE:-gate2}"
WORKERS="${ER_WORKERS:-8}"
OUT_DIR="${ER_OUT_DIR:-$SCRIPT_DIR/results_${PROFILE}}"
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
    echo "[$(date -Is)] Starting run_er_benchmark.py profile=$PROFILE workers=$WORKERS attempt=$attempt/$MAX_ATTEMPTS"
    if python3 -u "$SCRIPT_DIR/run_er_benchmark.py" \
        --profile "$PROFILE" \
        --out-dir "$OUT_DIR" \
        --workers "$WORKERS"; then
        echo "[$(date -Is)] Benchmark finished cleanly; running independent Python audit..."
        python3 -u "$SCRIPT_DIR/er_audit.py" "$OUT_DIR"
        echo "[$(date -Is)] Independent audit PASSED."
        exit 0
    fi
    echo "[$(date -Is)] Attempt $attempt exited non-zero; checkpoints preserved, retrying after 10s..."
    sleep 10
done

echo "[$(date -Is)] FAILED after $MAX_ATTEMPTS attempts."
exit 1
