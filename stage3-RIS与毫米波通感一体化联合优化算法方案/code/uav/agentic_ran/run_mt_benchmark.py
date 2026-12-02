#!/usr/bin/env python3
"""
Parallel Server Benchmark Runner for Pure-Physics Multi-Frame Dynamic Tracking
Agentic AI-RAN (Proposal v2.1: Gate 2 Diagnostic & Gate 3 Full-Scale).

Features:
  - Multiprocess worker pool (each worker owns 1 persistent MTMatlabBridge);
  - Shared cross-process SenseNova rate lock (0 HTTP 429s) + replay cache + full trace;
  - Per-(trial, scenario_type, policy) JSON checkpointing with resume support;
  - Live progress.json, deterministic seeds, Doppler boundary check, and automatic
    trajectory-level paired Bootstrap 95% CI audit via mt_audit.py.
"""

from __future__ import annotations

import argparse
import csv
import json
import multiprocessing as mp
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

AGENTIC_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(AGENTIC_DIR))

from ar_llm_client import LLMClient
from mt_audit import audit_mt_run
from mt_guardrail import MTMatlabBridge
from mt_policies import run_mt_episode


DEFAULT_SCENARIOS = ["S1_maneuver", "S2_rcs_drop", "S3_corner_occlude", "S4_compound"]
DEFAULT_POLICIES = [
    "B0_OpenLoop_Static",
    "B1_NoGuardrail_RawLLM",
    "B2_SingleFrame_Rule",
    "B3_StrongMultiFrame_Rule",
    "B4_Agentic_Tracking_LLM",
]

CSV_FIELDS = [
    "trial", "scenario_type", "policy", "allow_comm_relax", "episode_id", "num_frames",
    "t2_locked_frames", "t2_lock_rate", "t2_max_consec_miss", "t2_has_consec_miss2",
    "t2_all_frame_rmse_m", "t1_all_frame_rmse_m", "t2_final_err_m", "t2_max_prior_err_m",
    "max_symbols", "used_symbols", "remaining_symbols",
    "max_reloc_energy_kj", "used_reloc_energy_kj", "used_reloc_dist_m", "reloc_commands",
    "min_sinr_db_episode", "max_pow_frac_episode", "min_dbr_m_episode",
    "llm_wakeups", "llm_wakeup_rate", "llm_calls", "llm_latency_total_s",
    "llm_prompt_tokens", "llm_completion_tokens",
    "ipr", "evr", "wall_seconds", "total_opt_seconds", "total_rx_seconds", "total_air_ms",
]


