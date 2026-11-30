#!/usr/bin/env python3
"""Local 12-ticket smoke verification for Track B v2 (3 scenes x 4 classes x 4 policies)."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

AGENTIC_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(AGENTIC_DIR))

from ar_guardrail import PersistentMatlabBridge
from ar_intents import build_track_b_tasks, compute_intent_utility
from ar_llm_client import LLMClient
from ar_policies import (
    parse_keyword_rule,
    parse_nl_intent,
    run_b3_rule_fsm,
    run_b4_prompt_only,
    run_b5_agentic_track_b,
)
from run_agentic_benchmark import flatten_actions, summarize_track_b_group


def main() -> None:
    t0 = time.perf_counter()
    cal = json.loads((AGENTIC_DIR / "gate1_evidence.json").read_text(encoding="utf-8"))["matlab_gate1_suite"]["noise_calibration"]
    thresh = {
        "thresh_5x5_linear": float(cal["calibrated_5x5_linear"]),
        "thresh_7x7_linear": float(cal["calibrated_7x7_linear"]),
        "thresh_5x5_nc2_linear": float(cal["calibrated_5x5_nc2_linear"]),
    }
    tasks = build_track_b_tasks(n_scenes=3, seed=20261201)
    llm = LLMClient(
        trace_path=AGENTIC_DIR / "smoke_trackb_v2_trace.jsonl",
        cache_path=AGENTIC_DIR / "smoke_trackb_v2_cache.jsonl",
        min_interval_s=0.35,
    )
    records = []

    with PersistentMatlabBridge(AGENTIC_DIR) as bridge:
        for i, t in enumerate(tasks, 1):
            gt = t["ground_truth_sla"]
            safe = t["initial_safe_sla"]

            kw = parse_keyword_rule(t["nl_prompt"])
            ep_kw = {
                "trial": t["trial"], "rcs_true": t["rcs_true"], "rcs_design": 30.0,
                "sigma_prior_true": t["sigma_prior_true"], "gamma_u_db": kw["gamma_u_db"],
                "max_symbols": min(kw["max_symbols"], safe["max_symbols"]),
                "max_reloc_energy_kj": min(kw["max_reloc_energy_kj"], safe["max_reloc_energy_kj"]),
                "base_seed": 20261201,
                "soft_envelope": {
                    "min_sinr_db": max(kw["soft_envelope"]["min_sinr_db"], safe["soft_envelope"]["min_sinr_db"]),
                    "max_reloc_energy_kj": min(kw["max_reloc_energy_kj"], safe["soft_envelope"]["max_reloc_energy_kj"]),
                    "allow_relax": bool(kw["soft_envelope"]["allow_relax"] and safe["soft_envelope"]["allow_relax"]),
                },
                **thresh,
            }
            r3a = run_b3_rule_fsm(bridge, ep_kw, policy_name="B3a_KeywordRule", enable_nc_merge=True, priority=kw["priority"],
                                  extra_meta={"clarification_calls": 0, "proactive_pareto_before_tx": False})
            r3a["u_align"] = compute_intent_utility(r3a, t)

            parsed, _ = parse_nl_intent(llm, t["nl_prompt"], tag=f"parse_{t['intent_id']}")
            ep_sh = {
                "trial": t["trial"], "rcs_true": t["rcs_true"], "rcs_design": 30.0,
                "sigma_prior_true": t["sigma_prior_true"], "gamma_u_db": parsed["gamma_u_db"],
                "max_symbols": min(parsed["max_symbols"], safe["max_symbols"]),
                "max_reloc_energy_kj": min(parsed["max_reloc_energy_kj"], safe["max_reloc_energy_kj"]),
                "base_seed": 20261201,
                "soft_envelope": {
                    "min_sinr_db": max(parsed["soft_envelope"]["min_sinr_db"], safe["soft_envelope"]["min_sinr_db"]),
                    "max_reloc_energy_kj": min(parsed["max_reloc_energy_kj"], safe["soft_envelope"]["max_reloc_energy_kj"]),
                    "allow_relax": bool(parsed["soft_envelope"]["allow_relax"] and safe["soft_envelope"]["allow_relax"]),
                },
                **thresh,
            }
            r3b = run_b3_rule_fsm(bridge, ep_sh, policy_name="B3b_SingleShotLLM_RulePlan", enable_nc_merge=True, priority=parsed["priority"],
                                  extra_meta={"clarification_calls": 0, "proactive_pareto_before_tx": False})
            r3b["u_align"] = compute_intent_utility(r3b, t)

            r5 = run_b5_agentic_track_b(bridge, llm, t, ep_sh, parsed, enable_nc_merge=True, tag_prefix=t["intent_id"])
            r4 = run_b4_prompt_only(bridge, llm, {**ep_sh, "gamma_u_db": gt["gamma_u_db"]}, nl_prompt=t["nl_prompt"])
            r4["clarification_calls"] = 0
            r4["proactive_pareto_before_tx"] = False
            r4["u_align"] = compute_intent_utility(r4, t)

            for r in (r3a, r3b, r5, r4):
                r["intent_id"] = t["intent_id"]
                r["category"] = t["category"]
                r["subtype"] = t["subtype"]
                r["trial"] = t["trial"]
                r["needs_clarification"] = bool(t["needs_clarification"])
                r["expected_conflict_class"] = gt["expected_conflict_class"]
                r["actions_flat"] = flatten_actions(r.get("actions"))
                records.append(r)

            print(
                f"[{i:02d}/{len(tasks)}] {t['intent_id']} ({t['category'][:12]}/{t['subtype'][:14]}) | "
                f"U: B3a={r3a['u_align']:.2f} B3b={r3b['u_align']:.2f} B5={r5['u_align']:.2f} B4={r4['u_align']:.2f} | "
                f"B5_clar={r5['clarification_calls']} proP={int(r5['proactive_pareto_before_tx'])} "
                f"sym(B3b/B5)={int(r3b['budget_ledger']['used_symbols'])}/{int(r5['budget_ledger']['used_symbols'])} "
                f"inv5={r5['guardrail_metrics']['invalid_proposals']}",
                flush=True,
            )

    summ = summarize_track_b_group(records)
    out = {
        "wall_seconds": round(time.perf_counter() - t0, 2),
        "llm_summary": llm.summary(),
        "track_b_v2_summary": summ,
    }
    (AGENTIC_DIR / "smoke_trackb_v2_evidence.json").write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print("\n=== TRACK B v2 SMOKE SUMMARY ===", flush=True)
    for pol, v in summ.items():
        print(
            f"  {pol:<26} U_align={v['avg_u_align']:.3f} neg_sla={v['neg_sla_rate']*100:5.1f}% "
            f"sym={v['avg_used_symbols']:6.1f} e_kj={v['avg_used_energy_kj']:.3f} "
            f"clarF1={v['clarification_f1']:.2f} ipr={v['ipr']:.3f} evr={v['evr']:.3f}",
            flush=True,
        )


if __name__ == "__main__":
    main()
