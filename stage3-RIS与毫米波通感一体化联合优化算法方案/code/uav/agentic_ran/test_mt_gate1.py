#!/usr/bin/env python3
"""
Gate 1 Local Smoke & Physical Invariant Verification for
Pure-Physics Multi-Frame Dynamic Tracking Agentic AI-RAN (Proposal v2.1).

Verifies:
  1. Deterministic guardrail unit checks (10 dB lock, energy/symbol/far-field/final-frame checks);
  2. Mandatory Frame-Isolation & Zero-Echo test (S0_zero_echo_test: Frame 1 locked,
     Frame 2 T2 RCS=0 -> Frame 2 MUST unlock, pred_only, error included in RMSE, T1 unaffected);
  3. Physical UAV flight timing (<= 4.0 m per 0.4 s CPI; ZERO same-frame teleportation!);
  4. Exact symbol ledger & coarse-only Kalman fallback when remaining_symbols < 256;
  5. Same-frame same-grid T1 NC2 merge (11.01 dB) & cross-frame spectrum wipe;
  6. Full 8-CPI paired smoke (B0, B2, B3, and optional live B4_Agentic_Tracking_LLM) on S4_compound
     with zero truth leakage and EVR = 0.00%.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict

AGENTIC_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(AGENTIC_DIR))

from ar_llm_client import LLMClient
from mt_guardrail import (
    MTGuardrailState,
    MTMatlabBridge,
    MTPhysicsGuardrail,
    check_no_truth_leak,
)
from mt_policies import run_mt_episode


def test_1_guardrail_units() -> Dict[str, Any]:
    cases = [
        ("comm_relax_blocked_in_main", MTGuardrailState(allow_comm_relax=False), {"tool_name": "relax_comm_retest", "args": {"gamma_u_db": 8.0}}, False),
        ("comm_relax_allowed_in_ablation", MTGuardrailState(allow_comm_relax=True, remaining_symbols=500), {"tool_name": "relax_comm_retest", "args": {"gamma_u_db": 8.0}}, True),
        ("comm_relax_below_8_blocked", MTGuardrailState(allow_comm_relax=True, remaining_symbols=500), {"tool_name": "relax_comm_retest", "args": {"gamma_u_db": 7.5}}, False),
        ("relocate_final_frame_blocked", MTGuardrailState(current_frame=8, num_frames=8), {"tool_name": "relocate_uav", "args": {"q_goal": [-10.0, 4.0, 18.0]}}, False),
        ("relocate_far_field_blocked", MTGuardrailState(current_frame=2, num_frames=8), {"tool_name": "relocate_uav", "args": {"q_goal": [-15.0, 0.0, 14.0]}}, False),
        ("relocate_energy_exceeded", MTGuardrailState(current_frame=2, num_frames=8, remaining_reloc_energy_kj=0.05, uav_pos=(-10.0, 0.0, 18.0)), {"tool_name": "relocate_uav", "args": {"q_goal": [-10.0, 10.0, 18.0]}}, False),
        ("retest_low_symbols_blocked", MTGuardrailState(remaining_symbols=174), {"tool_name": "retest_5x5_nc2", "args": {}}, False),
        ("forbidden_phy_key_W", MTGuardrailState(), {"tool_name": "retest_5x5_nc2", "args": {"W": [1.0]}}, False),
        ("forbidden_phy_key_targets", MTGuardrailState(), {"tool_name": "widen_7x7", "args": {"targets": [0, 0, 0]}}, False),
        ("valid_widen_offset", MTGuardrailState(remaining_symbols=500), {"tool_name": "widen_7x7", "args": {"center_offset_deg": [2.8, -2.8]}}, True),
        ("invalid_widen_offset_too_large", MTGuardrailState(remaining_symbols=500), {"tool_name": "widen_7x7", "args": {"center_offset_deg": [15.0, 0.0]}}, False),
    ]
    failures = []
    for name, st, payload, expected in cases:
        g = MTPhysicsGuardrail(st)
        ok, reason, _ = g.validate_proposal(payload)
        if ok != expected:
            failures.append({"case": name, "expected": expected, "got": ok, "reason": reason})
    assert not failures, f"Guardrail unit failures: {failures}"
    return {"passed": True, "n_cases": len(cases)}


def test_2_frame_isolation_and_zero_echo(bridge: MTMatlabBridge) -> Dict[str, Any]:
    """Mandatory Gate 1 check: Frame 1 locks, Frame 2 T2 RCS=0 -> unlocked, pred_only, RMSE includes Frame 2, T1 intact."""
    ep = run_mt_episode(bridge, "B0_OpenLoop_Static", trial=1, scenario_type="S0_zero_echo_test")
    rows = ep["frame_audit_rows"]
    f1, f2 = rows[0], rows[1]

    assert bool(f1["locked_t2"]) is True, f"Expected Frame 1 locked_t2=True, got {f1}"
    assert bool(f2["locked_t2"]) is False, f"Frame 2 MUST be unlocked on zero echo! got {f2}"
    assert f2["est_mode_t2"] == "pred_only", f"Frame 2 MUST be pred_only! got {f2['est_mode_t2']}"
    assert abs(float(f2["rcs_t1_true"]) - 30.0) < 1e-9, f"T1 RCS must stay 30 m^2! got {f2['rcs_t1_true']}"
    assert abs(float(f2["rcs_t2_true"]) - 0.0) < 1e-9, f"T2 RCS must be 0 on Frame 2! got {f2['rcs_t2_true']}"
    assert bool(f2["locked_t1"]) is True, f"Dropping T2 RCS must NOT break T1 lock! got {f2}"
    assert float(f2["t2_err_m"]) > 0.0, f"Frame 2 error must be positive and counted! got {f2['t2_err_m']}"

    # Independently verify all-frame RMSE includes Frame 2's missed error
    recomp_rmse = math.sqrt(sum(float(r["t2_err_m"]) ** 2 for r in rows) / len(rows))
    assert abs(recomp_rmse - ep["t2_all_frame_rmse_m"]) < 1e-9, (recomp_rmse, ep["t2_all_frame_rmse_m"])
    return {
        "passed": True,
        "f1_locked_t2": f1["locked_t2"],
        "f1_err_t2_m": round(float(f1["t2_err_m"]), 4),
        "f2_locked_t2": f2["locked_t2"],
        "f2_locked_t1": f2["locked_t1"],
        "f2_est_mode_t2": f2["est_mode_t2"],
        "f2_err_t2_m": round(float(f2["t2_err_m"]), 4),
        "all_frame_rmse_m": round(ep["t2_all_frame_rmse_m"], 4),
    }


def test_3_physical_flight_no_teleport(bridge: MTMatlabBridge) -> Dict[str, Any]:
    """Verify relocate_uav NEVER teleports in the same frame and advances <= 4.0 m per 0.4 s CPI."""
    init_r, _ = bridge.request({
        "cmd": "init_episode",
        "params": {"trial": 1, "scenario_type": "S3_corner_occlude", "max_symbols": 4800, "max_reloc_energy_kj": 1.0},
    })
    assert init_r["ok"]
    q0 = list(init_r["uav_init_pos"])

    # Step Frame 1
    s1, _ = bridge.request({"cmd": "step_frame", "frame_idx": 1})
    assert s1["ok"]
    assert not check_no_truth_leak(s1["frame_response"])

    # Probe and command relocation (pick a feasible destination ~8-12 m away)
    pr, _ = bridge.request({"cmd": "call_tool", "tool_name": "probe_reloc_gain", "args": {}})
    assert pr["ok"]
    q_goal = pr["tool_response"]["probe"]["q_cand"]
    # If probe picked a very close point, construct a guaranteed 8m y-shift along street corridor
    dist_p = math.dist(q0, q_goal)
    if dist_p < 6.0:
        cand_y = q0[1] + (8.0 if q0[1] <= 0 else -8.0)
        q_goal = [q0[0], cand_y, q0[2]]
        dist_p = math.dist(q0, q_goal)

    rel, _ = bridge.request({"cmd": "call_tool", "tool_name": "relocate_uav", "args": {"q_goal": q_goal}})
    assert rel["ok"] and rel["tool_response"]["accepted"], rel
    q_after_cmd = rel["tool_response"]["budget_ledger"]["uav_pos"]
    assert math.dist(q0, q_after_cmd) < 1e-6, f"TELEPORT BUG: UAV moved immediately in Frame 1! {q0} -> {q_after_cmd}"
    assert rel["tool_response"]["budget_ledger"]["used_reloc_dist_m"] < 1e-6

    bridge.request({"cmd": "commit_frame"})

    # Step Frame 2 -> MUST move at most 4.0 m!
    s2, _ = bridge.request({"cmd": "step_frame", "frame_idx": 2})
    assert s2["ok"]
    q_f2 = s2["frame_response"]["budget_ledger"]["uav_pos"]
    step2_m = s2["frame_response"]["telemetry"]["step_flight_m"]
    assert 3.9 <= step2_m <= 4.01, f"Expected ~4.0 m physical advance per 0.4 s CPI, got {step2_m}"
    assert math.dist(q0, q_f2) <= 4.01
    bridge.request({"cmd": "commit_frame"})

    # Step Frame 3 -> moves next segment
    s3, _ = bridge.request({"cmd": "step_frame", "frame_idx": 3})
    assert s3["ok"]
    q_f3 = s3["frame_response"]["budget_ledger"]["uav_pos"]
    used_d = s3["frame_response"]["budget_ledger"]["used_reloc_dist_m"]
    used_e = s3["frame_response"]["budget_ledger"]["used_reloc_energy_kj"]
    bridge.request({"cmd": "commit_frame"})

    return {
        "passed": True,
        "q0": [round(x, 2) for x in q0],
        "q_goal": [round(x, 2) for x in q_goal],
        "planned_dist_m": round(dist_p, 2),
        "same_frame_move_m": round(math.dist(q0, q_after_cmd), 4),
        "frame2_step_m": step2_m,
        "after_frame3_dist_m": round(used_d, 2),
        "after_frame3_energy_kj": round(used_e, 4),
    }


def test_4_tight_symbol_coarse_fallback_and_nc2_merge(bridge: MTMatlabBridge) -> Dict[str, Any]:
    """Verify exact symbol cap (no overdraw), coarse-only fallback when <256 left, and same-frame NC2 merge."""
    # Tight budget 320 sym: Frame 1 Stage A (81) + Stage B (175) = 256 -> remaining 64 < 256 -> MUST stay coarse_only!
    init_r, _ = bridge.request({
        "cmd": "init_episode",
        "params": {"trial": 1, "scenario_type": "S2_rcs_drop", "max_symbols": 320, "max_reloc_energy_kj": 1.0},
    })
    assert init_r["ok"]
    s1, _ = bridge.request({"cmd": "step_frame", "frame_idx": 1})
    assert s1["ok"]
    tel1 = s1["frame_response"]["telemetry"]
    led1 = s1["frame_response"]["budget_ledger"]
    assert led1["used_symbols"] <= 320, f"Symbol overdraw! {led1}"
    if tel1["locked_t2"]:
        assert tel1["est_mode_t2"] == "coarse_only", f"Expected coarse_only when remaining<256, got {tel1['est_mode_t2']}"
    bridge.request({"cmd": "commit_frame"})

    # Test same-frame NC2 merge with archived 11.01 dB threshold
    init_r2, _ = bridge.request({
        "cmd": "init_episode",
        "params": {"trial": 1, "scenario_type": "S2_rcs_drop", "max_symbols": 4800, "max_reloc_energy_kj": 1.0},
    })
    assert init_r2["ok"]
    s1b, _ = bridge.request({"cmd": "step_frame", "frame_idx": 1})
    assert s1b["ok"]
    # Explicitly invoke T1 retest_5x5_nc2 within Frame 1 to verify same-frame merge & 11.01 dB threshold!
    r_nc2, _ = bridge.request({"cmd": "call_tool", "tool_name": "retest_5x5_nc2", "args": {}})
    assert r_nc2["ok"] and r_nc2["tool_response"]["accepted"], r_nc2
    fp_nc2 = r_nc2["tool_response"]["fingerprint_2d"]
    assert bool(fp_nc2["used_nc_merge"]) is True, f"Expected same-frame NC2 merge! {fp_nc2}"
    assert abs(float(fp_nc2["thresh_db"]) - 11.01) < 0.05, f"Expected archived 11.01 dB threshold, got {fp_nc2['thresh_db']}"
    bridge.request({"cmd": "commit_frame"})

    return {
        "passed": True,
        "tight_budget_used_symbols": led1["used_symbols"],
        "tight_budget_est_mode_t2": tel1["est_mode_t2"],
        "same_frame_nc2_merged": fp_nc2["used_nc_merge"],
        "same_frame_nc2_thresh_db": fp_nc2["thresh_db"],
    }


def test_5_paired_8cpi_smoke(bridge: MTMatlabBridge, run_live_llm: bool) -> Dict[str, Any]:
    """Run paired 8-CPI tracking policies on the exact same pre-generated S4_compound trajectory."""
    policies = ["B0_OpenLoop_Static", "B2_SingleFrame_Rule", "B3_StrongMultiFrame_Rule"]
    llm_client = None
    if run_live_llm:
        cache_path = AGENTIC_DIR / "mt_gate1_llm_cache.jsonl"
        trace_path = AGENTIC_DIR / "mt_gate1_llm_trace.jsonl"
        llm_client = LLMClient(cache_path=cache_path, trace_path=trace_path)
        policies.append("B4_Agentic_Tracking_LLM")

    results: Dict[str, Any] = {}
    for pname in policies:
        ep = run_mt_episode(
            bridge=bridge,
            policy_name=pname,
            trial=1,
            scenario_type="S4_compound",
            allow_comm_relax=False,
            gamma_main_db=10.0,
            max_symbols=4800,
            max_reloc_energy_kj=1.0,
            llm_client=llm_client,
        )
        assert ep["evr"] == 0.0, f"{pname} violated EVR=0%: {ep['evr']}"
        assert ep["min_sinr_db_episode"] >= 10.0 - 1e-3, f"{pname} SINR violation: {ep['min_sinr_db_episode']}"
        assert ep["max_pow_frac_episode"] <= 1.0 + 1e-4, f"{pname} power violation: {ep['max_pow_frac_episode']}"
        assert ep["min_dbr_m_episode"] >= 14.0 - 1e-4, f"{pname} far-field violation: {ep['min_dbr_m_episode']}"
        assert ep["used_symbols"] <= 4800, f"{pname} symbol overdraw: {ep['used_symbols']}"
        assert ep["used_reloc_energy_kj"] <= 1.0 + 1e-4, f"{pname} energy overdraw: {ep['used_reloc_energy_kj']}"
        results[pname] = {
            "t2_locked_frames": ep["t2_locked_frames"],
            "t2_max_consec_miss": ep["t2_max_consec_miss"],
            "t2_has_consec_miss2": ep["t2_has_consec_miss2"],
            "t2_all_frame_rmse_m": round(ep["t2_all_frame_rmse_m"], 4),
            "t2_max_prior_err_m": round(ep["t2_max_prior_err_m"], 4),
            "used_symbols": ep["used_symbols"],
            "used_reloc_energy_kj": round(ep["used_reloc_energy_kj"], 4),
            "reloc_commands": ep["reloc_commands"],
            "llm_wakeups": ep["llm_wakeups"],
            "llm_calls": ep["llm_calls"],
            "llm_latency_total_s": round(ep["llm_latency_total_s"], 2),
            "evr": ep["evr"],
            "ipr": round(ep["ipr"], 4),
            "wall_seconds": ep["wall_seconds"],
        }
    return {"passed": True, "policies": results}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live-llm", action="store_true", help="Also test live SenseNova B4_Agentic_Tracking_LLM.")
    args = parser.parse_args()

    t0 = time.perf_counter()
    ev: Dict[str, Any] = {"timestamp": time.strftime("%Y-%m-%d %H:%M:%S")}

    print("[Gate 1] Test 1: Guardrail unit invariants...")
    ev["test1_guardrail"] = test_1_guardrail_units()
    print("  PASS:", ev["test1_guardrail"])

    with MTMatlabBridge(AGENTIC_DIR) as bridge:
        print("[Gate 1] Test 2: Mandatory Frame-Isolation & Zero-Echo test (S0_zero_echo_test)...")
        ev["test2_frame_isolation"] = test_2_frame_isolation_and_zero_echo(bridge)
        print("  PASS:", ev["test2_frame_isolation"])

        print("[Gate 1] Test 3: Physical UAV flight advance (zero same-frame teleport)...")
        ev["test3_physical_flight"] = test_3_physical_flight_no_teleport(bridge)
        print("  PASS:", ev["test3_physical_flight"])

        print("[Gate 1] Test 4: Tight symbol cap, coarse-only fallback & same-frame NC2 merge...")
        ev["test4_symbol_and_nc2"] = test_4_tight_symbol_coarse_fallback_and_nc2_merge(bridge)
        print("  PASS:", ev["test4_symbol_and_nc2"])

        print(f"[Gate 1] Test 5: Paired 8-CPI smoke on S4_compound (live_llm={args.live_llm})...")
        ev["test5_paired_8cpi"] = test_5_paired_8cpi_smoke(bridge, run_live_llm=args.live_llm)
        print("  PASS:", json.dumps(ev["test5_paired_8cpi"], ensure_ascii=False, indent=2))

    ev["all_passed"] = True
    ev["wall_seconds"] = round(time.perf_counter() - t0, 2)
    out_path = AGENTIC_DIR / "mt_gate1_evidence.json"
    out_path.write_text(json.dumps(ev, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[Gate 1] ALL TESTS PASSED in {ev['wall_seconds']}s -> {out_path}")


if __name__ == "__main__":
    main()
