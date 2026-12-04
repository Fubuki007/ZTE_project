#!/usr/bin/env bash
set -euo pipefail
release=$(cd "$(dirname "$0")/../../.." && pwd)
export RELEASE_GIT_COMMIT=$(basename "$release")
cd "$release/code/uav/emergency_ran"
export MATLAB_EXE="${MATLAB_EXE:-/home/jzm123/MATLAB/R2022b/bin/matlab}"
fig_python="${FIG_PYTHON:-$HOME/miniconda3/envs/sdoa/bin/python}"
stage_root="$release/supplement"
gate3="$(dirname "$release")/92763c23ffa9f3cf832a7914331577c056144d79/full"
mkdir -p "$stage_root"
exec 9>"$stage_root/run.lock"
flock -n 9 || exit 2
trap 'echo FAILED > "$stage_root/state"' ERR
echo RUNNING > "$stage_root/state"
for study in replay holdout factorial; do
    if [[ ! -f "$stage_root/$study/state" || $(cat "$stage_root/$study/state") != COMPLETED ]]; then
        python3 -u run_er_supplement.py "$study" "$stage_root/$study" --gate3 "$gate3"
    fi
done
"$fig_python" -u audit_er_supplement.py "$stage_root" "$stage_root/results"
echo COMPLETED > "$stage_root/state"
