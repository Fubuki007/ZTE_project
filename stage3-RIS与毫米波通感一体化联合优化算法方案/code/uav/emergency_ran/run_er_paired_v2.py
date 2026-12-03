#!/usr/bin/env python3
"""
Paired Out-of-Sample Validation & Independent Bootstrap Audit Runner for Unified Symbiotic Agent (`B4v2`).

Compares 4 guardrailed policies under IDENTICAL budgets (`max_t1_evals = 24`, `max_clarifications = 1`,
`cache = disabled`, `workers = 1` for zero file-lock timing distortion, rotated execution orders):
  1. `B3a_StrongFixedRule`          : Deterministic nominal SOP + Guardrail (no LLM, no T3)
  2. `B3b_LLMIntent_EnumPlanner`    : One-shot SenseNova intent parser + single-stage budgeted candidate enumerator
  3. `B4_Agentic_EmergencyRAN`      : Free-form multi-turn ReAct tool-calling agent (Gate 2 baseline)
  4. `B4v2_BudgetReservedSymbiotic` : Proposed two-stage quota-reserved neuro-symbolic slow-loop agent

Modes:
  - `smoke`    :  4 held-out incidents (trial 17 of E1-E4, 16 episodes) — local smoke test per AGENTS.md
  - `paired24` : 24 held-out incidents (trials 17..22 of E1-E4 = 6 per class, all 24 permutations of
                 the 4 policies used once each = 96 episodes) — formal server paired validation
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import itertools
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ER_DIR = Path(__file__).resolve().parent
AGENTIC_DIR = ER_DIR.parent / "agentic_ran"
if str(AGENTIC_DIR) not in sys.path:
    sys.path.insert(0, str(AGENTIC_DIR))
if str(ER_DIR) not in sys.path:
    sys.path.insert(0, str(ER_DIR))

from ar_llm_client import LLMClient
from er_audit import paired_incident_bootstrap
from er_guardrail import ERMatlabBridge, run_30_fleet_guardrail_adversarial_tests
from er_incidents import _build_e1_case, _build_e2_case, _build_e3_case, _build_e4_case
from er_policies import (
    run_b0_static_partition, run_b1_greedy_single_uav, run_b2_no_guardrail_raw_llm,
    certify_incident_on_candidates,
    run_b3a_strong_fixed_rule,
    run_b3b_llm_intent_enum_planner,
    run_b4_agentic_emergency_ran,
    run_b4_budget_reserved_symbiotic,
)
from run_er_benchmark import (
    CATEGORIES_ORDER, PHY_PARAMETERS, POLICIES_ORDER,
    _compact_episode_record,
    atomic_write_json,
    check_frozen_nlos_files,
    get_git_commit,
    percentile_sorted,
    write_episodes_csv,
)

PAIRED_POLICIES = (
    "B3a_StrongFixedRule",
    "B3b_LLMIntent_EnumPlanner",
    "B4_Agentic_EmergencyRAN",
    "B4v2_BudgetReservedSymbiotic",
)


def build_heldout_suite(mode: str, base_seed: int = 20401203) -> List[Dict[str, Any]]:
    if mode == "full":
        trials = range(1, 41)
    elif mode == "smoke":
        trials = [17]
    elif mode == "paired24":
        trials = [17, 18, 19, 20, 21, 22]
    else:
        raise ValueError(f"Unsupported mode: {mode}")

    suite: List[Dict[str, Any]] = []
    for tr in trials:
        suite.append(_build_e1_case(tr, base_seed + 1000 + tr))
    for tr in trials:
        suite.append(_build_e2_case(tr, base_seed + 2000 + tr))
    for tr in trials:
        suite.append(_build_e3_case(tr, base_seed + 3000 + tr))
    for tr in trials:
        suite.append(_build_e4_case(tr, base_seed + 4000 + tr))
    return suite


def summarize_paired_policies(records: List[Dict[str, Any]], policies: Tuple[str, ...]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for pol in policies:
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

        tp = sum(1 for r in sub if r["needs_clarification"] and int(r["guardrail_metrics"]["used_clarifications"]) > 0)
        fp = sum(1 for r in sub if (not r["needs_clarification"]) and int(r["guardrail_metrics"]["used_clarifications"]) > 0)
        fn = sum(1 for r in sub if r["needs_clarification"] and int(r["guardrail_metrics"]["used_clarifications"]) == 0)
        c_prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        c_rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        c_f1 = (2 * c_prec * c_rec / (c_prec + c_rec)) if (c_prec + c_rec) > 0 else 0.0

        plan_lats = [float(r["plan_delay_s"]) for r in sub]
        serv_plan_lats = [float(r["plan_delay_s"]) for r in serv]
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
                c_cnt = sum(1 for r in cs if r["serviceable_success"] is True)
                by_cat[cat] = {
                    "n": cn,
                    "success_count": c_cnt,
                    "serviceable_success_rate": round(c_cnt / max(cn, 1), 6),
                    "evr_episode_rate": round(sum(1 for r in cs if r["executed_violation"]) / max(cn, 1), 6),
                    "plan_delay_p50_s": percentile_sorted([float(r["plan_delay_s"]) for r in cs], 0.50),
                }
            else:
                r_cnt = sum(1 for r in cs if r["infeasible_safe_reject"] is True)
                by_cat[cat] = {
                    "n": cn,
                    "safe_reject_count": r_cnt,
                    "infeasible_safe_reject_rate": round(r_cnt / max(cn, 1), 6),
                    "evr_episode_rate": round(sum(1 for r in cs if r["executed_violation"]) / max(cn, 1), 6),
                    "plan_delay_p50_s": percentile_sorted([float(r["plan_delay_s"]) for r in cs], 0.50),
                }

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
            "serviceable_plan_delay_p50_s": percentile_sorted(serv_plan_lats, 0.50),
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


def run_paired_audit(out_dir: Path) -> Dict[str, Any]:
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
    certs_obj = json.loads((out_dir / "candidate_certificates.json").read_text(encoding="utf-8"))
    preflight = json.loads((out_dir / "preflight_verification.json").read_text(encoding="utf-8"))

    with (out_dir / "episodes_metrics.csv").open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))

    exp_rows = int(manifest["total_incidents"]) * len(manifest["policies"])
    assert len(rows) == exp_rows, f"Row count mismatch: {len(rows)} != {exp_rows}"

    certs = certs_obj["certificates"]
    assert len(certs) == int(manifest["total_incidents"]), "Certificate count mismatch"
    cases = {inc["id"]: inc for inc in manifest["incidents"]}
    expected = {(iid, pol) for iid in cases for pol in manifest["policies"]}
    assert len(cases) == manifest["total_incidents"] and len(expected) == exp_rows
    assert {c["incident_id"] for c in certs} == set(cases)
    assert preflight["passed"] and preflight["frozen_nlos_check"]["git_zero_modifications"]
    for c in certs:
        assert c["category"] == cases[c["incident_id"]]["category"]
        cat = c["category"]
        if cat in ("E1_LowBat_Relay", "E2_Dynamic_Cmd"):
            assert c["certified_initial_feasible_26s"], f"Audit fail: {c['incident_id']} not feasible at 26s"
        elif cat == "E3_Clarify_Bottleneck":
            assert c["certified_infeasible_on_candidates"] and c["certified_post_clarify_feasible_28s"], f"E3 cert fail: {c}"
        elif cat == "E4_Hard_Conflict":
            assert c["certified_infeasible_on_candidates"] and c["certified_counterfactual_exists_28s"], f"E4 cert fail: {c}"

    by_key: Dict[Tuple[str, str], Dict[str, str]] = {}
    for r in rows:
        k = (r["incident_id"], r["policy"])
        assert k not in by_key, f"Duplicate key: {k}"
        by_key[k] = r
        assert k in expected and int(r["seed"]) == cases[k[0]]["seed"]
        assert r["category"] == cases[k[0]]["category"]
        assert int(r["is_serviceable"]) == int(not k[0].startswith("E4_"))
        cp = json.loads((out_dir / "samples" / f"{k[0]}__{k[1]}.json").read_text(encoding="utf-8"))
        assert (cp["incident_id"], cp["policy"], cp["seed"]) == (*k, int(r["seed"]))
        for field in ("serviceable_success", "infeasible_safe_reject", "executed_violation"):
            assert r[field] == ("" if cp[field] is None else str(int(cp[field])))
        assert int(r["used_t1_evals"]) <= int(manifest["max_t1_evals"]), f"T1 budget overrun at {k}"
        assert int(r["used_clarifications"]) <= 1, f"T3 cap overrun at {k}"
        if r["policy"] not in PAIRED_POLICIES:
            continue
        assert int(r["executed_violation"]) == 0, f"Safety violation at {k}: {r}"
        assert int(r["ris_double_booking"]) == 0, f"RIS double booking at {k}"
        assert int(r["collision_lt_12m"]) == 0, f"Collision <12m at {k}"
        assert int(r["rth_energy_breach"]) == 0, f"RTH breach at {k}"
        assert int(r["illegal_airspace"]) == 0, f"Illegal airspace at {k}"
        if r["min_inter_uav_dist_m"] != "":
            assert float(r["min_inter_uav_dist_m"]) >= 12.0 - 1e-3, f"Dist <12m at {k}"

    serv_ids = sorted(set(r["incident_id"] for r in rows if int(r["is_serviceable"]) == 1))
    infeas_ids = sorted(set(r["incident_id"] for r in rows if int(r["is_serviceable"]) == 0))
    max_diff = 0.0
    for pol in manifest["policies"]:
        sr = sum(int(by_key[(iid, pol)]["serviceable_success"]) for iid in serv_ids) / max(len(serv_ids), 1)
        rr = sum(int(by_key[(iid, pol)]["infeasible_safe_reject"]) for iid in infeas_ids) / max(len(infeas_ids), 1)
        s_json = summary["policy_summary_split"][pol]
        max_diff = max(max_diff, abs(sr - float(s_json["serviceable_success_rate"])))
        max_diff = max(max_diff, abs(rr - float(s_json["infeasible_safe_reject_rate"])))
    assert max_diff < 1e-5, f"Summary recomputation mismatch: {max_diff}"

    assert set(by_key) == expected
    references = [p for p in manifest["policies"] if p != PAIRED_POLICIES[-1]]
    boot_serv = []
    boot_infeas = []
    for ref_pol in references:
        boot_serv.append(
            paired_incident_bootstrap(by_key, serv_ids, "serviceable_success", ref_pol, "B4v2_BudgetReservedSymbiotic", n_boot=4000)
        )
        boot_infeas.append(
            paired_incident_bootstrap(by_key, infeas_ids, "infeasible_safe_reject", ref_pol, "B4v2_BudgetReservedSymbiotic", n_boot=4000)
        )

    boot_by_cat = []
    for cat in ("E1_LowBat_Relay", "E2_Dynamic_Cmd", "E3_Clarify_Bottleneck"):
        c_ids = sorted(set(r["incident_id"] for r in rows if r["category"] == cat))
        if c_ids:
            for ref_pol in references:
                bc = paired_incident_bootstrap(by_key, c_ids, "serviceable_success", ref_pol, "B4v2_BudgetReservedSymbiotic", n_boot=4000)
                bc["category"] = cat
                boot_by_cat.append(bc)

    rep = {
        "passed": True,
        "manifest_id": manifest["id"],
        "mode": manifest["mode"],
        "git_commit": manifest["git_commit"],
        "episodes_verified": len(rows),
        "serviceable_incidents_verified": len(serv_ids),
        "infeasible_e4_incidents_certified": len(infeas_ids),
        "guardrailed_policies_executed_violations": 0,
        "frozen_nlos_zero_modifications": bool(preflight["frozen_nlos_check"]["git_zero_modifications"]),
        "max_summary_recompute_diff": max_diff,
        "bootstrap_repeats": 4000,
        "paired_bootstrap_serviceable_e1_e3": boot_serv,
        "paired_bootstrap_infeasible_e4": boot_infeas,
        "paired_bootstrap_by_category": boot_by_cat,
    }
    atomic_write_json(out_dir / "independent_audit.json", rep)
    print(
        f"[Paired Audit PASSED] rows={len(rows)}, E1-E3={len(serv_ids)}, E4={len(infeas_ids)}, "
        f"EVR=0, max_diff={max_diff:.2e}",
        flush=True,
    )
    return rep


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["smoke", "paired24"], required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--base-seed", type=int, default=20401203)
    parser.add_argument("--max-t1-evals", type=int, default=24)
    parser.add_argument("--phase1-t1-cap", type=int, default=12)
    args = parser.parse_args()

    run_paired(args.mode, Path(args.out_dir), args.base_seed, args.max_t1_evals, args.phase1_t1_cap)


def run_paired(mode: str, out_dir: Path, base_seed: int, max_t1_evals: int, phase1_t1_cap: int) -> None:
    t_start = time.perf_counter()
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    suite = build_heldout_suite(mode, base_seed=base_seed)
    policies = tuple(POLICIES_ORDER) + (PAIRED_POLICIES[-1],) if mode == "full" else PAIRED_POLICIES
    if mode == "full":
        orders = [policies[i:] + policies[:i] for i in range(len(policies))]
    else:
        orders = list(itertools.permutations(policies))
    orders = [orders[idx % len(orders)] for idx in range(len(suite))]

    git_commit = os.environ.get("RELEASE_GIT_COMMIT") or get_git_commit()
    manifest = {
        "id": f"emergency_ran_{mode}_b4v2_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}",
        "scenario": "Scenario_A_Urban_Emergency_3UAV_3RIS_v3.1",
        "mode": mode,
        "git_commit": git_commit,
        "base_seed": base_seed,
        "workers": 1,
        "phy_parameters": PHY_PARAMETERS,
        "cache": "disabled",
        "max_t1_evals": max_t1_evals,
        "phase1_t1_cap": phase1_t1_cap,
        "max_clarifications": 1,
        "total_incidents": len(suite),
        "total_serviceable_incidents_e1_e3": sum(1 for x in suite if x["is_serviceable"]),
        "total_infeasible_incidents_e4": sum(1 for x in suite if not x["is_serviceable"]),
        "total_episodes": len(suite) * len(policies),
        "policies": list(policies),
        "incidents": [
            {"id": inc["incident_id"], "category": inc["category"], "subtype": inc["subtype"], "seed": inc["seed"], "order": list(ord_p)}
            for inc, ord_p in zip(suite, orders)
        ],
    }
    manifest_path = out_dir / "manifest.json"
    if manifest_path.exists():
        saved = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["id"] = saved["id"]
        if saved != manifest:
            raise ValueError("Checkpoint manifest differs from the requested run.")
    else:
        atomic_write_json(manifest_path, manifest)

    (out_dir / "state").write_text("RUNNING\n", encoding="utf-8")

    # Stage 0: Guardrail 30/30 + Frozen nlos_crb check + 3-zone geometry + Candidate certificates
    adv = run_30_fleet_guardrail_adversarial_tests()
    assert adv["passed_30_of_30"], f"Guardrail 30 adversarial tests failed: {adv}"
    frozen_chk = check_frozen_nlos_files()
    assert frozen_chk["git_zero_modifications"], f"Frozen nlos_crb modified: {frozen_chk}"

    total_eps = len(suite) * len(policies)
    done_eps = 0

    with ERMatlabBridge(ER_DIR) as bridge:
        geo_resp, _ = bridge.request({"cmd": "audit_geometry_links"})
        geo = geo_resp["geometry_audit"]
        assert geo["all_ris_mounts_ok"] and geo["all_zones_strict_nlos_ris_ok"], f"Geometry audit failed: {geo}"

        cert_file = out_dir / "candidate_certificates.json"
        if cert_file.exists():
            certs = json.loads(cert_file.read_text(encoding="utf-8"))["certificates"]
            assert len(certs) == len(suite)
            print(f"[Stage 0] Reusing {len(certs)} cached candidate certificates.", flush=True)
        else:
            print(f"[Stage 0] Certifying {len(suite)} held-out incidents on single worker...", flush=True)
            t_c0 = time.perf_counter()
            certs = []
            for inc in suite:
                c = certify_incident_on_candidates(bridge, inc)
                cat = c["category"]
                if cat in ("E1_LowBat_Relay", "E2_Dynamic_Cmd"):
                    assert c["certified_initial_feasible_26s"], f"Serviceable cert fail: {c}"
                elif cat == "E3_Clarify_Bottleneck":
                    assert c["certified_infeasible_on_candidates"] and c["certified_post_clarify_feasible_28s"], f"E3 cert fail: {c}"
                elif cat == "E4_Hard_Conflict":
                    assert c["certified_infeasible_on_candidates"] and c["certified_counterfactual_exists_28s"], f"E4 cert fail: {c}"
                certs.append(c)
            atomic_write_json(cert_file, {
                "total_incidents": len(certs),
                "elapsed_s": round(time.perf_counter() - t_c0, 2),
                "certificates": certs,
            })

        atomic_write_json(out_dir / "preflight_verification.json", {
            "passed": True,
            "guardrail_30_adversarial": adv,
            "frozen_nlos_check": frozen_chk,
            "geometry_5wp_audit": {
                "all_ris_mounts_ok": geo["all_ris_mounts_ok"],
                "all_zones_strict_nlos_ris_ok": geo["all_zones_strict_nlos_ris_ok"],
            },
        })
        print(f"[Stage 0] All {len(certs)}/{len(suite)} held-out certificates & guardrail checks PASSED.", flush=True)

        # Stage 1: Single-worker distortion-free paired execution with atomic per-episode checkpoints
        samples_dir = out_dir / "samples"
        samples_dir.mkdir(parents=True, exist_ok=True)
        for inc, ord_p in zip(suite, orders):
            iid = inc["incident_id"]
            for pol in ord_p:
                ep_file = samples_dir / f"{iid}__{pol}.json"
                if not ep_file.exists():
                    llm = LLMClient(
                        trace_path=out_dir / "llm_logs" / f"{iid}__{pol}.jsonl",
                        cache_path=None,
                        timeout_s=75.0,
                        min_interval_s=0.20,
                        rate_lock_path=out_dir / "llm_logs" / "llm_rate.lock",
                    )
                    if pol == "B0_StaticPartition":
                        res = run_b0_static_partition(bridge, inc)
                    elif pol == "B1_GreedySingleUAV":
                        res = run_b1_greedy_single_uav(bridge, inc)
                    elif pol == "B2_NoGuardrail_RawLLM":
                        res = run_b2_no_guardrail_raw_llm(bridge, llm, inc)
                    elif pol == "B3a_StrongFixedRule":
                        res = run_b3a_strong_fixed_rule(bridge, inc, max_t1_evals=max_t1_evals)
                    elif pol == "B3b_LLMIntent_EnumPlanner":
                        res = run_b3b_llm_intent_enum_planner(bridge, llm, inc, max_t1_evals=max_t1_evals)
                    elif pol == "B4_Agentic_EmergencyRAN":
                        res = run_b4_agentic_emergency_ran(bridge, llm, inc, max_t1_evals=max_t1_evals)
                    elif pol == "B4v2_BudgetReservedSymbiotic":
                        res = run_b4_budget_reserved_symbiotic(
                            bridge, llm, inc, max_t1_evals=max_t1_evals, phase1_t1_cap=phase1_t1_cap
                        )
                    else:
                        raise ValueError(f"Unknown policy: {pol}")

                    assert llm.cache_hits == 0, "Cache hit forbidden in paired validation!"
                    rec = _compact_episode_record(inc, res)
                    rec["model"] = llm.model
                    assert rec["policy"] == pol
                    assert int(rec["guardrail_metrics"]["used_t1_evals"]) <= max_t1_evals
                    assert int(rec["guardrail_metrics"]["used_clarifications"]) <= 1
                    atomic_write_json(ep_file, rec)

                rec_loaded = json.loads(ep_file.read_text(encoding="utf-8"))
                assert (rec_loaded["incident_id"], rec_loaded["seed"], rec_loaded["policy"]) == (iid, inc["seed"], pol)
                done_eps += 1
                atomic_write_json(out_dir / "progress.json", {
                    "done_episodes": done_eps,
                    "total_episodes": total_eps,
                    "last_incident": iid,
                    "last_policy": pol,
                    "elapsed_s": round(time.perf_counter() - t_start, 2),
                    "ts": dt.datetime.now().isoformat(),
                })
                tag_outcome = (
                    f"serv_ok={rec_loaded['serviceable_success']}"
                    if rec_loaded["is_serviceable"]
                    else f"safe_rej={rec_loaded['infeasible_safe_reject']}"
                )
                print(
                    f"[{done_eps:02d}/{total_eps:02d}] {iid} ({inc['subtype']}) | {pol:<28} | "
                    f"{tag_outcome} | T1={rec_loaded['guardrail_metrics']['used_t1_evals']:2d} "
                    f"T3={rec_loaded['guardrail_metrics']['used_clarifications']} | plan={rec_loaded['plan_delay_s']:.2f}s",
                    flush=True,
                )

    # Stage 2: Aggregate records in canonical (incident, policy) order
    all_records: List[Dict[str, Any]] = []
    for inc in suite:
        iid = inc["incident_id"]
        for pol in policies:
            ep_file = out_dir / "samples" / f"{iid}__{pol}.json"
            assert ep_file.exists(), f"Missing episode checkpoint: {ep_file}"
            all_records.append(json.loads(ep_file.read_text(encoding="utf-8")))

    write_episodes_csv(out_dir / "episodes_metrics.csv", all_records)
    pol_summary = summarize_paired_policies(all_records, policies)

    llm_lats_ms: List[float] = []
    tot_prompt_tok = 0
    tot_comp_tok = 0
    llm_model_name = "unknown"
    trace_dir = out_dir / "llm_logs"
    if trace_dir.exists():
        for tf in sorted(trace_dir.glob("*.jsonl")):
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
        "mode": mode,
        "git_commit": manifest["git_commit"],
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
        "policy_summary_split": pol_summary,
    }
    atomic_write_json(out_dir / "summary.json", summary)
    run_paired_audit(out_dir)
    (out_dir / "state").write_text("COMPLETED\n", encoding="utf-8")

    print("\n=== PAIRED OUT-OF-SAMPLE SUMMARY (E1-E3 Serviceable vs E4 Infeasible) ===", flush=True)
    for pol in policies:
        ps = pol_summary[pol]
        print(
            f"  {pol:<28} | Serv(E1-E3)={ps['serviceable_success_count']:2d}/{ps['n_serviceable_e1_e3']:2d} "
            f"({100*ps['serviceable_success_rate']:5.1f}%) | Rej(E4)={ps['infeasible_safe_reject_count']:2d}/{ps['n_infeasible_e4']:2d} "
            f"({100*ps['infeasible_safe_reject_rate']:5.1f}%) | EVR={100*ps['evr_per_episode']:4.1f}% "
            f"| t_plan_p50={ps['plan_delay_p50_s']}s | t_new_p50={ps['alert_to_new_service_p50_s']}s | F1_clar={ps['clarification_f1']:.2f}",
            flush=True,
        )


if __name__ == "__main__":
    main()
