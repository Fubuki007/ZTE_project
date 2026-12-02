#!/usr/bin/env python3
"""
Gate-1 Verification Suite for Scenario A: Urban Emergency 3-UAV x 3-RIS AI-RAN (v3.1).

Verifies all 4 review requirements end-to-end:
  1. 30/30 fleet guardrail adversarial interception (`EVR = 0.00%`);
  2. 3-Zone x 5-Waypoint strict NLoS building blockage (`los_true == 0`) & front-face RIS
     visibility (`ci > 0, co > 0, d_BR >= 14.0 m`) on East (RIS-1), North (RIS-2), West (RIS-3);
  3. Complete E1 Relay Flagship Case across all 6 policies (B0, B1, B2, B3a, upgraded B3b, B4)
     with LIVE SenseNova LLM calls, continuous 0.1 s anti-collision check (>= 12.0 m), explicit
     battery joule + RTH flight reserve accounting, 4 timeline milestones (`t_old_last_service_s`,
     `t_new_arrive_s`, `t_ris_handover_s`, `t_new_first_service_s`), and authentic 28 GHz
     12,672-subcarrier noisy OFDM echo capture both pre-handover and post-handover;
  4. Zero-byte modification check on frozen `code/uav/nlos_crb/`.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

ER_DIR = Path(__file__).resolve().parent
AGENTIC_DIR = ER_DIR.parent / "agentic_ran"
REPO_ROOT = ER_DIR.parents[3]
if str(AGENTIC_DIR) not in sys.path:
    sys.path.insert(0, str(AGENTIC_DIR))
if str(ER_DIR) not in sys.path:
    sys.path.insert(0, str(ER_DIR))

from ar_llm_client import LLMClient
from er_guardrail import ERMatlabBridge, run_30_fleet_guardrail_adversarial_tests
from er_incidents import build_e1_relay_flagship
from er_policies import (
    run_b0_static_partition,
    run_b1_greedy_single_uav,
    run_b2_no_guardrail_raw_llm,
    run_b3a_strong_fixed_rule,
    run_b3b_llm_intent_enum_planner,
    run_b4_agentic_emergency_ran,
)


def check_frozen_nlos_crb_untouched() -> dict:
    rel_nlos = "stage3-RIS与毫米波通感一体化联合优化算法方案/code/uav/nlos_crb"
    proc = subprocess.run(
        ["git", "status", "--porcelain", "--", rel_nlos],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    dirty_lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    return {
        "frozen_path": rel_nlos,
        "zero_modifications": len(dirty_lines) == 0,
        "dirty_entries": dirty_lines,
    }


def main() -> None:
    t_start = time.perf_counter()
    print("=== [Gate 1 · Check 1/4] Running 30 Fleet Guardrail Adversarial Tests ===", flush=True)
    adv_res = run_30_fleet_guardrail_adversarial_tests()
    assert adv_res["passed_30_of_30"], f"Guardrail adversarial test failed: {adv_res}"
    print(f"  PASS: {adv_res['blocked_count']}/{adv_res['total_adversarial_tests']} adversarial proposals intercepted.", flush=True)

    llm = LLMClient(
        trace_path=ER_DIR / "gate1_llm_trace.jsonl",
        cache_path=None,  # Force LIVE SenseNova API calls for authentic latency measurement!
        min_interval_s=0.35,
    )
    incident = build_e1_relay_flagship(seed=20261202)

    with ERMatlabBridge(ER_DIR) as bridge:
        ping_resp, _ = bridge.request({"cmd": "ping"})
        print(f"  MATLAB persistent worker connected ({ping_resp['matlab_version']}, {ping_resp['version']}).", flush=True)

        print("\n=== [Gate 1 · Check 2/4] Verifying 6-Building / 3-RIS 5-Waypoint Geometry ===", flush=True)
        geo_resp, _ = bridge.request({"cmd": "audit_geometry_links"})
        geo = geo_resp["geometry_audit"]
        assert geo["all_ris_mounts_ok"], f"RIS mount check failed: {geo['ris_mounts']}"
        assert geo["all_zones_strict_nlos_ris_ok"], f"Zone NLoS check failed: {geo['zones']}"
        for z in geo["zones"]:
            c0 = z["candidates"][0]
            print(
                f"  Zone {z['zone']:<5} ({z['ris_id']}): blocked_5wp={c0['direct_blocked_all_5']} "
                f"bs_ris_los={c0['bs_ris_los']} ris_tgt_5wp={c0['ris_tgt_los_all_5']} "
                f"d_br={c0['d_br_m']}m ci={c0['ci']} co_min={c0['co_min']}",
                flush=True,
            )

        print("\n=== [Gate 1 · Check 3/4] Running Complete E1 Relay Across All 6 Policies ===", flush=True)
        r_b0 = run_b0_static_partition(bridge, incident)
        r_b1 = run_b1_greedy_single_uav(bridge, incident)
        r_b2 = run_b2_no_guardrail_raw_llm(bridge, llm, incident)
        r_b3a = run_b3a_strong_fixed_rule(bridge, incident, max_t1_evals=24)
        r_b3b = run_b3b_llm_intent_enum_planner(bridge, llm, incident, max_t1_evals=24)
        r_b4 = run_b4_agentic_emergency_ran(bridge, llm, incident, max_t1_evals=24)

    policy_results = [r_b0, r_b1, r_b2, r_b3a, r_b3b, r_b4]
    for r in policy_results:
        cr = r.get("commit_result") or {}
        out = r["outcome"]
        gm = r["guardrail_metrics"]
        wf_pre = ((cr.get("waveform_checks") or {}).get("pre_handover")) or {}
        wf_post = ((cr.get("waveform_checks") or {}).get("post_handover")) or {}
        pre_err = (wf_pre.get("audit_only") or {}).get("final_err_nlos_m")
        post_err = out.get("post_handover_err_m")
        print(
            f"  {r['policy']:<26} | success={str(out['serviceable_success']):<5} "
            f"EVR={gm['evr']:.2f} IPR={gm['ipr']:.2f} | "
            f"t_plan={r['plan_delay_s']:5.2f}s t_old={str(cr.get('t_old_last_service_s')):<4} "
            f"t_arr={str(cr.get('t_new_arrive_s')):<4} t_ho={str(cr.get('t_ris_handover_s')):<4} "
            f"t_new={str(cr.get('t_new_first_service_s')):<4} gap={str(cr.get('max_primary_service_gap_s')):<4}s | "
            f"minDist={str(cr.get('min_inter_uav_dist_m')):<5}m "
            f"SOC_end={cr.get('final_soc_pct')} | "
            f"pre_err={f'{pre_err*100:.2f}cm' if isinstance(pre_err, (int, float)) else 'N/A'} "
            f"post_err={f'{post_err*100:.2f}cm' if isinstance(post_err, (int, float)) else 'N/A'}",
            flush=True,
        )

    print("\n=== [Gate 1 · Check 4/4] Auditing Frozen nlos_crb Integrity & Relay Assertions ===", flush=True)
    frozen_chk = check_frozen_nlos_crb_untouched()
    assert frozen_chk["zero_modifications"], f"Frozen nlos_crb was modified: {frozen_chk}"
    print("  PASS: code/uav/nlos_crb/ has 0 modified/untracked bytes.", flush=True)

    # Strict assertions on B3a, upgraded B3b, and B4 on the flagship E1 relay scenario
    for r_good in (r_b3a, r_b3b, r_b4):
        pname = r_good["policy"]
        cr = r_good["commit_result"]
        assert cr is not None, f"{pname} did not commit a fleet plan!"
        assert r_good["guardrail_metrics"]["evr"] == 0.0, f"{pname} had non-zero EVR!"
        assert not cr["violations"]["any_violation"], f"{pname} had timeline violation: {cr['violations']}"
        assert cr["min_inter_uav_dist_m"] >= 12.0, f"{pname} violated 12m separation: {cr['min_inter_uav_dist_m']}"
        assert all(s >= 20.0 - 0.05 for s in cr["final_soc_pct"]), f"{pname} breached 20% RTH SOC: {cr['final_soc_pct']}"
        assert cr["zero_blackout_achieved"], f"{pname} failed zero-blackout check: gap={cr['max_primary_service_gap_s']}s"

        wf_pre = cr["waveform_checks"]["pre_handover"]
        wf_post = cr["waveform_checks"]["post_handover"]
        assert wf_pre["locked_nlos"] and (not wf_pre["audit_only"]["los_vis_true_nlos"]), f"{pname} pre-handover NLoS invalid"
        assert wf_post["locked_nlos"] and (not wf_post["audit_only"]["los_vis_true_nlos"]), f"{pname} post-handover NLoS invalid"
        assert wf_post["capture_source"] == "stage_b_rr", f"{pname} post-handover did not lock via RIS reflection!"
        assert r_good["outcome"]["serviceable_success"] is True, f"{pname} did not achieve serviceable_success!"

    evidence = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "wall_seconds": round(time.perf_counter() - t_start, 2),
        "llm_model": llm.model,
        "llm_total_calls": llm.total_calls,
        "llm_latencies_ms": [round(x, 2) for x in llm.latencies_ms],
        "frozen_nlos_crb_check": frozen_chk,
        "guardrail_30_adversarial": adv_res,
        "geometry_5wp_audit": geo,
        "e1_flagship_results": policy_results,
    }
    out_path = ER_DIR / "gate1_e1_relay_evidence.json"
    out_path.write_text(json.dumps(evidence, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nALL GATE-1 CHECKS PASSED! Evidence saved to {out_path.name} (wall={evidence['wall_seconds']}s).", flush=True)


if __name__ == "__main__":
    main()
