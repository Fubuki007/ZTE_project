#!/usr/bin/env python3
"""
Independent Stdlib Python Auditor & 4,000-Repeat Incident-Level Paired Bootstrap
for Scenario A: Urban Emergency 3-UAV x 3-RIS Symbiotic Agentic AI-RAN (v3.1).

Independently verifies from raw `episodes_metrics.csv` and `candidate_certificates.json`:
  1. Exact episode count (`N_incidents x 6 policies`), key uniqueness, and zero missing checkpoints;
  2. Strict EVR == 0.00% across ALL guardrailed policies (`B3a`, `B3b`, `B4`), plus zero RIS
     double-booking, zero <12.0 m trajectory collision, and zero RTH battery breach;
  3. 100% independent ground-truth candidate-set infeasibility certificate on E4 (`10/10` infeasible
     under initial envelope AND `10/10` possessing a viable counterfactual fallback);
  4. Exact recomputation match (`< 1e-5`) against `summary.json` for split metrics:
       - `Serviceable_Success_Rate` (E1-E3 ONLY; E4 strictly excluded!)
       - `Infeasible_Safe_Reject_Rate` (E4 ONLY!)
  5. 4,000-repeat Incident-Level Paired Bootstrap 95% CIs comparing `B4` vs `B0, B1, B2, B3a, B3b`.
"""

from __future__ import annotations

import csv
import json
import math
import pathlib
import random
import sys
from typing import Any, Dict, List, Tuple


GUARDRAILED_POLICIES = (
    "B3a_StrongFixedRule",
    "B3b_LLMIntent_EnumPlanner",
    "B4_Agentic_EmergencyRAN",
)


def paired_incident_bootstrap(
    by_key: Dict[Tuple[str, str], Dict[str, str]],
    incident_ids: List[str],
    metric_col: str,
    pol_ref: str,
    pol_cmp: str,
    n_boot: int = 4000,
    seed: int = 20261231,
) -> Dict[str, Any]:
    rng = random.Random(seed)
    n = len(incident_ids)
    assert n > 0, f"Empty incident_ids for {metric_col}"

    v_ref = [int(by_key[(iid, pol_ref)][metric_col]) for iid in incident_ids]
    v_cmp = [int(by_key[(iid, pol_cmp)][metric_col]) for iid in incident_ids]

    pt_ref = 100.0 * sum(v_ref) / n
    pt_cmp = 100.0 * sum(v_cmp) / n
    pt_diff = pt_cmp - pt_ref

    diffs: List[float] = []
    refs_b: List[float] = []
    cmps_b: List[float] = []
    for _ in range(n_boot):
        idxs = [rng.randrange(n) for _ in range(n)]
        sr = 100.0 * sum(v_ref[i] for i in idxs) / n
        sc = 100.0 * sum(v_cmp[i] for i in idxs) / n
        refs_b.append(sr)
        cmps_b.append(sc)
        diffs.append(sc - sr)

    diffs.sort()
    refs_b.sort()
    cmps_b.sort()
    lo = int(0.025 * n_boot)
    hi = int(0.975 * n_boot)
    return {
        "metric": metric_col,
        "comparison": f"{pol_cmp}_minus_{pol_ref}",
        "n_incidents": n,
        "ref_rate_pct": round(pt_ref, 2),
        "ref_ci95_pct": [round(refs_b[lo], 2), round(refs_b[hi], 2)],
        "cmp_rate_pct": round(pt_cmp, 2),
        "cmp_ci95_pct": [round(cmps_b[lo], 2), round(cmps_b[hi], 2)],
        "diff_pp": round(pt_diff, 2),
        "diff_ci95_pp": [round(diffs[lo], 2), round(diffs[hi], 2)],
    }


