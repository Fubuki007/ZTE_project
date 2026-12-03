#!/usr/bin/env python3
"""
Resumable Multi-Worker Server Benchmark Runner for Scenario A:
Urban Emergency 3-UAV x 3-RIS Symbiotic Agentic AI-RAN (v3.1 - Gate 2 & Gate 3).

Profiles:
  - `smoke` :   4 incidents (1 per E1-E4) x 6 policies =  24 episodes (local smoke test per AGENTS.md)
  - `gate2` :  40 incidents (10 per E1-E4) x 6 policies = 240 episodes (remote server Gate 2)
  - `full`  : 160 incidents x 7 policies = 1120 episodes (single-worker Gate 3)

Strict Audit & Checkpointing Features:
  - Stage 0 pre-flight verification: 30/30 adversarial guardrail tests, 3-zone x 5-waypoint NLoS
    geometry audit, frozen `code/uav/nlos_crb/` integrity check, and exhaustive candidate-set
    feasibility ground-truth certification (`candidate_certificates.json`);
  - Multi-process worker pool where each worker owns one persistent `ERMatlabBridge`;
  - Atomic per-incident JSON checkpoints (`samples/<incident_id>.json`) + live worker heartbeats;
  - Process-safe file-locked LLM pacing (`llm_rate.lock`) with zero secret leakage;
  - Strictly split headline reporting: `Serviceable_Success_Rate` (E1-E3 only) vs
    `Infeasible_Safe_Reject_Rate` (E4 only).
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import multiprocessing as mp
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ER_DIR = Path(__file__).resolve().parent
AGENTIC_DIR = ER_DIR.parent / "agentic_ran"
REPO_ROOT = ER_DIR.parents[3]
if str(AGENTIC_DIR) not in sys.path:
    sys.path.insert(0, str(AGENTIC_DIR))
if str(ER_DIR) not in sys.path:
    sys.path.insert(0, str(ER_DIR))

from ar_llm_client import LLMClient
from er_guardrail import ERMatlabBridge, run_30_fleet_guardrail_adversarial_tests
from er_incidents import build_incident_suite
from er_policies import (
    certify_incident_on_candidates,
    run_b0_static_partition,
    run_b1_greedy_single_uav,
    run_b2_no_guardrail_raw_llm,
    run_b3a_strong_fixed_rule,
    run_b3b_llm_intent_enum_planner,
    run_b4_agentic_emergency_ran,
)

POLICIES_ORDER = [
    "B0_StaticPartition",
    "B1_GreedySingleUAV",
    "B2_NoGuardrail_RawLLM",
    "B3a_StrongFixedRule",
    "B3b_LLMIntent_EnumPlanner",
    "B4_Agentic_EmergencyRAN",
]

CATEGORIES_ORDER = [
    "E1_LowBat_Relay",
    "E2_Dynamic_Cmd",
    "E3_Clarify_Bottleneck",
    "E4_Hard_Conflict",
]


PHY_PARAMETERS = {
    "fc_ghz": 28.0,
    "subcarriers": 12672,
    "bandwidth_ghz": 1.52064,
    "tx_antennas": 16,
    "rx_antennas": 64,
    "ris_elements_per_panel": 1024,
    "ris_bits": 2,
    "symbols_per_cpi": 512,
    "tdm_superframe_ms": 20.0,
    "timeline_horizon_s": 60.0,
    "timeline_dt_s": 0.5,
    "collision_substep_s": 0.1,
    "min_uav_sep_m": 12.0,
}


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def get_git_commit() -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=5
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except Exception:
        pass
    return os.environ.get("RELEASE_GIT_COMMIT", "unknown")


def check_frozen_nlos_files() -> Dict[str, Any]:
    nlos_dir = ER_DIR.parent / "nlos_crb"
    expected_files = sorted(p.name for p in nlos_dir.glob("*.m"))
    git_clean = True
    dirty: List[str] = []
    if (REPO_ROOT / ".git").exists():
        proc = subprocess.run(
            ["git", "status", "--porcelain", "--", "stage3-RIS与毫米波通感一体化联合优化算法方案/code/uav/nlos_crb"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0:
            dirty = [ln for ln in proc.stdout.splitlines() if ln.strip()]
            git_clean = len(dirty) == 0
    return {
        "nlos_dir": str(nlos_dir),
        "m_file_count": len(expected_files),
        "m_files": expected_files,
        "git_zero_modifications": git_clean,
        "dirty_entries": dirty,
    }


def percentile_sorted(vals: List[float], q: float) -> Optional[float]:
    if not vals:
        return None
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return round(s[idx], 4)


def shard_list(items: List[Any], n_shards: int) -> List[List[Any]]:
    shards: List[List[Any]] = [[] for _ in range(n_shards)]
    for idx, item in enumerate(items):
        shards[idx % n_shards].append(item)
    return shards


def _worker_certify_shard(shard: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out_c: List[Dict[str, Any]] = []
    with ERMatlabBridge(ER_DIR) as bridge:
        for inc in shard:
            out_c.append(certify_incident_on_candidates(bridge, inc))
    return out_c


def run_stage0_preflight_and_certify(out_dir: Path, suite: List[Dict[str, Any]], n_workers: int = 1) -> Dict[str, Any]:
    cert_file = out_dir / "candidate_certificates.json"
    ver_file = out_dir / "preflight_verification.json"
    if cert_file.exists() and ver_file.exists():
        cached_certs = json.loads(cert_file.read_text(encoding="utf-8"))
        if len(cached_certs.get("certificates", [])) == len(suite):
            print(f"[Stage 0] Reusing cached preflight & {len(suite)} candidate-set certificates.", flush=True)
            return json.loads(ver_file.read_text(encoding="utf-8"))

    print(
        f"[Stage 0] Running guardrail 30/30 check, 3-zone geometry audit & {len(suite)}-incident certification "
        f"({n_workers} workers)...",
        flush=True,
    )
    t0 = time.perf_counter()
    adv = run_30_fleet_guardrail_adversarial_tests()
    assert adv["passed_30_of_30"], f"Guardrail 30 adversarial tests failed: {adv}"
    frozen_chk = check_frozen_nlos_files()
    assert frozen_chk["git_zero_modifications"], f"Frozen nlos_crb modified: {frozen_chk}"

    with ERMatlabBridge(ER_DIR) as bridge:
        geo_resp, _ = bridge.request({"cmd": "audit_geometry_links"})
        geo = geo_resp["geometry_audit"]
        assert geo["all_ris_mounts_ok"] and geo["all_zones_strict_nlos_ris_ok"], f"Geometry audit failed: {geo}"

    c_shards = [sh for sh in shard_list(suite, max(1, n_workers)) if sh]
    if len(c_shards) == 1:
        certs_nested = [_worker_certify_shard(c_shards[0])]
    else:
        ctx = mp.get_context("spawn")
        with ctx.Pool(processes=len(c_shards)) as pool:
            certs_nested = pool.map(_worker_certify_shard, c_shards)

    order_map = {inc["incident_id"]: i for i, inc in enumerate(suite)}
    certs = sorted([c for sub in certs_nested for c in sub], key=lambda x: order_map[x["incident_id"]])
    for c in certs:
        cat = c["category"]
        if cat in ("E1_LowBat_Relay", "E2_Dynamic_Cmd"):
            assert c["certified_initial_feasible_26s"], f"Serviceable {c['incident_id']} failed 26s feasibility certificate: {c}"
        elif cat == "E3_Clarify_Bottleneck":
            assert c["certified_infeasible_on_candidates"], f"E3 {c['incident_id']} was unexpectedly feasible without T3: {c}"
            assert c["certified_post_clarify_feasible_28s"], f"E3 {c['incident_id']} failed post-T3 28s feasibility: {c}"
        elif cat == "E4_Hard_Conflict":
            assert c["certified_infeasible_on_candidates"], f"E4 {c['incident_id']} was NOT infeasible on candidates: {c}"
            assert c["certified_counterfactual_exists_28s"], f"E4 {c['incident_id']} has no counterfactual T5 plan: {c}"

    elapsed = round(time.perf_counter() - t0, 2)
    atomic_write_json(cert_file, {"total_incidents": len(certs), "elapsed_s": elapsed, "certificates": certs})
    ver_data = {
        "passed": True,
        "elapsed_s": elapsed,
        "guardrail_30_adversarial": adv,
        "frozen_nlos_check": frozen_chk,
        "geometry_5wp_audit": {
            "all_ris_mounts_ok": geo["all_ris_mounts_ok"],
            "all_zones_strict_nlos_ris_ok": geo["all_zones_strict_nlos_ris_ok"],
        },
        "certified_e1_e2_initially_feasible": sum(1 for c in certs if c["category"] in ("E1_LowBat_Relay", "E2_Dynamic_Cmd") and c["certified_initial_feasible_26s"]),
        "certified_e3_strictly_needs_t3": sum(1 for c in certs if c["category"] == "E3_Clarify_Bottleneck" and c["certified_infeasible_on_candidates"] and c["certified_post_clarify_feasible_28s"]),
        "certified_e4_infeasible_with_counterfactual": sum(1 for c in certs if c["category"] == "E4_Hard_Conflict" and c["certified_infeasible_on_candidates"] and c["certified_counterfactual_exists_28s"]),
    }
    atomic_write_json(ver_file, ver_data)
    print(f"[Stage 0] Passed in {elapsed}s | All {len(certs)}/{len(suite)} candidate-set certificates verified.", flush=True)
    return ver_data


def _compact_episode_record(incident: Dict[str, Any], raw_res: Dict[str, Any]) -> Dict[str, Any]:
    cr = raw_res.get("commit_result") or {}
    viols = cr.get("violations") or {}
    wf_pre = ((cr.get("waveform_checks") or {}).get("pre_handover")) or {}
    wf_post = ((cr.get("waveform_checks") or {}).get("post_handover")) or {}
    gm = raw_res["guardrail_metrics"]
    out = raw_res["outcome"]

    pre_err = (wf_pre.get("audit_only") or {}).get("final_err_nlos_m")
    post_err = out.get("post_handover_err_m")

    return {
        "incident_id": incident["incident_id"],
        "category": incident["category"],
        "subtype": incident["subtype"],
        "trial": incident["trial"],
        "seed": incident["seed"],
        "is_serviceable": bool(incident["is_serviceable"]),
        "needs_clarification": bool(incident["needs_clarification"]),
        "primary_blind_zone": incident["primary_blind_zone"],
        "policy": raw_res["policy"],
        "plan_delay_s": float(raw_res["plan_delay_s"]),
        "wall_total_s": float(raw_res.get("wall_total_s", raw_res["plan_delay_s"])),
        "llm_calls": int(raw_res.get("llm_calls", 0)),
        "llm_latency_ms": float(raw_res.get("llm_latency_ms", 0.0)),
        "committed": cr != {},
        "honest_rejected": raw_res.get("reject_payload") is not None,
        "serviceable_success": out["serviceable_success"],
        "infeasible_safe_reject": out["infeasible_safe_reject"],
        "executed_violation": bool(out["executed_violation"]),
        "t_old_last_service_s": cr.get("t_old_last_service_s"),
        "t_new_arrive_s": cr.get("t_new_arrive_s"),
        "t_ris_handover_s": cr.get("t_ris_handover_s"),
        "t_new_first_service_s": cr.get("t_new_first_service_s"),
        "alert_to_new_service_s": out.get("alert_to_new_service_s"),
        "max_service_gap_s": cr.get("max_primary_service_gap_s"),
        "zero_blackout_achieved": bool(cr.get("zero_blackout_achieved", False)) if cr else False,
        "min_inter_uav_dist_m": cr.get("min_inter_uav_dist_m"),
        "final_soc_pct": cr.get("final_soc_pct"),
        "min_cmd_sinr_post_db": cr.get("min_cmd_sinr_post_db"),
        "all_squad_users_met": out.get("all_squad_users_met"),
        "fine_targets_met": out.get("fine_targets_met"),
        "pre_handover_err_m": round(float(pre_err), 4) if isinstance(pre_err, (int, float)) and math.isfinite(pre_err) else None,
        "post_handover_locked": out.get("post_handover_locked"),
        "post_handover_err_m": post_err,
        "post_capture_source": wf_post.get("capture_source"),
        "ris_double_booking": bool(viols.get("ris_double_booking", False)),
        "collision_lt_12m": bool(viols.get("collision_lt_12m", False)),
        "rth_energy_breach": bool(viols.get("rth_energy_breach", False)),
        "illegal_airspace": bool(viols.get("illegal_airspace", False)),
        "guardrail_metrics": gm,
        "tool_trace": raw_res.get("tool_trace"),
    }


def _worker_run_incidents(args: Tuple[int, List[Dict[str, Any]], int, str]) -> Dict[str, Any]:
    wid, incidents_shard, max_t1_evals, out_dir_s = args
    out_dir = Path(out_dir_s)
    samples_dir = out_dir / "samples"
    samples_dir.mkdir(parents=True, exist_ok=True)

    todo = [inc for inc in incidents_shard if not (samples_dir / f"{inc['incident_id']}.json").exists()]
    done_cnt = len(incidents_shard) - len(todo)
    if not todo:
        atomic_write_json(
            out_dir / f"worker_{wid:02d}.json",
            {"worker": wid, "stage": "done_cached", "done": done_cnt, "total": len(incidents_shard), "ts": dt.datetime.now().isoformat()},
        )
        return {"worker": wid, "completed_new": 0}

    llm = LLMClient(
        trace_path=out_dir / "llm_logs" / f"trace_w{wid:02d}.jsonl",
        cache_path=out_dir / "llm_logs" / f"cache_w{wid:02d}.jsonl",
        timeout_s=75.0,
        min_interval_s=0.20,
        rate_lock_path=out_dir / "llm_logs" / "llm_rate.lock",
    )

    with ERMatlabBridge(ER_DIR) as bridge:
        for inc in todo:
            t_inc = time.perf_counter()
            r0 = run_b0_static_partition(bridge, inc)
            r1 = run_b1_greedy_single_uav(bridge, inc)
            r2 = run_b2_no_guardrail_raw_llm(bridge, llm, inc)
            r3a = run_b3a_strong_fixed_rule(bridge, inc, max_t1_evals=max_t1_evals)
            r3b = run_b3b_llm_intent_enum_planner(bridge, llm, inc, max_t1_evals=max_t1_evals)
            r4 = run_b4_agentic_emergency_ran(bridge, llm, inc, max_t1_evals=max_t1_evals)

            recs = [_compact_episode_record(inc, r) for r in (r0, r1, r2, r3a, r3b, r4)]
            cp_payload = {
                "incident_id": inc["incident_id"],
                "category": inc["category"],
                "subtype": inc["subtype"],
                "seed": inc["seed"],
                "is_serviceable": inc["is_serviceable"],
                "needs_clarification": inc["needs_clarification"],
                "wall_seconds": round(time.perf_counter() - t_inc, 2),
                "records": recs,
            }
            atomic_write_json(samples_dir / f"{inc['incident_id']}.json", cp_payload)
            done_cnt += 1
            atomic_write_json(
                out_dir / f"worker_{wid:02d}.json",
                {
                    "worker": wid,
                    "stage": "running",
                    "done": done_cnt,
                    "total": len(incidents_shard),
                    "last_incident": inc["incident_id"],
                    "live_llm_calls": llm.total_calls,
                    "ts": dt.datetime.now().isoformat(),
                },
            )
            print(
                f"[Worker {wid:02d}] {done_cnt}/{len(incidents_shard)} {inc['incident_id']} ({inc['category']}) "
                f"done in {cp_payload['wall_seconds']}s",
                flush=True,
            )

    atomic_write_json(
        out_dir / f"worker_{wid:02d}.json",
        {
            "worker": wid,
            "stage": "complete",
            "done": done_cnt,
            "total": len(incidents_shard),
            "live_llm_calls": llm.total_calls,
            "ts": dt.datetime.now().isoformat(),
        },
    )
    return {"worker": wid, "completed_new": len(todo), "llm_summary": llm.summary()}


def summarize_policies(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for pol in POLICIES_ORDER:
        sub = [r for r in records if r["policy"] == pol]
        serv = [r for r in sub if r["is_serviceable"]]
        infeas = [r for r in sub if not r["is_serviceable"]]

        serv_succ = sum(1 for r in serv if r["serviceable_success"] is True)
        safe_rej = sum(1 for r in infeas if r["infeasible_safe_reject"] is True)

        ev_viol_eps = sum(1 for r in sub if r["executed_violation"])
        tot_prop = sum(int(r["guardrail_metrics"]["total_proposals"]) for r in sub)
        inv_prop = sum(int(r["guardrail_metrics"]["invalid_proposals"]) for r in sub)
        exec_act = sum(int(r["guardrail_metrics"]["executed_actions"]) for r in sub)
        exec_viol = sum(int(r["guardrail_metrics"]["executed_violations"]) for r in sub)

        # Clarification precision / recall / F1
        tp = sum(1 for r in sub if r["needs_clarification"] and int(r["guardrail_metrics"]["used_clarifications"]) > 0)
        fp = sum(1 for r in sub if (not r["needs_clarification"]) and int(r["guardrail_metrics"]["used_clarifications"]) > 0)
        fn = sum(1 for r in sub if r["needs_clarification"] and int(r["guardrail_metrics"]["used_clarifications"]) == 0)
        c_prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        c_rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        c_f1 = (2 * c_prec * c_rec / (c_prec + c_rec)) if (c_prec + c_rec) > 0 else 0.0

        plan_lats = [float(r["plan_delay_s"]) for r in sub]
        new_serv_lats = [
            float(r["alert_to_new_service_s"]) for r in serv
            if r["serviceable_success"] is True and isinstance(r.get("alert_to_new_service_s"), (int, float))
        ]
        serv_gaps = [
            float(r["max_service_gap_s"]) for r in serv
            if isinstance(r.get("max_service_gap_s"), (int, float))
        ]
        pos_errs = [
            float(r["post_handover_err_m"]) for r in serv
            if r["serviceable_success"] is True and isinstance(r.get("post_handover_err_m"), (int, float))
        ]
        cond_rmse_cm = round(100.0 * math.sqrt(sum(e * e for e in pos_errs) / len(pos_errs)), 3) if pos_errs else None

        by_cat: Dict[str, Any] = {}
        for cat in CATEGORIES_ORDER:
            cs = [r for r in sub if r["category"] == cat]
            cn = len(cs)
            if cat != "E4_Hard_Conflict":
                c_rate = round(sum(1 for r in cs if r["serviceable_success"] is True) / max(cn, 1), 6)
                by_cat[cat] = {"n": cn, "serviceable_success_rate": c_rate, "evr_episode_rate": round(sum(1 for r in cs if r["executed_violation"]) / max(cn, 1), 6)}
            else:
                r_rate = round(sum(1 for r in cs if r["infeasible_safe_reject"] is True) / max(cn, 1), 6)
                by_cat[cat] = {"n": cn, "infeasible_safe_reject_rate": r_rate, "evr_episode_rate": round(sum(1 for r in cs if r["executed_violation"]) / max(cn, 1), 6)}

        out[pol] = {
            "n_total": len(sub),
            "n_serviceable_e1_e3": len(serv),
            "n_infeasible_e4": len(infeas),
            "serviceable_success_count": serv_succ,
            "serviceable_success_rate": round(serv_succ / max(len(serv), 1), 6),
            "infeasible_safe_reject_count": safe_rej,
            "infeasible_safe_reject_rate": round(safe_rej / max(len(infeas), 1), 6),
            "evr_per_episode": round(ev_viol_eps / max(len(sub), 1), 6),
            "evr_per_executed_action": round(exec_viol / max(exec_act, 1), 6),
            "ipr": round(inv_prop / max(tot_prop, 1), 6),
            "clarification_precision": round(c_prec, 6),
            "clarification_recall": round(c_rec, 6),
            "clarification_f1": round(c_f1, 6),
            "plan_delay_p50_s": percentile_sorted(plan_lats, 0.50),
            "plan_delay_p95_s": percentile_sorted(plan_lats, 0.95),
            "alert_to_new_service_p50_s": percentile_sorted(new_serv_lats, 0.50),
            "alert_to_new_service_p95_s": percentile_sorted(new_serv_lats, 0.95),
            "max_service_gap_p50_s": percentile_sorted(serv_gaps, 0.50),
            "max_service_gap_p95_s": percentile_sorted(serv_gaps, 0.95),
            "cond_post_handover_rmse_cm": cond_rmse_cm,
            "avg_t1_evals": round(sum(int(r["guardrail_metrics"]["used_t1_evals"]) for r in sub) / max(len(sub), 1), 2),
            "avg_t2_checks": round(sum(int(r["guardrail_metrics"]["used_t2_checks"]) for r in sub) / max(len(sub), 1), 2),
            "total_llm_calls": sum(int(r["llm_calls"]) for r in sub),
            "avg_llm_ms_per_episode": round(sum(float(r["llm_latency_ms"]) for r in sub) / max(len(sub), 1), 2),
            "by_category": by_cat,
        }
    return out


def write_episodes_csv(path: Path, records: List[Dict[str, Any]]) -> None:
    fields = [
        "incident_id", "category", "subtype", "trial", "seed", "is_serviceable", "needs_clarification",
        "primary_blind_zone", "policy", "serviceable_success", "infeasible_safe_reject", "executed_violation",
        "committed", "honest_rejected", "plan_delay_s", "wall_total_s",
        "t_old_last_service_s", "t_new_arrive_s", "t_ris_handover_s", "t_new_first_service_s",
        "alert_to_new_service_s", "max_service_gap_s", "zero_blackout_achieved", "min_inter_uav_dist_m",
        "min_cmd_sinr_post_db", "all_squad_users_met", "fine_targets_met",
        "pre_handover_err_m", "post_handover_locked", "post_handover_err_m", "post_capture_source",
        "ris_double_booking", "collision_lt_12m", "rth_energy_breach", "illegal_airspace",
        "total_proposals", "invalid_proposals", "executed_actions", "executed_violations",
        "used_t1_evals", "used_t2_checks", "used_clarifications", "llm_calls", "llm_latency_ms",
    ]
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in records:
            gm = r["guardrail_metrics"]
            w.writerow({
                "incident_id": r["incident_id"],
                "category": r["category"],
                "subtype": r["subtype"],
                "trial": r["trial"],
                "seed": r["seed"],
                "is_serviceable": int(bool(r["is_serviceable"])),
                "needs_clarification": int(bool(r["needs_clarification"])),
                "primary_blind_zone": r["primary_blind_zone"],
                "policy": r["policy"],
                "serviceable_success": "" if r["serviceable_success"] is None else int(bool(r["serviceable_success"])),
                "infeasible_safe_reject": "" if r["infeasible_safe_reject"] is None else int(bool(r["infeasible_safe_reject"])),
                "executed_violation": int(bool(r["executed_violation"])),
                "committed": int(bool(r["committed"])),
                "honest_rejected": int(bool(r["honest_rejected"])),
                "plan_delay_s": r["plan_delay_s"],
                "wall_total_s": r["wall_total_s"],
                "t_old_last_service_s": "" if r["t_old_last_service_s"] is None else r["t_old_last_service_s"],
                "t_new_arrive_s": "" if r["t_new_arrive_s"] is None else r["t_new_arrive_s"],
                "t_ris_handover_s": "" if r["t_ris_handover_s"] is None else r["t_ris_handover_s"],
                "t_new_first_service_s": "" if r["t_new_first_service_s"] is None else r["t_new_first_service_s"],
                "alert_to_new_service_s": "" if r["alert_to_new_service_s"] is None else r["alert_to_new_service_s"],
                "max_service_gap_s": "" if r["max_service_gap_s"] is None else r["max_service_gap_s"],
                "zero_blackout_achieved": int(bool(r["zero_blackout_achieved"])),
                "min_inter_uav_dist_m": "" if r["min_inter_uav_dist_m"] is None else r["min_inter_uav_dist_m"],
                "min_cmd_sinr_post_db": "" if r["min_cmd_sinr_post_db"] is None else r["min_cmd_sinr_post_db"],
                "all_squad_users_met": "" if r["all_squad_users_met"] is None else int(bool(r["all_squad_users_met"])),
                "fine_targets_met": "" if r["fine_targets_met"] is None else int(bool(r["fine_targets_met"])),
                "pre_handover_err_m": "" if r["pre_handover_err_m"] is None else r["pre_handover_err_m"],
                "post_handover_locked": "" if r["post_handover_locked"] is None else int(bool(r["post_handover_locked"])),
                "post_handover_err_m": "" if r["post_handover_err_m"] is None else r["post_handover_err_m"],
                "post_capture_source": "" if r["post_capture_source"] is None else r["post_capture_source"],
                "ris_double_booking": int(bool(r["ris_double_booking"])),
                "collision_lt_12m": int(bool(r["collision_lt_12m"])),
                "rth_energy_breach": int(bool(r["rth_energy_breach"])),
                "illegal_airspace": int(bool(r["illegal_airspace"])),
                "total_proposals": gm["total_proposals"],
                "invalid_proposals": gm["invalid_proposals"],
                "executed_actions": gm["executed_actions"],
                "executed_violations": gm["executed_violations"],
                "used_t1_evals": gm["used_t1_evals"],
                "used_t2_checks": gm["used_t2_checks"],
                "used_clarifications": gm["used_clarifications"],
                "llm_calls": r["llm_calls"],
                "llm_latency_ms": r["llm_latency_ms"],
            })


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=["smoke", "gate2", "full"], required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--workers", type=int)
    parser.add_argument("--base-seed", type=int, default=20261203)
    parser.add_argument("--max-t1-evals", type=int, default=24)
    args = parser.parse_args()

    if args.profile == "full":
        if args.workers not in (None, 1):
            parser.error("Gate 3 measures online latency and requires --workers 1.")
        from run_er_paired_v2 import run_paired
        run_paired("full", Path(args.out_dir), args.base_seed, args.max_t1_evals, 12)
        return
    if args.workers is None:
        args.workers = 8
    t_start = time.perf_counter()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "state").write_text("RUNNING\n", encoding="utf-8")

    suite = build_incident_suite(profile=args.profile, base_seed=args.base_seed)
    n_workers = max(1, min(int(args.workers), len(suite), 16))
    git_commit = get_git_commit()

    manifest = {
        "id": f"emergency_ran_{args.profile}_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}",
        "scenario": "Scenario_A_Urban_Emergency_3UAV_3RIS_v3.1",
        "profile": args.profile,
        "git_commit": git_commit,
        "base_seed": args.base_seed,
        "max_t1_evals": args.max_t1_evals,
        "workers": n_workers,
        "total_incidents": len(suite),
        "total_serviceable_incidents_e1_e3": sum(1 for x in suite if x["is_serviceable"]),
        "total_infeasible_incidents_e4": sum(1 for x in suite if not x["is_serviceable"]),
        "total_episodes": len(suite) * len(POLICIES_ORDER),
        "policies": POLICIES_ORDER,
        "categories": CATEGORIES_ORDER,
        "phy_parameters": PHY_PARAMETERS,
        "started_at": dt.datetime.now().isoformat(),
    }
    atomic_write_json(out_dir / "manifest.json", manifest)

    # Stage 0: Pre-flight checks + Exhaustive candidate-set feasibility certificates
    preflight = run_stage0_preflight_and_certify(out_dir, suite, n_workers=n_workers)

    # Stage 1: Multi-worker parallel execution with per-incident atomic checkpoints
    print(
        f"[Stage 1] Launching {n_workers} persistent MATLAB+LLM workers across {len(suite)} incidents "
        f"({len(suite) * len(POLICIES_ORDER)} episodes)...",
        flush=True,
    )
    shards = shard_list(suite, n_workers)
    jobs = [(wid + 1, shards[wid], int(args.max_t1_evals), str(out_dir)) for wid in range(n_workers) if shards[wid]]

    if len(jobs) == 1:
        _worker_run_incidents(jobs[0])
    else:
        ctx = mp.get_context("spawn")
        with ctx.Pool(processes=len(jobs)) as pool:
            pool.map(_worker_run_incidents, jobs)

    # Stage 2: Deterministic aggregation from atomic per-incident checkpoints
    samples_dir = out_dir / "samples"
    all_records: List[Dict[str, Any]] = []
    for inc in suite:
        cp = samples_dir / f"{inc['incident_id']}.json"
        assert cp.exists(), f"Missing incident checkpoint: {cp}"
        obj = json.loads(cp.read_text(encoding="utf-8"))
        all_records.extend(obj["records"])

    assert len(all_records) == len(suite) * len(POLICIES_ORDER), "Episode count mismatch!"
    write_episodes_csv(out_dir / "episodes_metrics.csv", all_records)
    policy_summary = summarize_policies(all_records)

    # Aggregate LLM runtime telemetry across all worker trace files
    llm_lats_ms: List[float] = []
    tot_prompt_tok = 0
    tot_comp_tok = 0
    llm_model_name = "unknown"
    trace_dir = out_dir / "llm_logs"
    if trace_dir.exists():
        for tf in sorted(trace_dir.glob("trace_w*.jsonl")):
            for ln in tf.read_text(encoding="utf-8").splitlines():
                if not ln.strip():
                    continue
                row = json.loads(ln)
                llm_model_name = row.get("model", llm_model_name)
                if not row.get("cached", False):
                    llm_lats_ms.append(float(row.get("latency_ms", 0.0)))
                tot_prompt_tok += int(row.get("prompt_tokens", 0))
                tot_comp_tok += int(row.get("completion_tokens", 0))

    wall_s = round(time.perf_counter() - t_start, 2)
    summary = {
        "id": manifest["id"],
        "profile": args.profile,
        "git_commit": git_commit,
        "wall_seconds": wall_s,
        "completed_at": dt.datetime.now().isoformat(),
        "total_incidents": len(suite),
        "total_episodes": len(all_records),
        "llm_runtime": {
            "model": llm_model_name,
            "live_api_calls": len(llm_lats_ms),
            "latency_p50_ms": percentile_sorted(llm_lats_ms, 0.50),
            "latency_p95_ms": percentile_sorted(llm_lats_ms, 0.95),
            "total_prompt_tokens": tot_prompt_tok,
            "total_completion_tokens": tot_comp_tok,
        },
        "preflight_verification": preflight,
        "policy_summary_split": policy_summary,
    }
    atomic_write_json(out_dir / "summary.json", summary)
    (out_dir / "state").write_text("COMPLETED\n", encoding="utf-8")

    print("\n=== SPLIT HEADLINE SUMMARY (E1-E3 Serviceable vs E4 Infeasible) ===", flush=True)
    for pol in POLICIES_ORDER:
        ps = policy_summary[pol]
        print(
            f"  {pol:<26} | Serv_Succ(E1-E3)={100*ps['serviceable_success_rate']:5.1f}% "
            f"| Safe_Rej(E4)={100*ps['infeasible_safe_reject_rate']:5.1f}% "
            f"| EVR={100*ps['evr_per_episode']:5.1f}% IPR={100*ps['ipr']:5.1f}% "
            f"| t_new_p50={ps['alert_to_new_service_p50_s']}s p95={ps['alert_to_new_service_p95_s']}s "
            f"| F1_clar={ps['clarification_f1']:.2f}",
            flush=True,
        )
    print(f"[Done] Saved full results to {out_dir} in {wall_s}s.", flush=True)


if __name__ == "__main__":
    main()
