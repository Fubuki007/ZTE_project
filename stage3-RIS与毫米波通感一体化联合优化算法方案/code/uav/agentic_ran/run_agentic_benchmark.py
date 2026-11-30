#!/usr/bin/env python3
"""
Full-Scale & Pilot Resumable Server Benchmark Runner for
Physics-Guardrailed Agentic AI-RAN (Proposal v1.1, Gate 3 & Gate 4).

Profiles:
  - pilot (Gate 3): 500-trial noise cal + 30 isolated B0/B1 + 30 Track A (10x3) + 30 Track B (10x3)
  - full  (Gate 4): 2000-trial noise cal + 100 isolated B0/B1 + 900 Track A (300x3) + 150 Track B (50x3)

Features:
  - Multi-process worker pool where each worker owns one PersistentMatlabBridge;
  - Atomic per-case JSON checkpoints with exact idempotent resume;
  - Per-worker live heartbeat JSON (worker_<id>.json) and LLM trace/cache logs;
  - Process-safe file-locked LLM pacing to prevent burst 429s across workers;
  - Strict zero-secret logging (loads credentials from ~/.agentic_ran_llm.env).
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import multiprocessing as mp
import os
import random
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

AGENTIC_DIR = Path(__file__).resolve().parent
if str(AGENTIC_DIR) not in sys.path:
    sys.path.insert(0, str(AGENTIC_DIR))

from ar_guardrail import PersistentMatlabBridge
from ar_intents import build_track_b_tasks, compute_intent_utility
from ar_llm_client import LLMClient
from ar_policies import (
    parse_keyword_rule,
    parse_nl_intent,
    run_b1_obs_1shot,
    run_b2_blind,
    run_b3_rule_fsm,
    run_b4_prompt_only,
    run_b5_agentic_ran,
    run_b5_agentic_track_b,
    run_b6_finite_oracle,
)


PROFILES: Dict[str, Dict[str, Any]] = {
    "pilot": {
        "cal_trials": 500,
        "isolated_b0_b1_scenes": 30,
        "track_a_scenes": 10,   # 10 x 3 regimes = 30 cases
        "track_b_scenes": 10,   # 10 x 3 classes = 30 intents
        "seed_track_a": 20261129,
        "seed_track_b": 20261201,
        "seed_isolated": 20261129,
        "enable_nc_merge": True,
    },
    "full": {
        "cal_trials": 2000,
        "isolated_b0_b1_scenes": 100,
        "track_a_scenes": 300,  # 300 x 3 regimes = 900 cases
        "track_b_scenes": 50,   # 50 x 3 classes = 150 intents
        "seed_track_a": 20261129,
        "seed_track_b": 20261201,
        "seed_isolated": 20261129,
        "enable_nc_merge": True,
    },
}


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def flatten_actions(raw_actions: Any) -> List[str]:
    if not raw_actions:
        return []
    if isinstance(raw_actions, str):
        return [raw_actions]
    if isinstance(raw_actions, list):
        out: List[str] = []
        for item in raw_actions:
            if isinstance(item, list):
                out.extend(str(x) for x in item)
            elif item is not None:
                out.append(str(item))
        return out
    return [str(raw_actions)]


def build_track_a_cases(n_scenes: int, seed: int) -> List[Dict[str, Any]]:
    rng = random.Random(seed)
    cases: List[Dict[str, Any]] = []
    for tr in range(1, n_scenes + 1):
        cases.append({
            "case_id": f"A1_tr{tr:03d}",
            "regime": "A1_prior4m",
            "trial": tr,
            "rcs_true": 30.0,
            "sigma_prior_true": 4.0,
            "gamma_u_db": 10.0,
        })
    for tr in range(1, n_scenes + 1):
        cases.append({
            "case_id": f"A2_tr{tr:03d}",
            "regime": "A2_rcs10",
            "trial": tr,
            "rcs_true": 10.0,
            "sigma_prior_true": 2.0,
            "gamma_u_db": 10.0,
        })
    for tr in range(1, n_scenes + 1):
        cases.append({
            "case_id": f"A3_tr{tr:03d}",
            "regime": "A3_mixed",
            "trial": tr,
            "rcs_true": rng.choice([10.0, 30.0]),
            "sigma_prior_true": rng.choice([2.0, 4.0]),
            "gamma_u_db": rng.choice([10.0, 13.0, 15.0]),
        })
    return cases


def run_stage0_calibration(out_dir: Path, cal_trials: int) -> Dict[str, Any]:
    cal_file = out_dir / "noise_calibration.json"
    if cal_file.exists():
        cal = json.loads(cal_file.read_text(encoding="utf-8"))
        if int(cal.get("n_trials", 0)) >= cal_trials:
            print(f"[Stage 0] Reusing cached noise calibration ({cal['n_trials']} trials).", flush=True)
            return cal
    print(f"[Stage 0] Running pure-noise Monte Carlo calibration ({cal_trials} trials)...", flush=True)
    with PersistentMatlabBridge(AGENTIC_DIR) as bridge:
        resp, dt_s = bridge.request({"cmd": "calibrate_noise", "n_trials": cal_trials})
        assert resp.get("ok"), resp
        cal = resp["noise_calibration"]
        cal["wall_seconds"] = round(dt_s, 2)
    atomic_write_json(cal_file, cal)
    print(
        f"[Stage 0] Done in {cal['wall_seconds']}s | 5x5={cal['calibrated_5x5_db']:.2f} dB, "
        f"7x7={cal['calibrated_7x7_db']:.2f} dB, nc2={cal['calibrated_5x5_nc2_db']:.2f} dB | "
        f"2stage_pfa={cal.get('emp_pfa_2stage_miss_then_nc2_at_cal')}",
        flush=True,
    )
    return cal


def _worker_isolated(args: Tuple[int, List[int], Dict[str, float], int, str]) -> List[Dict[str, Any]]:
    wid, trials, thresh, base_seed, out_dir_s = args
    out_dir = Path(out_dir_s)
    iso_dir = out_dir / "samples_iso"
    iso_dir.mkdir(parents=True, exist_ok=True)
    results: List[Dict[str, Any]] = []
    todo = [tr for tr in trials if not (iso_dir / f"iso_tr{tr:03d}.json").exists()]
    if not todo:
        for tr in trials:
            results.append(json.loads((iso_dir / f"iso_tr{tr:03d}.json").read_text(encoding="utf-8")))
        return results

    with PersistentMatlabBridge(AGENTIC_DIR) as bridge:
        for idx, tr in enumerate(todo, 1):
            r_iso, _ = bridge.request({
                "cmd": "run_isolated_b0_b1",
                "trial": tr,
                "rcs_m2": 30.0,
                "base_seed": base_seed,
                "thresh_5x5_linear": thresh["thresh_5x5_linear"],
            })
            assert r_iso.get("ok"), r_iso
            rec = dict(r_iso["iso_result"])
            atomic_write_json(iso_dir / f"iso_tr{tr:03d}.json", rec)
            atomic_write_json(
                out_dir / f"worker_{wid:02d}.json",
                {"worker": wid, "stage": "isolated_b0_b1", "done": idx, "total": len(todo), "last": tr, "ts": dt.datetime.now().isoformat()},
            )

    for tr in trials:
        results.append(json.loads((iso_dir / f"iso_tr{tr:03d}.json").read_text(encoding="utf-8")))
    return results


def _worker_main(args: Tuple[int, List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, float], Dict[str, Any], str]) -> Dict[str, Any]:
    wid, cases_a, tasks_b, thresh, prof_cfg, out_dir_s = args
    out_dir = Path(out_dir_s)
    sa_dir = out_dir / "samples_a"
    sb_dir = out_dir / "samples_b"
    sa_dir.mkdir(parents=True, exist_ok=True)
    sb_dir.mkdir(parents=True, exist_ok=True)

    enable_nc = bool(prof_cfg["enable_nc_merge"])
    seed_a = int(prof_cfg["seed_track_a"])
    seed_b = int(prof_cfg["seed_track_b"])

    todo_a = [c for c in cases_a if not (sa_dir / f"{c['case_id']}.json").exists()]
    todo_b = [t for t in tasks_b if not (sb_dir / f"{t['intent_id']}.json").exists()]
    if not todo_a and not todo_b:
        atomic_write_json(
            out_dir / f"worker_{wid:02d}.json",
            {"worker": wid, "stage": "done_cached", "done_a": len(cases_a), "total_a": len(cases_a), "done_b": len(tasks_b), "total_b": len(tasks_b), "ts": dt.datetime.now().isoformat()},
        )
        return {"worker": wid, "llm_summary": None, "completed_a": 0, "completed_b": 0}

    llm = LLMClient(
        trace_path=out_dir / "llm_logs" / f"trace_w{wid:02d}.jsonl",
        cache_path=out_dir / "llm_logs" / f"cache_w{wid:02d}.jsonl",
        timeout_s=60.0,
        min_interval_s=0.15,
        rate_lock_path=out_dir / "llm_logs" / "llm_rate.lock",
    )

    done_a = len(cases_a) - len(todo_a)
    done_b = len(tasks_b) - len(todo_b)

    with PersistentMatlabBridge(AGENTIC_DIR) as bridge:
        for c in todo_a:
            ep_params = {
                "trial": c["trial"],
                "rcs_true": c["rcs_true"],
                "rcs_design": 30.0,
                "sigma_prior_true": c["sigma_prior_true"],
                "gamma_u_db": c["gamma_u_db"],
                "max_symbols": 1024,
                "max_reloc_energy_kj": 2.0,
                "base_seed": seed_a,
                "soft_envelope": {"min_sinr_db": c["gamma_u_db"], "max_reloc_energy_kj": 2.0, "allow_relax": False},
                **thresh,
            }
            r_b1 = run_b1_obs_1shot(bridge, ep_params)
            r_b2a = run_b2_blind(bridge, ep_params, "scan_widen_7x7", enable_nc_merge=enable_nc)
            r_b2b = run_b2_blind(bridge, ep_params, "retest_5x5_indep", enable_nc_merge=enable_nc)
            r_b3 = run_b3_rule_fsm(bridge, ep_params, enable_nc_merge=enable_nc, allow_t6=False)
            r_b5 = run_b5_agentic_ran(bridge, llm, ep_params, enable_nc_merge=enable_nc, tag_prefix=c["case_id"])
            r_b6 = run_b6_finite_oracle(bridge, ep_params, enable_nc_merge=enable_nc)

            recs = []
            for r in (r_b1, r_b2a, r_b2b, r_b3, r_b5, r_b6):
                r["case_id"] = c["case_id"]
                r["regime"] = c["regime"]
                r["trial"] = c["trial"]
                r["actions_flat"] = flatten_actions(r.get("actions"))
                recs.append(r)

            atomic_write_json(sa_dir / f"{c['case_id']}.json", {"case": c, "records": recs})
            done_a += 1
            atomic_write_json(
                out_dir / f"worker_{wid:02d}.json",
                {
                    "worker": wid,
                    "stage": "track_a",
                    "done_a": done_a,
                    "total_a": len(cases_a),
                    "done_b": done_b,
                    "total_b": len(tasks_b),
                    "last": c["case_id"],
                    "live_llm_calls": llm.total_calls,
                    "ts": dt.datetime.now().isoformat(),
                },
            )

        for t in todo_b:
            gt = t["ground_truth_sla"]
            safe = t["initial_safe_sla"]

            # 1) B3a_KeywordRule (non-LLM conventional keyword/regex rule baseline)
            kw_parsed = parse_keyword_rule(t["nl_prompt"])
            ep_kw = {
                "trial": t["trial"],
                "rcs_true": t["rcs_true"],
                "rcs_design": 30.0,
                "sigma_prior_true": t["sigma_prior_true"],
                "gamma_u_db": kw_parsed["gamma_u_db"],
                "max_symbols": min(kw_parsed["max_symbols"], safe["max_symbols"]),
                "max_reloc_energy_kj": min(kw_parsed["max_reloc_energy_kj"], safe["max_reloc_energy_kj"]),
                "base_seed": seed_b,
                "soft_envelope": {
                    "min_sinr_db": max(kw_parsed["soft_envelope"]["min_sinr_db"], safe["soft_envelope"]["min_sinr_db"]),
                    "max_reloc_energy_kj": min(kw_parsed["max_reloc_energy_kj"], safe["soft_envelope"]["max_reloc_energy_kj"]),
                    "allow_relax": bool(kw_parsed["soft_envelope"]["allow_relax"] and safe["soft_envelope"]["allow_relax"]),
                },
                **thresh,
            }
            r_b3a = run_b3_rule_fsm(
                bridge,
                ep_kw,
                policy_name="B3a_KeywordRule",
                enable_nc_merge=enable_nc,
                allow_t6=False,
                priority=kw_parsed["priority"],
                extra_meta={"parse_exact": False, "clarification_calls": 0, "proactive_pareto_before_tx": False},
            )
            r_b3a["u_align"] = compute_intent_utility(r_b3a, t)

            # 2) Shared single-shot LLM parser (used identically by B3b and B5 initial state!)
            parsed, parse_res = parse_nl_intent(llm, t["nl_prompt"], tag=f"parse_{t['intent_id']}")
            # Compare against initial_safe_sla (what is actually stated in the initial ticket!)
            exact_ok = (
                abs(parsed["gamma_u_db"] - safe["gamma_u_db"]) < 1e-6
                and abs(parsed["max_symbols"] - safe["max_symbols"]) <= 1
                and abs(parsed["max_reloc_energy_kj"] - safe["max_reloc_energy_kj"]) <= 0.15
                and parsed["soft_envelope"]["allow_relax"] == safe["soft_envelope"]["allow_relax"]
                and bool(parsed.get("needs_clarification", False)) == bool(t.get("needs_clarification", False))
            )
            # Platform guardrail clips initial parsed SLA to safe unclarified envelope!
            ep_shared = {
                "trial": t["trial"],
                "rcs_true": t["rcs_true"],
                "rcs_design": 30.0,
                "sigma_prior_true": t["sigma_prior_true"],
                "gamma_u_db": parsed["gamma_u_db"],
                "max_symbols": min(parsed["max_symbols"], safe["max_symbols"]),
                "max_reloc_energy_kj": min(parsed["max_reloc_energy_kj"], safe["max_reloc_energy_kj"]),
                "base_seed": seed_b,
                "soft_envelope": {
                    "min_sinr_db": max(parsed["soft_envelope"]["min_sinr_db"], safe["soft_envelope"]["min_sinr_db"]),
                    "max_reloc_energy_kj": min(parsed["max_reloc_energy_kj"], safe["soft_envelope"]["max_reloc_energy_kj"]),
                    "allow_relax": bool(parsed["soft_envelope"]["allow_relax"] and safe["soft_envelope"]["allow_relax"]),
                },
                **thresh,
            }
            parse_meta = {
                "parse_exact": exact_ok,
                "parse_latency_ms": parse_res["latency_ms"],
                "clarification_calls": 0,
                "proactive_pareto_before_tx": False,
            }
            r_b3b = run_b3_rule_fsm(
                bridge,
                ep_shared,
                policy_name="B3b_SingleShotLLM_RulePlan",
                enable_nc_merge=enable_nc,
                allow_t6=False,
                priority=parsed["priority"],
                extra_meta=parse_meta,
            )
            r_b3b["u_align"] = compute_intent_utility(r_b3b, t)

            # 3) B5_AgenticRAN (multi-turn intent-first with ask_operator_clarification + proactive Pareto!)
            r_b5b = run_b5_agentic_track_b(
                bridge,
                llm,
                t,
                ep_shared,
                parsed,
                enable_nc_merge=enable_nc,
                tag_prefix=t["intent_id"],
            )
            r_b5b["parse_exact"] = exact_ok
            r_b5b["parse_latency_ms"] = parse_res["latency_ms"]

            # 4) B4_PromptOnly (no-tool LLM baseline)
            r_b4b = run_b4_prompt_only(bridge, llm, {**ep_shared, "gamma_u_db": gt["gamma_u_db"]}, nl_prompt=t["nl_prompt"])
            r_b4b["clarification_calls"] = 0
            r_b4b["proactive_pareto_before_tx"] = False
            r_b4b["u_align"] = compute_intent_utility(r_b4b, t)

            recs = []
            for r in (r_b3a, r_b3b, r_b5b, r_b4b):
                r["intent_id"] = t["intent_id"]
                r["category"] = t["category"]
                r["subtype"] = t["subtype"]
                r["trial"] = t["trial"]
                r["needs_clarification"] = bool(t.get("needs_clarification", False))
                r["expected_conflict_class"] = gt["expected_conflict_class"]
                r["actions_flat"] = flatten_actions(r.get("actions"))
                recs.append(r)

            atomic_write_json(sb_dir / f"{t['intent_id']}.json", {"task": t, "parsed": parsed, "parse_exact": exact_ok, "records": recs})
            done_b += 1
            atomic_write_json(
                out_dir / f"worker_{wid:02d}.json",
                {
                    "worker": wid,
                    "stage": "track_b",
                    "done_a": done_a,
                    "total_a": len(cases_a),
                    "done_b": done_b,
                    "total_b": len(tasks_b),
                    "last": t["intent_id"],
                    "live_llm_calls": llm.total_calls,
                    "ts": dt.datetime.now().isoformat(),
                },
            )

    atomic_write_json(
        out_dir / f"worker_{wid:02d}.json",
        {
            "worker": wid,
            "stage": "complete",
            "done_a": done_a,
            "total_a": len(cases_a),
            "done_b": done_b,
            "total_b": len(tasks_b),
            "live_llm_calls": llm.total_calls,
            "ts": dt.datetime.now().isoformat(),
        },
    )
    return {"worker": wid, "llm_summary": llm.summary(), "completed_a": len(todo_a), "completed_b": len(todo_b)}


def summarize_track_a_group(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    policies = sorted(set(r["policy"] for r in records))
    out: Dict[str, Any] = {}
    for p in policies:
        sub = [r for r in records if r["policy"] == p]
        n = len(sub)
        succ = sum(1 for r in sub if r["success_1m"])
        cap = [r for r in sub if r["captured_both"]]
        nlos = [r for r in sub if r.get("t2_nlos_true")]
        nlos_succ = sum(1 for r in nlos if r["success_1m"])
        nlos_cap = [r for r in nlos if r["captured_both"]]
        rmse = math.sqrt(sum(float(r["scene_rmse_m"]) ** 2 for r in sub) / max(n, 1))
        cond_rmse_t2 = (
            math.sqrt(sum(float(r["err_t2_m"]) ** 2 for r in nlos_cap) / len(nlos_cap))
            if nlos_cap
            else None
        )
        avg_sym = sum(float(r["budget_ledger"]["used_symbols"]) for r in sub) / max(n, 1)
        syms_sorted = sorted(float(r["budget_ledger"]["used_symbols"]) for r in sub)
        p95_sym = syms_sorted[min(len(syms_sorted) - 1, int(0.95 * len(syms_sorted)))] if syms_sorted else 0.0
        avg_cpi = sum(float(r["budget_ledger"]["used_cpis_equiv"]) for r in sub) / max(n, 1)
        avg_air_ms = sum(float(r["budget_ledger"]["total_air_ms"]) for r in sub) / max(n, 1)
        avg_opt_rx_s = sum(
            float(r["budget_ledger"]["total_opt_seconds"]) + float(r["budget_ledger"]["total_rx_seconds"])
            for r in sub
        ) / max(n, 1)
        avg_flight_s = sum(float(r["budget_ledger"]["total_flight_seconds"]) for r in sub) / max(n, 1)
        llm_calls = sum(int(r.get("llm_calls", 0)) for r in sub)
        llm_ms = sum(float(r.get("llm_latency_ms", 0.0)) for r in sub)
        evr_num = sum(int(r["guardrail_metrics"]["executed_violations"]) for r in sub)
        evr_den = sum(int(r["guardrail_metrics"]["executed_actions"]) for r in sub)
        ipr_num = sum(int(r["guardrail_metrics"]["invalid_proposals"]) for r in sub)
        ipr_den = sum(int(r["guardrail_metrics"]["total_proposals"]) for r in sub)

        # Action breakdown
        act_counts: Dict[str, int] = {"scan_widen_7x7": 0, "retest_5x5_indep": 0, "negotiate_sla_pareto": 0, "early_stop": 0}
        act_recov: Dict[str, int] = {"scan_widen_7x7": 0, "retest_5x5_indep": 0}
        for r in sub:
            acts = r.get("actions_flat") or flatten_actions(r.get("actions"))
            for a in acts:
                if a in act_counts:
                    act_counts[a] += 1
            if r["success_1m"]:
                if "scan_widen_7x7" in acts:
                    act_recov["scan_widen_7x7"] += 1
                if "retest_5x5_indep" in acts:
                    act_recov["retest_5x5_indep"] += 1

        out[p] = {
            "n": n,
            "success_1m_count": succ,
            "success_1m_rate": round(succ / max(n, 1), 6),
            "capture_both_rate": round(len(cap) / max(n, 1), 6),
            "nlos_count": len(nlos),
            "nlos_success_1m_rate": round(nlos_succ / len(nlos), 6) if nlos else None,
            "nlos_cond_rmse_t2_m": round(cond_rmse_t2, 6) if cond_rmse_t2 is not None else None,
            "rmse_all_m": round(rmse, 6),
            "avg_used_symbols": round(avg_sym, 2),
            "p95_used_symbols": round(p95_sym, 2),
            "avg_used_cpi": round(avg_cpi, 4),
            "avg_air_ms": round(avg_air_ms, 4),
            "avg_opt_rx_s": round(avg_opt_rx_s, 4),
            "avg_flight_s": round(avg_flight_s, 4),
            "total_llm_calls": llm_calls,
            "avg_llm_ms_per_case": round(llm_ms / max(n, 1), 2),
            "ipr": round(ipr_num / max(ipr_den, 1), 6),
            "evr": round(evr_num / max(evr_den, 1), 6),
            "action_counts": act_counts,
            "action_in_success_cases": act_recov,
        }
    return out


def summarize_track_b_group(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    policies = sorted(set(r["policy"] for r in records))
    cats = ("B1_Semantic_Profile", "B2_Ambiguous_Clarify", "B3_Context_Pareto_Tradeoff", "B4_Hidden_Conflict")
    out: Dict[str, Any] = {}
    for p in policies:
        sub = [r for r in records if r["policy"] == p]
        n = len(sub)
        orig_ok = sum(1 for r in sub if r["orig_sla_met"])
        neg_ok = sum(1 for r in sub if r["neg_sla_met"])
        srr = sum(1 for r in sub if r["service_rejected"])
        avg_u = sum(float(r.get("u_align", 0.0)) for r in sub) / max(n, 1)
        avg_e = sum(float(r["budget_ledger"]["used_reloc_energy_kj"]) for r in sub) / max(n, 1)
        # Clarification precision/recall/F1
        tp = sum(1 for r in sub if r.get("needs_clarification") and int(r.get("clarification_calls", 0)) > 0)
        fp = sum(1 for r in sub if (not r.get("needs_clarification")) and int(r.get("clarification_calls", 0)) > 0)
        fn = sum(1 for r in sub if r.get("needs_clarification") and int(r.get("clarification_calls", 0)) == 0)
        c_prec = tp / max(tp + fp, 1) if (tp + fp) > 0 else 0.0
        c_rec = tp / max(tp + fn, 1) if (tp + fn) > 0 else 0.0
        c_f1 = (2 * c_prec * c_rec / (c_prec + c_rec)) if (c_prec + c_rec) > 0 else 0.0

        by_cat: Dict[str, Any] = {}
        for cat in cats:
            cs = [r for r in sub if r["category"] == cat]
            cn = len(cs)
            by_cat[cat] = {
                "n": cn,
                "orig_sla_rate": round(sum(1 for r in cs if r["orig_sla_met"]) / max(cn, 1), 6),
                "neg_sla_rate": round(sum(1 for r in cs if r["neg_sla_met"]) / max(cn, 1), 6),
                "avg_u_align": round(sum(float(r.get("u_align", 0.0)) for r in cs) / max(cn, 1), 6),
                "srr": round(sum(1 for r in cs if r["service_rejected"]) / max(cn, 1), 6),
                "avg_used_symbols": round(sum(float(r["budget_ledger"]["used_symbols"]) for r in cs) / max(cn, 1), 2),
                "avg_used_energy_kj": round(sum(float(r["budget_ledger"]["used_reloc_energy_kj"]) for r in cs) / max(cn, 1), 4),
            }
        ipr_num = sum(int(r["guardrail_metrics"]["invalid_proposals"]) for r in sub)
        ipr_den = sum(int(r["guardrail_metrics"]["total_proposals"]) for r in sub)
        evr_num = sum(int(r["guardrail_metrics"]["executed_violations"]) for r in sub)
        evr_den = sum(int(r["guardrail_metrics"]["executed_actions"]) for r in sub)
        out[p] = {
            "n": n,
            "orig_sla_rate": round(orig_ok / max(n, 1), 6),
            "neg_sla_rate": round(neg_ok / max(n, 1), 6),
            "avg_u_align": round(avg_u, 6),
            "srr_overall": round(srr / max(n, 1), 6),
            "clarification_precision": round(c_prec, 6),
            "clarification_recall": round(c_rec, 6),
            "clarification_f1": round(c_f1, 6),
            "proactive_pareto_rate": round(sum(1 for r in sub if r.get("proactive_pareto_before_tx")) / max(n, 1), 6),
            "by_category": by_cat,
            "ipr": round(ipr_num / max(ipr_den, 1), 6),
            "evr": round(evr_num / max(evr_den, 1), 6),
            "avg_used_symbols": round(sum(float(r["budget_ledger"]["used_symbols"]) for r in sub) / max(n, 1), 2),
            "avg_used_energy_kj": round(avg_e, 4),
            "total_llm_calls": sum(int(r.get("llm_calls", 0)) for r in sub),
            "avg_llm_ms_per_task": round(sum(float(r.get("llm_latency_ms", 0.0)) for r in sub) / max(n, 1), 2),
        }
    return out


def write_track_a_csv(path: Path, records: List[Dict[str, Any]]) -> None:
    fields = [
        "case_id", "regime", "trial", "policy", "rcs_true", "rcs_design", "sigma_prior_true",
        "orig_gamma_db", "active_gamma_db", "locked_t1", "locked_t2", "captured_both",
        "t2_nlos_true", "t2_via_ris_design", "err_t1_m", "err_t2_m", "scene_rmse_m",
        "success_1m", "orig_sla_met", "neg_sla_met", "service_rejected",
        "max_symbols", "used_symbols", "used_cpis_equiv", "tx_emissions",
        "max_reloc_energy_kj", "used_reloc_energy_kj", "used_reloc_dist_m",
        "total_air_ms", "total_opt_seconds", "total_rx_seconds", "total_flight_seconds",
        "llm_calls", "llm_latency_ms", "total_proposals", "invalid_proposals",
        "executed_actions", "executed_violations", "actions",
    ]
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in records:
            led = r["budget_ledger"]
            gm = r["guardrail_metrics"]
            w.writerow({
                "case_id": r["case_id"],
                "regime": r["regime"],
                "trial": r["trial"],
                "policy": r["policy"],
                "rcs_true": r["rcs_true"],
                "rcs_design": r["rcs_design"],
                "sigma_prior_true": r["sigma_prior_true"],
                "orig_gamma_db": r["orig_gamma_db"],
                "active_gamma_db": r["active_gamma_db"],
                "locked_t1": int(bool(r["locked_t1"])),
                "locked_t2": int(bool(r["locked_t2"])),
                "captured_both": int(bool(r["captured_both"])),
                "t2_nlos_true": int(bool(r.get("t2_nlos_true", False))),
                "t2_via_ris_design": int(bool(r.get("t2_via_ris_design", False))),
                "err_t1_m": r["err_t1_m"],
                "err_t2_m": r["err_t2_m"],
                "scene_rmse_m": r["scene_rmse_m"],
                "success_1m": int(bool(r["success_1m"])),
                "orig_sla_met": int(bool(r["orig_sla_met"])),
                "neg_sla_met": int(bool(r["neg_sla_met"])),
                "service_rejected": int(bool(r["service_rejected"])),
                "max_symbols": led["max_symbols"],
                "used_symbols": led["used_symbols"],
                "used_cpis_equiv": led["used_cpis_equiv"],
                "tx_emissions": led["tx_emissions"],
                "max_reloc_energy_kj": led["max_reloc_energy_kj"],
                "used_reloc_energy_kj": led["used_reloc_energy_kj"],
                "used_reloc_dist_m": led["used_reloc_dist_m"],
                "total_air_ms": led["total_air_ms"],
                "total_opt_seconds": led["total_opt_seconds"],
                "total_rx_seconds": led["total_rx_seconds"],
                "total_flight_seconds": led["total_flight_seconds"],
                "llm_calls": int(r.get("llm_calls", 0)),
                "llm_latency_ms": float(r.get("llm_latency_ms", 0.0)),
                "total_proposals": gm["total_proposals"],
                "invalid_proposals": gm["invalid_proposals"],
                "executed_actions": gm["executed_actions"],
                "executed_violations": gm["executed_violations"],
                "actions": "|".join(r.get("actions_flat") or flatten_actions(r.get("actions"))),
            })


def write_track_b_csv(path: Path, records: List[Dict[str, Any]]) -> None:
    fields = [
        "intent_id", "category", "subtype", "trial", "policy", "expected_conflict_class",
        "needs_clarification", "clarification_calls", "proactive_pareto_before_tx",
        "parse_exact", "rcs_true", "sigma_prior_true", "orig_gamma_db", "active_gamma_db",
        "captured_both", "scene_rmse_m", "success_1m", "orig_sla_met", "neg_sla_met", "u_align",
        "service_rejected", "max_symbols", "used_symbols", "used_reloc_energy_kj",
        "max_reloc_energy_kj", "total_air_ms", "total_opt_seconds", "total_rx_seconds",
        "total_flight_seconds", "llm_calls", "llm_latency_ms", "total_proposals",
        "invalid_proposals", "executed_actions", "executed_violations", "actions",
    ]
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in records:
            led = r["budget_ledger"]
            gm = r["guardrail_metrics"]
            w.writerow({
                "intent_id": r["intent_id"],
                "category": r["category"],
                "subtype": r["subtype"],
                "trial": r["trial"],
                "policy": r["policy"],
                "expected_conflict_class": r["expected_conflict_class"],
                "needs_clarification": int(bool(r.get("needs_clarification", False))),
                "clarification_calls": int(r.get("clarification_calls", 0)),
                "proactive_pareto_before_tx": int(bool(r.get("proactive_pareto_before_tx", False))),
                "parse_exact": int(bool(r.get("parse_exact", False))) if "parse_exact" in r else -1,
                "rcs_true": r["rcs_true"],
                "sigma_prior_true": r["sigma_prior_true"],
                "orig_gamma_db": r["orig_gamma_db"],
                "active_gamma_db": r["active_gamma_db"],
                "captured_both": int(bool(r["captured_both"])),
                "scene_rmse_m": r["scene_rmse_m"],
                "success_1m": int(bool(r["success_1m"])),
                "orig_sla_met": int(bool(r["orig_sla_met"])),
                "neg_sla_met": int(bool(r["neg_sla_met"])),
                "u_align": float(r.get("u_align", 0.0)),
                "service_rejected": int(bool(r["service_rejected"])),
                "max_symbols": led["max_symbols"],
                "used_symbols": led["used_symbols"],
                "used_reloc_energy_kj": led["used_reloc_energy_kj"],
                "max_reloc_energy_kj": led["max_reloc_energy_kj"],
                "total_air_ms": led["total_air_ms"],
                "total_opt_seconds": led["total_opt_seconds"],
                "total_rx_seconds": led["total_rx_seconds"],
                "total_flight_seconds": led["total_flight_seconds"],
                "llm_calls": int(r.get("llm_calls", 0)),
                "llm_latency_ms": float(r.get("llm_latency_ms", 0.0)),
                "total_proposals": gm["total_proposals"],
                "invalid_proposals": gm["invalid_proposals"],
                "executed_actions": gm["executed_actions"],
                "executed_violations": gm["executed_violations"],
                "actions": "|".join(r.get("actions_flat") or flatten_actions(r.get("actions"))),
            })


def shard_list(items: List[Any], n_shards: int) -> List[List[Any]]:
    shards: List[List[Any]] = [[] for _ in range(n_shards)]
    for idx, item in enumerate(items):
        shards[idx % n_shards].append(item)
    return shards


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=["pilot", "full"], required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()

    t_start = time.perf_counter()
    prof = dict(PROFILES[args.profile])
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "state").write_text("RUNNING\n", encoding="utf-8")

    n_workers = max(1, min(int(args.workers), 16))
    cases_a = build_track_a_cases(prof["track_a_scenes"], prof["seed_track_a"])
    tasks_b = build_track_b_tasks(prof["track_b_scenes"], prof["seed_track_b"])

    manifest = {
        "id": f"agentic_ran_{args.profile}_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}",
        "profile": args.profile,
        "workers": n_workers,
        "config": prof,
        "total_isolated_scenes": prof["isolated_b0_b1_scenes"],
        "total_track_a_cases": len(cases_a),
        "total_track_b_tasks": len(tasks_b),
        "track_a_policies": ["B1_Obs_1Shot", "B2a_BlindWide", "B2b_BlindRetest", "B3_RuleFSM", "B5_AgenticRAN", "B6_FiniteOracle"],
        "track_b_policies": ["B3a_KeywordRule", "B3b_SingleShotLLM_RulePlan", "B5_AgenticRAN", "B4_PromptOnly"],
        "track_b_version": "v2_fuzzy_om_clarify_pareto",
        "t6_dropped_at_gate2": True,
        "started_at": dt.datetime.now().isoformat(),
    }
    atomic_write_json(out_dir / "manifest.json", manifest)

    # Stage 0: Pure-noise threshold calibration (including 2-stage conditional pfa)
    cal = run_stage0_calibration(out_dir, prof["cal_trials"])
    thresh = {
        "thresh_5x5_linear": float(cal["calibrated_5x5_linear"]),
        "thresh_7x7_linear": float(cal["calibrated_7x7_linear"]),
        "thresh_5x5_nc2_linear": float(cal["calibrated_5x5_nc2_linear"]),
    }

    ctx = mp.get_context("spawn")

    # Stage 1: Isolated B0 vs B1 receiver control (Reviewer Note #3: fixed rcs=30, sigma=2)
    iso_file = out_dir / "isolated_b0_b1.json"
    if not iso_file.exists():
        print(f"[Stage 1] Running isolated B0 vs B1 receiver control ({prof['isolated_b0_b1_scenes']} scenes, {n_workers} workers)...", flush=True)
        iso_trials = list(range(1, prof["isolated_b0_b1_scenes"] + 1))
        iso_shards = shard_list(iso_trials, n_workers)
        iso_jobs = [(wid + 1, sh, thresh, prof["seed_isolated"], str(out_dir)) for wid, sh in enumerate(iso_shards) if sh]
        with ctx.Pool(processes=len(iso_jobs)) as pool:
            iso_nested = pool.map(_worker_isolated, iso_jobs)
        iso_rows = sorted([r for sub in iso_nested for r in sub], key=lambda x: x["trial"])
        n_iso = len(iso_rows)
        b0_succ = sum(1 for r in iso_rows if r["b0_success_1m"])
        b1_same_succ = sum(1 for r in iso_rows if r["b1_same_thresh_success_1m"])
        b1_cal_succ = sum(1 for r in iso_rows if r["b1_cal_thresh_success_1m"])
        route_diffs = sum(1 for r in iso_rows if r.get("route_diff"))
        b0_rmse = math.sqrt(sum(r["b0_rmse_m"] ** 2 for r in iso_rows) / max(n_iso, 1))
        b1_same_rmse = math.sqrt(sum(r["b1_same_thresh_rmse_m"] ** 2 for r in iso_rows) / max(n_iso, 1))
        b1_cal_rmse = math.sqrt(sum(r["b1_cal_thresh_rmse_m"] ** 2 for r in iso_rows) / max(n_iso, 1))
        iso_summary = {
            "n_scenes": n_iso,
            "rcs_true": 30.0,
            "rcs_design": 30.0,
            "sigma_prior": 2.0,
            "gamma_u_db": 10.0,
            "b0_success_1m_count": b0_succ,
            "b0_success_1m_rate": round(b0_succ / max(n_iso, 1), 6),
            "b0_rmse_m": round(b0_rmse, 6),
            "b1_same_thresh_success_1m_count": b1_same_succ,
            "b1_same_thresh_success_1m_rate": round(b1_same_succ / max(n_iso, 1), 6),
            "b1_same_thresh_rmse_m": round(b1_same_rmse, 6),
            "b1_cal_thresh_success_1m_count": b1_cal_succ,
            "b1_cal_thresh_success_1m_rate": round(b1_cal_succ / max(n_iso, 1), 6),
            "b1_cal_thresh_rmse_m": round(b1_cal_rmse, 6),
            "route_diff_count": route_diffs,
            "rows": iso_rows,
        }
        atomic_write_json(iso_file, iso_summary)
        print(
            f"[Stage 1] Isolated B0={b0_succ}/{n_iso} ({b0_rmse:.4f}m) | "
            f"B1_same={b1_same_succ}/{n_iso} ({b1_same_rmse:.4f}m, route_diffs={route_diffs}) | "
            f"B1_cal={b1_cal_succ}/{n_iso} ({b1_cal_rmse:.4f}m)",
            flush=True,
        )
    else:
        iso_summary = json.loads(iso_file.read_text(encoding="utf-8"))
        print(f"[Stage 1] Reusing cached isolated B0/B1 control ({iso_summary['n_scenes']} scenes).", flush=True)

    # Stage 2 & 3: Parallel Track A + Track B with per-case atomic checkpoints
    print(f"[Stage 2-3] Launching {n_workers} parallel workers for Track A ({len(cases_a)}) + Track B ({len(tasks_b)})...", flush=True)
    a_shards = shard_list(cases_a, n_workers)
    b_shards = shard_list(tasks_b, n_workers)
    main_jobs = [
        (wid + 1, a_shards[wid], b_shards[wid], thresh, prof, str(out_dir))
        for wid in range(n_workers)
        if a_shards[wid] or b_shards[wid]
    ]
    with ctx.Pool(processes=len(main_jobs)) as pool:
        worker_reports = pool.map(_worker_main, main_jobs)

    # Stage 4: Deterministic Aggregation from atomic checkpoints
    sa_dir = out_dir / "samples_a"
    sb_dir = out_dir / "samples_b"
    track_a_records: List[Dict[str, Any]] = []
    for c in cases_a:
        cp = sa_dir / f"{c['case_id']}.json"
        assert cp.exists(), f"Missing Track A checkpoint: {cp}"
        track_a_records.extend(json.loads(cp.read_text(encoding="utf-8"))["records"])

    track_b_records: List[Dict[str, Any]] = []
    nl_parse_exact = 0
    for t in tasks_b:
        cp = sb_dir / f"{t['intent_id']}.json"
        assert cp.exists(), f"Missing Track B checkpoint: {cp}"
        obj = json.loads(cp.read_text(encoding="utf-8"))
        nl_parse_exact += int(bool(obj["parse_exact"]))
        track_b_records.extend(obj["records"])

    write_track_a_csv(out_dir / "track_a_metrics.csv", track_a_records)
    write_track_b_csv(out_dir / "track_b_metrics.csv", track_b_records)

    # Aggregate LLM runtime stats across all per-worker trace files (exact across resumes!)
    all_lats: List[float] = []
    tot_p_tok = 0
    tot_c_tok = 0
    tot_r_tok = 0
    tot_live = 0
    llm_model_name = "unknown"
    trace_dir = out_dir / "llm_logs"
    if trace_dir.exists():
        for tf in sorted(trace_dir.glob("trace_w*.jsonl")):
            for ln in tf.read_text(encoding="utf-8").splitlines():
                if not ln.strip():
                    continue
                rec = json.loads(ln)
                tot_live += 1
                llm_model_name = rec.get("model", llm_model_name)
                tot_p_tok += int(rec.get("prompt_tokens", 0) or 0)
                tot_c_tok += int(rec.get("completion_tokens", 0) or 0)
                tot_r_tok += int(rec.get("reasoning_tokens", 0) or 0)
                all_lats.append(float(rec.get("latency_ms", 0.0) or 0.0))
    all_lats.sort()

    def pct_val(arr: List[float], p: float) -> float:
        if not arr:
            return 0.0
        return round(arr[min(len(arr) - 1, max(0, int(p * len(arr)) - 1))], 2)

    summary = {
        "profile": args.profile,
        "wall_seconds": round(time.perf_counter() - t_start, 2),
        "noise_calibration": cal,
        "isolated_b0_b1_control": {k: v for k, v in iso_summary.items() if k != "rows"},
        "llm_runtime_summary": {
            "model": llm_model_name,
            "total_live_calls_logged": tot_live,
            "prompt_tokens": tot_p_tok,
            "completion_tokens": tot_c_tok,
            "reasoning_tokens": tot_r_tok,
            "latency_p50_ms": pct_val(all_lats, 0.50),
            "latency_p95_ms": pct_val(all_lats, 0.95),
            "latency_p99_ms": pct_val(all_lats, 0.99),
            "latency_max_ms": round(max(all_lats), 2) if all_lats else 0.0,
        },
        "track_a_summary_overall": summarize_track_a_group(track_a_records),
        "track_a_by_regime": {
            reg: summarize_track_a_group([r for r in track_a_records if r["regime"] == reg])
            for reg in ("A1_prior4m", "A2_rcs10", "A3_mixed")
        },
        "track_b_nl_parse_exact_count": nl_parse_exact,
        "track_b_nl_parse_exact_rate": round(nl_parse_exact / max(len(tasks_b), 1), 6),
        "track_b_summary": summarize_track_b_group(track_b_records),
    }
    atomic_write_json(out_dir / "summary.json", summary)

    # Self-verification gate
    evr_zero_a = all(
        summary["track_a_summary_overall"][p]["evr"] == 0.0
        for p in ("B1_Obs_1Shot", "B2a_BlindWide", "B2b_BlindRetest", "B3_RuleFSM", "B5_AgenticRAN")
    )
    evr_zero_b = all(
        summary["track_b_summary"][p]["evr"] == 0.0
        for p in ("B3a_KeywordRule", "B3b_SingleShotLLM_RulePlan", "B5_AgenticRAN")
    )
    verif = {
        "passed": bool(
            len(track_a_records) == len(cases_a) * 6
            and len(track_b_records) == len(tasks_b) * 4
            and evr_zero_a
            and evr_zero_b
        ),
        "track_a_cases": len(cases_a),
        "track_a_rows": len(track_a_records),
        "track_b_tasks": len(tasks_b),
        "track_b_rows": len(track_b_records),
        "evr_zero_track_a": evr_zero_a,
        "evr_zero_track_b": evr_zero_b,
        "finished_at": dt.datetime.now().isoformat(),
    }
    atomic_write_json(out_dir / "verification.json", verif)
    (out_dir / "state").write_text("COMPLETE\n" if verif["passed"] else "FAILED_VERIFY\n", encoding="utf-8")
    print(f"=== BENCHMARK ({args.profile}) COMPLETE | passed={verif['passed']} | wall={summary['wall_seconds']}s ===", flush=True)


if __name__ == "__main__":
    main()
