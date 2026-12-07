#!/usr/bin/env bash
set -euo pipefail

mode=${1:?Specify formal or smoke}
export FIXED_RMSE_DIR
FIXED_RMSE_DIR=$(realpath -m -- "${2:?Specify the output folder}")
workers=${3:-1}
matlab=${MATLAB_BIN:-matlab}
case "$mode" in
    formal|smoke|formal-full|smoke-full) entry=fixed_rmse_sweep ;;
    formal-stage2|smoke-stage2|formal-ris|smoke-ris) entry=fixed_algorithm_sweep ;;
    *) exit 2 ;;
esac
[[ $workers =~ ^[1-9][0-9]*$ ]]

mkdir -p -- "$FIXED_RMSE_DIR"
exec 9>"$FIXED_RMSE_DIR/run.lock"
flock -n 9 || { echo 'The output folder already has an active runner.' >&2; exit 1; }
cd -- "$(dirname -- "$0")"
batch() {
    "$matlab" -singleCompThread -batch "$entry(getenv('FIXED_RMSE_DIR'),$1)"
}
batch "'$mode'"
pids=()
for ((worker=1; worker<=workers; worker++)); do
    batch "'run',$worker,$workers" >>"$FIXED_RMSE_DIR/worker_$worker.log" 2>&1 &
    pids+=("$!")
done

failed=0
for pid in "${pids[@]}"; do
    wait "$pid" || failed=1
done
if ((failed)); then
    echo 'A MATLAB worker failed. Inspect worker logs and rerun the same command to resume.' >&2
    exit 1
fi
batch "'plot'"