def _worker_main(
    worker_id: int,
    tasks: List[Tuple[int, str, str]],
    cfg_dict: Dict[str, Any],
    out_dir_str: str,
    progress_q: mp.Queue,
) -> None:
    out_dir = Path(out_dir_str)
    ckpt_dir = out_dir / "checkpoints"
    ckpt_dir.mkdir(parents=True, exist_ok=True)

    llm_client = None
    need_llm = any(p in ("B1_NoGuardrail_RawLLM", "B4_Agentic_Tracking_LLM") for _, _, p in tasks)
    if need_llm:
        llm_client = LLMClient(
            cache_path=out_dir / f"llm_cache_w{worker_id:02d}.jsonl",
            trace_path=out_dir / f"llm_trace_w{worker_id:02d}.jsonl",
            min_interval_s=float(cfg_dict.get("llm_min_interval_s", 0.20)),
            rate_lock_path=out_dir / "llm_rate.lock",
        )

    with MTMatlabBridge(AGENTIC_DIR) as bridge:
        for trial, sc, pol in tasks:
            ck_path = ckpt_dir / f"tr{trial:03d}_{sc}_{pol}.json"
            if ck_path.exists():
                progress_q.put(("skip", worker_id, trial, sc, pol))
                continue
            try:
                ep = run_mt_episode(
                    bridge=bridge,
                    policy_name=pol,
                    trial=trial,
                    scenario_type=sc,
                    allow_comm_relax=bool(cfg_dict["allow_comm_relax"]),
                    gamma_main_db=float(cfg_dict["gamma_main_db"]),
                    max_symbols=int(cfg_dict["max_symbols"]),
                    max_reloc_energy_kj=float(cfg_dict["max_reloc_energy_kj"]),
                    llm_client=llm_client,
                )
            except Exception as exc:
                progress_q.put(("error", worker_id, trial, sc, pol, repr(exc)))
                raise
            ep["max_symbols"] = int(cfg_dict["max_symbols"])
            ep["max_reloc_energy_kj"] = float(cfg_dict["max_reloc_energy_kj"])
            tmp = ck_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(ep, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, ck_path)
            progress_q.put(("done", worker_id, trial, sc, pol, ep["t2_has_consec_miss2"], ep["t2_all_frame_rmse_m"], ep["wall_seconds"]))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=["gate2", "full", "custom"], default="gate2")
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--trials-per-scenario", type=int, default=None)
    parser.add_argument("--scenarios", nargs="+", default=DEFAULT_SCENARIOS)
    parser.add_argument("--policies", nargs="+", default=DEFAULT_POLICIES)
    parser.add_argument("--allow-comm-relax", action="store_true", help="Ablation: enable 10->8 dB comm relaxation.")
    parser.add_argument("--gamma-main-db", type=float, default=10.0)
    parser.add_argument("--max-symbols", type=int, default=4800)
    parser.add_argument("--max-reloc-energy-kj", type=float, default=1.0)
    parser.add_argument("--llm-min-interval-s", type=float, default=0.20)
    args = parser.parse_args()

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    ckpt_dir = out_dir / "checkpoints"
    ckpt_dir.mkdir(parents=True, exist_ok=True)

    if args.trials_per_scenario is not None:
        n_tr = args.trials_per_scenario
    elif args.profile == "gate2":
        n_tr = 8  # 8 trials x 4 scenarios = 32 trajectories (fast diagnostic gate!)
    else:
        n_tr = 30  # 30 trials x 4 scenarios = 120 trajectories (full scale!)

    all_tasks: List[Tuple[int, str, str]] = []
    for tr in range(1, n_tr + 1):
        for sc in args.scenarios:
            for pol in args.policies:
                all_tasks.append((tr, sc, pol))

    manifest = {
        "profile": args.profile,
        "timestamp_start": time.strftime("%Y-%m-%d %H:%M:%S"),
        "trials_per_scenario": n_tr,
        "scenarios": args.scenarios,
        "policies": args.policies,
        "total_tasks": len(all_tasks),
        "workers": args.workers,
        "allow_comm_relax": args.allow_comm_relax,
        "gamma_main_db": args.gamma_main_db,
        "max_symbols": args.max_symbols,
        "max_reloc_energy_kj": args.max_reloc_energy_kj,
        "framing": "Offline Policy Comparison with real physical UAV flight advance (<=4.0 m / 0.4 s CPI).",
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # Round-robin shard tasks across workers
    n_workers = max(1, min(args.workers, len(all_tasks)))
    shards: List[List[Tuple[int, str, str]]] = [[] for _ in range(n_workers)]
    for i, task in enumerate(all_tasks):
        shards[i % n_workers].append(task)

    cfg_dict = {
        "allow_comm_relax": args.allow_comm_relax,
        "gamma_main_db": args.gamma_main_db,
        "max_symbols": args.max_symbols,
        "max_reloc_energy_kj": args.max_reloc_energy_kj,
        "llm_min_interval_s": args.llm_min_interval_s,
    }

    t0 = time.perf_counter()
    ctx = mp.get_context("spawn")
    q: mp.Queue = ctx.Queue()
    procs = []
    for wid in range(n_workers):
        p = ctx.Process(target=_worker_main, args=(wid, shards[wid], cfg_dict, str(out_dir), q))
        p.start()
        procs.append(p)

    done = 0
    total = len(all_tasks)
    while done < total:
        msg = q.get()
        if msg and msg[0] == "error":
            raise RuntimeError(f"Worker failed cleanly: {msg}")
        done += 1
        elapsed = time.perf_counter() - t0
        prog = {
            "done": done,
            "total": total,
            "pct": round(100.0 * done / max(total, 1), 2),
            "elapsed_s": round(elapsed, 1),
            "last_event": msg,
        }
        (out_dir / "progress.json").write_text(json.dumps(prog, ensure_ascii=False, indent=2), encoding="utf-8")
        if done % 10 == 0 or done == total:
            print(f"[MT {args.profile}] {done}/{total} ({prog['pct']}%) elapsed={elapsed:.1f}s last={msg[:5]}", flush=True)

    for p in procs:
        p.join()
        if p.exitcode != 0:
            raise RuntimeError(f"Worker process exited with code {p.exitcode}")

    # Aggregate checkpoints -> mt_episode_metrics.csv
    csv_path = out_dir / "mt_episode_metrics.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        for tr, sc, pol in all_tasks:
            ck = json.loads((ckpt_dir / f"tr{tr:03d}_{sc}_{pol}.json").read_text(encoding="utf-8"))
            row = {k: ck.get(k, "") for k in CSV_FIELDS}
            row["t2_has_consec_miss2"] = int(bool(ck["t2_has_consec_miss2"]))
            row["allow_comm_relax"] = int(bool(ck["allow_comm_relax"]))
            w.writerow(row)

    audit = audit_mt_run(out_dir)
    print(json.dumps(audit, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
