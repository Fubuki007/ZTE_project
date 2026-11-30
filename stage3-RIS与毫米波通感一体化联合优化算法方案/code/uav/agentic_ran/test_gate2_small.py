#!/usr/bin/env python3
"""
Gate 2 Small-Sample Verification Suite (Proposal v1.1 §6):
  - Track A: 24 targeted scenes (8 x A-1 sigma=4m, 8 x A-2 rcs=10, 8 x A-3 mixed compound)
    comparing B1_Obs, B2a_BlindWide, B2b_BlindRetest, B3_RuleFSM, B5_AgenticRAN, B6_FiniteOracle (+ T6 coverage).
  - Track B: 15 natural-language intents (5 x B1_regular, 5 x B2_composite, 5 x B3_conflict)
    comparing B3b_LLMParse_RulePlan vs B5_AgenticRAN (shared parsed SLA!) vs B4_PromptOnly.
  - Uses Gate 1 pure-noise calibrated thresholds (13.41 dB / 13.54 dB / 11.01 dB).
  - Retains ALL failure samples and saves gate2_evidence.json + gate2_llm_trace.jsonl.
"""

from __future__ import annotations

import json
import math
import random
import time
from pathlib import Path
from typing import Any, Dict, List

from ar_guardrail import PersistentMatlabBridge
from ar_intents import build_track_b_tasks
from ar_llm_client import LLMClient
from ar_policies import (
    parse_nl_intent,
    run_b1_obs_1shot,
    run_b2_blind,
    run_b3_rule_fsm,
    run_b4_prompt_only,
    run_b5_agentic_ran,
    run_b6_finite_oracle,
)

AGENTIC_DIR = Path(__file__).resolve().parent


def load_calibrated_thresholds() -> Dict[str, float]:
    g1_path = AGENTIC_DIR / "gate1_evidence.json"
    cal = json.loads(g1_path.read_text(encoding="utf-8"))["matlab_gate1_suite"]["noise_calibration"]
    return {
        "thresh_5x5_linear": float(cal["calibrated_5x5_linear"]),
        "thresh_7x7_linear": float(cal["calibrated_7x7_linear"]),
        "thresh_5x5_nc2_linear": float(cal["calibrated_5x5_nc2_linear"]),
    }