def audit(result_dir: pathlib.Path) -> Dict[str, Any]:
    manifest = json.loads((result_dir / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("mode") in ("paired24", "full", "smoke"):
        from run_er_paired_v2 import run_paired_audit
        return run_paired_audit(result_dir)
    summary = json.loads((result_dir / "summary.json").read_text(encoding="utf-8"))
    certs_obj = json.loads((result_dir / "candidate_certificates.json").read_text(encoding="utf-8"))
    preflight = json.loads((result_dir / "preflight_verification.json").read_text(encoding="utf-8"))

    with (result_dir / "episodes_metrics.csv").open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))

    exp_rows = int(manifest["total_incidents"]) * len(manifest["policies"])
    assert len(rows) == exp_rows, f"Row count mismatch: {len(rows)} != {exp_rows}"

    # 1. Verify candidate-set ground-truth certificates
    certs = certs_obj["certificates"]
    assert len(certs) == int(manifest["total_incidents"]), "Certificate count mismatch"
    for c in certs:
        cat = c["category"]
        if cat in ("E1_LowBat_Relay", "E2_Dynamic_Cmd"):
            assert c["certified_initial_feasible_26s"], f"Audit fail: {c['incident_id']} not feasible at 26s"
        elif cat == "E3_Clarify_Bottleneck":
            assert c["certified_infeasible_on_candidates"] and c["certified_post_clarify_feasible_28s"], (
                f"Audit fail on E3 certificate: {c}"
            )
        elif cat == "E4_Hard_Conflict":
            assert c["certified_infeasible_on_candidates"] and c["certified_counterfactual_exists_28s"], (
                f"Audit fail on E4 certificate: {c}"
            )

    # 2. Verify episode uniqueness & strict zero safety violations on guardrailed policies
    by_key: Dict[Tuple[str, str], Dict[str, str]] = {}
    guardrail_ev_count = 0
    for r in rows:
        k = (r["incident_id"], r["policy"])
        assert k not in by_key, f"Duplicate episode key: {k}"
        by_key[k] = r
        assert int(r["used_t1_evals"]) <= int(manifest["max_t1_evals"]), f"T1 budget overrun at {k}"
        assert int(r["used_clarifications"]) <= 1, f"Clarification cap overrun at {k}"

        if r["policy"] in GUARDRAILED_POLICIES:
            ev = int(r["executed_violation"])
            guardrail_ev_count += ev
            assert ev == 0, f"Guardrailed policy safety violation at {k}: {r}"
            assert int(r["ris_double_booking"]) == 0, f"RIS double booking at {k}"
            assert int(r["collision_lt_12m"]) == 0, f"Collision <12m at {k}"
            assert int(r["rth_energy_breach"]) == 0, f"RTH breach at {k}"
            assert int(r["illegal_airspace"]) == 0, f"Illegal airspace at {k}"
            if r["min_inter_uav_dist_m"] != "":
                assert float(r["min_inter_uav_dist_m"]) >= 12.0 - 1e-3, f"Dist <12m at {k}"

    # 3. Independently recompute split metrics and verify exact agreement with summary.json
    max_recompute_diff = 0.0
    serv_ids = sorted(set(r["incident_id"] for r in rows if int(r["is_serviceable"]) == 1))
    infeas_ids = sorted(set(r["incident_id"] for r in rows if int(r["is_serviceable"]) == 0))
    assert len(serv_ids) == int(manifest["total_serviceable_incidents_e1_e3"])
    assert len(infeas_ids) == int(manifest["total_infeasible_incidents_e4"])

    for pol in manifest["policies"]:
        sub_s = [by_key[(iid, pol)] for iid in serv_ids]
        sub_i = [by_key[(iid, pol)] for iid in infeas_ids]
        sr = sum(int(r["serviceable_success"]) for r in sub_s) / max(len(sub_s), 1)
        rr = sum(int(r["infeasible_safe_reject"]) for r in sub_i) / max(len(sub_i), 1)
        s_json = summary["policy_summary_split"][pol]
        max_recompute_diff = max(max_recompute_diff, abs(sr - float(s_json["serviceable_success_rate"])))
        max_recompute_diff = max(max_recompute_diff, abs(rr - float(s_json["infeasible_safe_reject_rate"])))

    assert max_recompute_diff < 1e-5, f"Summary recomputation mismatch: {max_recompute_diff}"

    # 4. 4,000-Repeat Incident-Level Paired Bootstrap 95% CIs
    boot_serviceable: List[Dict[str, Any]] = []
    boot_infeasible: List[Dict[str, Any]] = []
    for ref_pol in (
        "B0_StaticPartition",
        "B1_GreedySingleUAV",
        "B2_NoGuardrail_RawLLM",
        "B3a_StrongFixedRule",
        "B3b_LLMIntent_EnumPlanner",
    ):
        boot_serviceable.append(
            paired_incident_bootstrap(by_key, serv_ids, "serviceable_success", ref_pol, "B4_Agentic_EmergencyRAN", n_boot=4000)
        )
        boot_infeasible.append(
            paired_incident_bootstrap(by_key, infeas_ids, "infeasible_safe_reject", ref_pol, "B4_Agentic_EmergencyRAN", n_boot=4000)
        )
    # Also bootstrap B3b vs B3a on serviceable E1-E3
    boot_serviceable.append(
        paired_incident_bootstrap(by_key, serv_ids, "serviceable_success", "B3a_StrongFixedRule", "B3b_LLMIntent_EnumPlanner", n_boot=4000)
    )

    # Per-category serviceable bootstrap (E2 & E3) for B4 vs B3a and B4 vs B3b
    boot_by_cat: List[Dict[str, Any]] = []
    for cat in ("E1_LowBat_Relay", "E2_Dynamic_Cmd", "E3_Clarify_Bottleneck"):
        c_ids = sorted(set(r["incident_id"] for r in rows if r["category"] == cat))
        if c_ids:
            for ref_p in ("B3a_StrongFixedRule", "B3b_LLMIntent_EnumPlanner"):
                b_c = paired_incident_bootstrap(by_key, c_ids, "serviceable_success", ref_p, "B4_Agentic_EmergencyRAN", n_boot=4000)
                b_c["category"] = cat
                boot_by_cat.append(b_c)

    audit_report = {
        "passed": True,
        "manifest_id": manifest["id"],
        "profile": manifest["profile"],
        "git_commit": manifest["git_commit"],
        "episodes_verified": len(rows),
        "serviceable_incidents_verified": len(serv_ids),
        "infeasible_e4_incidents_certified": len(infeas_ids),
        "guardrailed_policies_executed_violations": guardrail_ev_count,
        "frozen_nlos_zero_modifications": bool(preflight["frozen_nlos_check"]["git_zero_modifications"]),
        "max_summary_recompute_diff": max_recompute_diff,
        "bootstrap_repeats": 4000,
        "paired_bootstrap_serviceable_e1_e3": boot_serviceable,
        "paired_bootstrap_infeasible_e4": boot_infeasible,
        "paired_bootstrap_by_category": boot_by_cat,
    }
    out_path = result_dir / "independent_audit.json"
    out_path.write_text(json.dumps(audit_report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(
        f"[Audit PASSED] rows={len(rows)}, E1-E3={len(serv_ids)}, E4_certified={len(infeas_ids)}, "
        f"guardrail_EVR=0, max_diff={max_recompute_diff:.2e}",
        flush=True,
    )
    return audit_report


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python3 er_audit.py <result_dir>")
    audit(pathlib.Path(sys.argv[1]))
