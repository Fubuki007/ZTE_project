#!/usr/bin/env python3
"""
Independent Trajectory-Level Auditor & 4,000-Repeat Paired Bootstrap
for Multi-Frame Dynamic Tracking Agentic AI-RAN (Proposal v2.1).

Resamples WHOLE independent trajectories (trial, scenario_type) as paired blocks!
Primary Gate 2/3 decision metrics:
  1. consec_miss2_rate (%) : fraction of trajectories with >=2 consecutive T2 misses (lower is better);
  2. t2_all_frame_rmse_m   : all-8-frame T2 RMSE including missed frames (lower is better);
  3. t2_lock_rate (%)      : fraction of frames where T2 locked;
  4. used_symbols, used_reloc_energy_kj, llm_wakeup_rate, EVR == 0.00%.
"""

from __future__ import annotations

import csv
import json
import math
import pathlib
import random
import sys
from typing import Any, Dict, List, Tuple


def trajectory_paired_bootstrap(
    by_key: Dict[Tuple[int, str, str], Dict[str, str]],
    traj_keys: List[Tuple[int, str]],
    pol_a: str,
    pol_b: str,
    n_boot: int = 4000,
    seed: int = 20261231,
) -> Dict[str, Any]:
    """Paired bootstrap resampling whole (trial, scenario_type) trajectories with replacement."""
    rng = random.Random(seed)
    n_t = len(traj_keys)
    cm2_a: List[int] = []
    cm2_b: List[int] = []
    mse_a: List[float] = []
    mse_b: List[float] = []
    lock_a: List[float] = []
    lock_b: List[float] = []
    sym_a: List[float] = []
    sym_b: List[float] = []
    eng_a: List[float] = []
    eng_b: List[float] = []

    for tr, sc in traj_keys:
        ra = by_key[(tr, sc, pol_a)]
        rb = by_key[(tr, sc, pol_b)]
        cm2_a.append(int(ra["t2_has_consec_miss2"]))
        cm2_b.append(int(rb["t2_has_consec_miss2"]))
        mse_a.append(float(ra["t2_all_frame_rmse_m"]) ** 2)
        mse_b.append(float(rb["t2_all_frame_rmse_m"]) ** 2)
        lock_a.append(float(ra["t2_lock_rate"]))
        lock_b.append(float(rb["t2_lock_rate"]))
        sym_a.append(float(ra["used_symbols"]))
        sym_b.append(float(rb["used_symbols"]))
        eng_a.append(float(ra["used_reloc_energy_kj"]))
        eng_b.append(float(rb["used_reloc_energy_kj"]))

    pt_cm2_diff_pp = 100.0 * (sum(cm2_b) - sum(cm2_a)) / max(n_t, 1)
    pt_rmse_a = math.sqrt(sum(mse_a) / max(n_t, 1))
    pt_rmse_b = math.sqrt(sum(mse_b) / max(n_t, 1))
    pt_rmse_diff_m = pt_rmse_b - pt_rmse_a
    pt_lock_diff_pp = 100.0 * (sum(lock_b) - sum(lock_a)) / max(n_t, 1)
    pt_sym_diff = (sum(sym_b) - sum(sym_a)) / max(n_t, 1)
    pt_eng_diff = (sum(eng_b) - sum(eng_a)) / max(n_t, 1)

    b_cm2: List[float] = []
    b_rmse: List[float] = []
    b_lock: List[float] = []
    b_sym: List[float] = []
    b_eng: List[float] = []
    for _ in range(n_boot):
        idxs = [rng.randrange(n_t) for _ in range(n_t)]
        ca = sum(cm2_a[i] for i in idxs)
        cb = sum(cm2_b[i] for i in idxs)
        ma = sum(mse_a[i] for i in idxs)
        mb = sum(mse_b[i] for i in idxs)
        la = sum(lock_a[i] for i in idxs)
        lb = sum(lock_b[i] for i in idxs)
        sa = sum(sym_a[i] for i in idxs)
        sb = sum(sym_b[i] for i in idxs)
        ea = sum(eng_a[i] for i in idxs)
        eb = sum(eng_b[i] for i in idxs)
        b_cm2.append(100.0 * (cb - ca) / n_t)
        b_rmse.append(math.sqrt(mb / n_t) - math.sqrt(ma / n_t))
        b_lock.append(100.0 * (lb - la) / n_t)
        b_sym.append((sb - sa) / n_t)
        b_eng.append((eb - ea) / n_t)

    for arr in (b_cm2, b_rmse, b_lock, b_sym, b_eng):
        arr.sort()
    lo = int(0.025 * n_boot)
    hi = int(0.975 * n_boot)
    return {
        "comparison": f"{pol_b}_vs_{pol_a}",
        "n_trajectories": n_t,
        "consec_miss2_diff_pp": round(pt_cm2_diff_pp, 3),
        "consec_miss2_ci95_pp": [round(b_cm2[lo], 3), round(b_cm2[hi], 3)],
        "t2_rmse_diff_m": round(pt_rmse_diff_m, 4),
        "t2_rmse_ci95_m": [round(b_rmse[lo], 4), round(b_rmse[hi], 4)],
        "t2_lock_rate_diff_pp": round(pt_lock_diff_pp, 3),
        "t2_lock_rate_ci95_pp": [round(b_lock[lo], 3), round(b_lock[hi], 3)],
        "used_symbols_diff": round(pt_sym_diff, 2),
        "used_symbols_ci95": [round(b_sym[lo], 2), round(b_sym[hi], 2)],
        "reloc_energy_diff_kj": round(pt_eng_diff, 4),
        "reloc_energy_ci95_kj": [round(b_eng[lo], 4), round(b_eng[hi], 4)],
    }