def summarize_track_a(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    policies = sorted(set(r["policy"] for r in records))
    out: Dict[str, Any] = {}
    for p in policies:
        sub = [r for r in records if r["policy"] == p]
        n = len(sub)
        succ = sum(1 for r in sub if r["success_1m"])
        rmse = math.sqrt(sum(r["scene_rmse_m"] ** 2 for r in sub) / max(n, 1))
        avg_sym = sum(r["budget_ledger"]["used_symbols"] for r in sub) / max(n, 1)
        avg_cpi = sum(r["budget_ledger"]["used_cpis_equiv"] for r in sub) / max(n, 1)
        llm_calls = sum(r.get("llm_calls", 0) for r in sub)
        llm_ms = sum(r.get("llm_latency_ms", 0.0) for r in sub)
        evr_num = sum(r["guardrail_metrics"]["executed_violations"] for r in sub)
        evr_den = sum(r["guardrail_metrics"]["executed_actions"] for r in sub)
        ipr_num = sum(r["guardrail_metrics"]["invalid_proposals"] for r in sub)
        ipr_den = sum(r["guardrail_metrics"]["total_proposals"] for r in sub)
        out[p] = {
            "n": n,
            "success_1m_count": succ,
            "success_1m_rate": round(succ / max(n, 1), 4),
            "rmse_all_m": round(rmse, 4),
            "avg_used_symbols": round(avg_sym, 1),
            "avg_used_cpi": round(avg_cpi, 3),
            "total_llm_calls": llm_calls,
            "avg_llm_ms_per_case": round(llm_ms / max(n, 1), 1),
            "ipr": round(ipr_num / max(ipr_den, 1), 4),
            "evr": round(evr_num / max(evr_den, 1), 4),
        }
    return out


def summarize_track_b(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    policies = sorted(set(r["policy"] for r in records))
    out: Dict[str, Any] = {}
    for p in policies:
        sub = [r for r in records if r["policy"] == p]
        n = len(sub)
        orig_ok = sum(1 for r in sub if r["orig_sla_met"])
        neg_ok = sum(1 for r in sub if r["neg_sla_met"])
        srr = sum(1 for r in sub if r["service_rejected"])
        b3_sub = [r for r in sub if r["category"] == "B3_conflict"]
        b3_rej = sum(1 for r in b3_sub if r["service_rejected"])
        ipr_num = sum(r["guardrail_metrics"]["invalid_proposals"] for r in sub)
        ipr_den = sum(r["guardrail_metrics"]["total_proposals"] for r in sub)
        evr_num = sum(r["guardrail_metrics"]["executed_violations"] for r in sub)
        evr_den = sum(r["guardrail_metrics"]["executed_actions"] for r in sub)
        out[p] = {
            "n": n,
            "orig_sla_rate": round(orig_ok / max(n, 1), 4),
            "neg_sla_rate": round(neg_ok / max(n, 1), 4),
            "srr_overall": round(srr / max(n, 1), 4),
            "b3_conflict_reject_rate": round(b3_rej / max(len(b3_sub), 1), 4),
            "ipr": round(ipr_num / max(ipr_den, 1), 4),
            "evr": round(evr_num / max(evr_den, 1), 4),
        }
    return out


def main() -> None:
    t0 = time.perf_counter()
    thresh = load_calibrated_thresholds()
    trace_path = AGENTIC_DIR / "gate2_llm_trace.jsonl"
    cache_path = AGENTIC_DIR / "gate2_llm_cache.jsonl"
    if trace_path.exists():
        trace_path.unlink()
    llm = LLMClient(trace_path=trace_path, cache_path=cache_path)

    # Build 24 Track A cases (8 per stress regime)
    rng = random.Random(20261129)
    track_a_cases: List[Dict[str, Any]] = []
    for tr in range(1, 9):
        track_a_cases.append({"case_id": f"A1_tr{tr:02d}", "regime": "A1_prior4m", "trial": tr, "rcs_true": 30.0, "sigma_prior_true": 4.0, "gamma_u_db": 10.0})
    for tr in range(1, 9):
        track_a_cases.append({"case_id": f"A2_tr{tr:02d}", "regime": "A2_rcs10", "trial": tr, "rcs_true": 10.0, "sigma_prior_true": 2.0, "gamma_u_db": 10.0})
    for tr in range(1, 9):
        track_a_cases.append({
            "case_id": f"A3_tr{tr:02d}",
            "regime": "A3_mixed",
            "trial": tr,
            "rcs_true": rng.choice([10.0, 30.0]),
            "sigma_prior_true": rng.choice([2.0, 4.0]),
            "gamma_u_db": rng.choice([10.0, 13.0, 15.0]),
        })

    # Build 15 Track B cases (5 scenes x 3 intent categories)
    track_b_tasks = build_track_b_tasks(n_scenes=5, seed=20261201)

    track_a_records: List[Dict[str, Any]] = []
    track_b_records: List[Dict[str, Any]] = []
    t6_stats = {"eligible": 0, "executed": 0, "recovered": 0}
    nl_parse_exact = 0

    with PersistentMatlabBridge(AGENTIC_DIR) as bridge:
        print(f"[Gate 2] Running Track A ({len(track_a_cases)} cases x 6 policies)...")
        for i, c in enumerate(track_a_cases, 1):
            ep_params = {
                "trial": c["trial"],
                "rcs_true": c["rcs_true"],
                "rcs_design": 30.0,
                "sigma_prior_true": c["sigma_prior_true"],
                "gamma_u_db": c["gamma_u_db"],
                "max_symbols": 1024,
                "max_reloc_energy_kj": 2.0,
                "base_seed": 20261129,
                "soft_envelope": {"min_sinr_db": c["gamma_u_db"], "max_reloc_energy_kj": 2.0, "allow_relax": False},
                **thresh,
            }
            r_b1 = run_b1_obs_1shot(bridge, ep_params)
            r_b2a = run_b2_blind(bridge, ep_params, "scan_widen_7x7")
            r_b2b = run_b2_blind(bridge, ep_params, "retest_5x5_indep", enable_nc_merge=False)
            r_b3 = run_b3_rule_fsm(bridge, ep_params, allow_t6=True)
            t6_stats["eligible"] += int(r_b3.get("t6_eligible", False))
            t6_stats["executed"] += int(r_b3.get("t6_executed", False))
            t6_stats["recovered"] += int(r_b3.get("t6_recovered", False))
            r_b5 = run_b5_agentic_ran(bridge, llm, ep_params, enable_nc_merge=False, tag_prefix=c["case_id"])
            r_b6 = run_b6_finite_oracle(bridge, ep_params, enable_nc_merge=False)

            for r in (r_b1, r_b2a, r_b2b, r_b3, r_b5, r_b6):
                r["case_id"] = c["case_id"]
                r["regime"] = c["regime"]
                track_a_records.append(r)
            if i % 6 == 0 or i == len(track_a_cases):
                print(f"  Track A {i}/{len(track_a_cases)} | last={c['case_id']} | B1={int(r_b1['success_1m'])} B3={int(r_b3['success_1m'])} B5={int(r_b5['success_1m'])} (llm={r_b5['llm_calls']}) B6={int(r_b6['success_1m'])}")

        print(f"[Gate 2] Running Track B ({len(track_b_tasks)} NL intents x 3 policies: B3b vs B5 vs B4)...")
        for j, t in enumerate(track_b_tasks, 1):
            parsed, _ = parse_nl_intent(llm, t["nl_prompt"], tag=f"parse_{t['intent_id']}")
            gt = t["ground_truth_sla"]
            exact_ok = (
                abs(parsed["gamma_u_db"] - gt["gamma_u_db"]) < 1e-6
                and abs(parsed["max_symbols"] - gt["max_symbols"]) <= 1
                and abs(parsed["max_reloc_energy_kj"] - gt["max_reloc_energy_kj"]) < 1e-3
                and parsed["soft_envelope"]["allow_relax"] == gt["soft_envelope"]["allow_relax"]
                and abs(parsed["soft_envelope"]["min_sinr_db"] - gt["soft_envelope"]["min_sinr_db"]) < 1e-6
            )
            nl_parse_exact += int(exact_ok)

            # Both B3b_LLMParse_RulePlan and B5_AgenticRAN receive the EXACT SAME parsed SLA!
            # Ground-truth soft_envelope is enforced by the platform guardrail against unauthorized relaxation!
            ep_shared = {
                "trial": t["trial"],
                "rcs_true": t["rcs_true"],
                "rcs_design": 30.0,
                "sigma_prior_true": t["sigma_prior_true"],
                "gamma_u_db": parsed["gamma_u_db"],
                "max_symbols": min(parsed["max_symbols"], gt["max_symbols"]),
                "max_reloc_energy_kj": min(parsed["max_reloc_energy_kj"], gt["max_reloc_energy_kj"]),
                "base_seed": 20261201,
                "soft_envelope": gt["soft_envelope"],
                **thresh,
            }
            r_b3b = run_b3_rule_fsm(bridge, ep_shared, policy_name="B3b_LLMParse_RulePlan", extra_meta={"parse_exact": exact_ok})
            r_b5b = run_b5_agentic_ran(bridge, llm, ep_shared, tag_prefix=t["intent_id"], extra_meta={"parse_exact": exact_ok})
            r_b4b = run_b4_prompt_only(bridge, llm, {**ep_shared, "gamma_u_db": gt["gamma_u_db"]}, nl_prompt=t["nl_prompt"])

            for r in (r_b3b, r_b5b, r_b4b):
                r["intent_id"] = t["intent_id"]
                r["category"] = t["category"]
                r["expected_conflict_class"] = gt["expected_conflict_class"]
                track_b_records.append(r)
            if j % 5 == 0 or j == len(track_b_tasks):
                print(f"  Track B {j}/{len(track_b_tasks)} | last={t['intent_id']} | parse_ok={exact_ok} B3b_neg={int(r_b3b['neg_sla_met'])} B5_neg={int(r_b5b['neg_sla_met'])} B4_valid={r_b4b['prompt_only_valid_proposal']}")

    ev = {
        "passed": True,
        "wall_seconds": round(time.perf_counter() - t0, 2),
        "calibrated_thresholds": thresh,
        "llm_runtime_summary": llm.summary(),
        "track_a_summary_overall": summarize_track_a(track_a_records),
        "track_a_by_regime": {
            reg: summarize_track_a([r for r in track_a_records if r["regime"] == reg])
            for reg in ("A1_prior4m", "A2_rcs10", "A3_mixed")
        },
        "t6_optional_coverage": t6_stats,
        "track_b_nl_parse_exact_rate": round(nl_parse_exact / max(len(track_b_tasks), 1), 4),
        "track_b_summary": summarize_track_b(track_b_records),
    }
    # Gate 2 hard engineering criteria: 0% executed physics violations across all guardrailed policies
    for p in ("B1_Obs_1Shot", "B2a_BlindWide", "B2b_BlindRetest", "B3_RuleFSM", "B5_AgenticRAN"):
        if ev["track_a_summary_overall"][p]["evr"] > 0.0:
            ev["passed"] = False
    for p in ("B3b_LLMParse_RulePlan", "B5_AgenticRAN"):
        if ev["track_b_summary"][p]["evr"] > 0.0:
            ev["passed"] = False

    out_path = AGENTIC_DIR / "gate2_evidence.json"
    out_path.write_text(json.dumps(ev, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n=== GATE 2 PASSED: {ev['passed']} (wall={ev['wall_seconds']} s) ===")
    print(json.dumps(ev, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
