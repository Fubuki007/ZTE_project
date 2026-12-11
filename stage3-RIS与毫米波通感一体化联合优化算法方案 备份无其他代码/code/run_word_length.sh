#!/usr/bin/env bash
set -euo pipefail

export WORD_SNR=${1:?Specify the input SNR in dB}
export WORD_OUTPUT WORD_EXPERIMENT WORD_REFERENCE
WORD_OUTPUT=$(realpath -m -- "${2:?Specify a separate output folder for this SNR}")
WORD_EXPERIMENT=$(realpath -- "${3:?Specify the full experiment checkpoint folder}")
WORD_REFERENCE=$(realpath -- "${4:?Specify the original double reference folder}")
workers=${5:-1}
[[ $workers =~ ^[1-9][0-9]*$ ]]
matlab=${MATLAB_BIN:-matlab}
cd -- "$(dirname -- "$0")"

mkdir -p -- "$WORD_OUTPUT/coarse"
exec 9>"$WORD_OUTPUT/run.lock"
flock -n 9 || { echo 'The output folder already has an active runner.' >&2; exit 1; }
config="s=str2double(getenv('WORD_SNR')); d=getenv('WORD_OUTPUT'); e=getenv('WORD_EXPERIMENT'); r=getenv('WORD_REFERENCE'); c=fullfile(d,'coarse');"
pids=()
for ((worker=1; worker<=workers; worker++)); do
    "$matlab" -nojvm -singleCompThread -batch "$config plot_fixed_word_length('run',c,e,r,$worker,$workers,s); extend_word_length32('run',e,d,$worker,$workers,s);" \
        >>"$WORD_OUTPUT/worker_$worker.log" 2>&1 &
    pids+=("$!")
done
failed=0
for pid in "${pids[@]}"; do
    wait "$pid" || failed=1
done
if ((failed)); then
    echo 'A MATLAB worker failed. Inspect the logs and resume with the same arguments.' >&2
    exit 1
fi
"$matlab" -singleCompThread -batch "$config plot_fixed_word_length('plot',c,e,r,1,1,s); extend_word_length32('plot',c,d);"