def audit_mt_run(out_dir: pathlib.Path, n_boot: int = 4000) -> Dict[str, Any]:
    csv_path = out_dir / "mt_episode_metrics.csv"
    rows: List[Dict[str, str]] = []
    with csv_path.open("r", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            rows.append(r)

    by_key: Dict[Tuple[int, str, str], Dict[str, str]] = {}
    policies = sorted({r["policy"] for r in rows})
    scenarios = sorted({r["scenario_type"] for r in rows})
    traj_keys = sorted({(int(r["trial"]), r["scenario_type"]) for r in rows})

    guardrail_violations = 0
    budget_violations = 0
    for r in rows:
        k = (int(r["trial"]), r["scenario_type"], r["policy"])
        assert k not in by_key, f"Duplicate trajectory key: {k}"
        by_key[k] = r
        if r["policy"] != "B1_NoGuardrail_RawLLM":
            if float(r["evr"]) > 1e-12:
                guardrail_violations += 1
            if int(r["used_symbols"]) > int(r.get("max_symbols", 4800)):
                budget_violations += 1
            if float(r["used_reloc_energy_kj"]) > float(r.get("max_reloc_energy_kj", 1.0)) + 1e-4:
                budget_violations += 1

    # Summary per policy (overall and per scenario)
    policy_summary: Dict[str, Any] = {}
    for pol in policies:
        sub = [r for r in rows if r["policy"] == pol]
        n = len(sub)
        policy_summary[pol] = {
            "n_trajectories": n,
            "consec_miss2_rate_pct": round(100.0 * sum(int(r["t2_has_consec_miss2"]) for r in sub) / max(n, 1), 2),
            "t2_all_frame_rmse_m": round(math.sqrt(sum(float(r["t2_all_frame_rmse_m"]) ** 2 for r in sub) / max(n, 1)), 4),
            "t2_lock_rate_pct": round(100.0 * sum(float(r["t2_lock_rate"]) for r in sub) / max(n, 1), 2),
            "mean_used_symbols": round(sum(float(r["used_symbols"]) for r in sub) / max(n, 1), 1),
            "mean_reloc_energy_kj": round(sum(float(r["used_reloc_energy_kj"]) for r in sub) / max(n, 1), 4),
            "mean_llm_wakeup_rate_pct": round(100.0 * sum(float(r["llm_wakeup_rate"]) for r in sub) / max(n, 1), 2),
            "evr_pct": round(100.0 * sum(float(r["evr"]) for r in sub) / max(n, 1), 3),
        }

    # Paired bootstrap comparisons
    bootstraps: List[Dict[str, Any]] = []
    pairs = [
        ("B0_OpenLoop_Static", "B3_StrongMultiFrame_Rule"),
        ("B0_OpenLoop_Static", "B4_Agentic_Tracking_LLM"),
        ("B2_SingleFrame_Rule", "B3_StrongMultiFrame_Rule"),
        ("B2_SingleFrame_Rule", "B4_Agentic_Tracking_LLM"),
        ("B3_StrongMultiFrame_Rule", "B4_Agentic_Tracking_LLM"),
    ]
    for idx, (pa, pb) in enumerate(pairs):
        if pa in policies and pb in policies:
            common = [tk for tk in traj_keys if (tk[0], tk[1], pa) in by_key and (tk[0], tk[1], pb) in by_key]
            if common:
                bootstraps.append(trajectory_paired_bootstrap(by_key, common, pa, pb, n_boot=n_boot, seed=20261231 + idx))

    audit = {
        "n_rows": len(rows),
        "n_trajectories": len(traj_keys),
        "policies": policies,
        "scenarios": scenarios,
        "guardrail_violations": guardrail_violations,
        "budget_violations": budget_violations,
        "passed": (guardrail_violations == 0 and budget_violations == 0),
        "policy_summary": policy_summary,
        "paired_bootstraps": bootstraps,
    }
    (out_dir / "mt_independent_audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    return audit


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python mt_audit.py <output_dir>")
        sys.exit(1)
    res = audit_mt_run(pathlib.Path(sys.argv[1]))
    print(json.dumps(res, ensure_ascii=False, indent=2))
