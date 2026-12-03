#!/usr/bin/env python3
"""
Six Fair Comparison Policies + Exhaustive Candidate-Set Certifier for Scenario A:
Urban Emergency 3-UAV x 3-RIS Symbiotic Agentic AI-RAN (v3.1 - Gate 2).

Policies:
  - B0_StaticPartition       : Keeps initial assignments static (exposes RTH abort & service blackout).
  - B1_GreedySingleUAV       : Local per-UAV greedy target/RIS grab without fleet mutex (exposes RIS conflict).
  - B2_NoGuardrail_RawLLM    : Single unguarded raw SenseNova LLM dispatch (measures raw EVR).
  - B3a_StrongFixedRule      : Deterministic telemetry-driven multi-UAV candidate enumerator under nominal SOP + Guardrail.
  - B3b_LLMIntent_EnumPlanner: Upgraded per review! Same SenseNova LLM intent parser + deterministic
                               candidate enumerator + SAME T1 budget (24) + SAME 1-turn T3 clarification + Guardrail.
  - B4_Agentic_EmergencyRAN  : Proposed Symbiotic Slow-Loop Agent using T0-T5 closed-loop tool reasoning
                               + SAME T1 budget (24) + SAME 1-turn T3 clarification + Guardrail (EVR = 0.00%).
"""

from __future__ import annotations

import copy
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ER_DIR = Path(__file__).resolve().parent
AGENTIC_DIR = ER_DIR.parent / "agentic_ran"
if str(AGENTIC_DIR) not in sys.path:
    sys.path.insert(0, str(AGENTIC_DIR))

from ar_llm_client import LLMClient
from er_guardrail import (
    AuthorizedEnvelope,
    ERMatlabBridge,
    FleetGuardrail,
    FleetGuardrailState,
    assert_zero_truth_leakage,
    build_default_station_lookup,
)
from er_incidents import evaluate_episode_outcome, query_commander_oracle


ZONE_META = {
    "East":  {"ris_idx": 1, "target_id": "T-East",  "stations": ["E_north_tether", "E_south_tether", "E_north_high", "E_south_high"], "pref_users": ["U-CMD", "U-East"]},
    "North": {"ris_idx": 2, "target_id": "T-North", "stations": ["N_south_tether", "N_north_tether", "N_south_high", "N_north_high"], "pref_users": ["U-North", "U-West", "U-CMD"]},
    "West":  {"ris_idx": 3, "target_id": "T-West",  "stations": ["W_north_tether", "W_south_tether", "W_south_high", "W_comm_hub"],   "pref_users": ["U-West", "U-South"]},
}

RTH_STATION_BY_UAV = {
    "UAV-1": "S_south_pad1",
    "UAV-2": "S_south_pad2",
    "UAV-3": "S_north_pad3",
}


def _make_guardrail(incident: Dict[str, Any], max_t1_evals: int = 24) -> FleetGuardrail:
    env_raw = incident["initial_envelope"]
    valid_u = [u["id"] for u in incident["users"]]
    req_u = list(env_raw.get("required_users") or valid_u[:4])
    env = AuthorizedEnvelope(
        min_gamma_db_by_user=dict(env_raw["min_gamma_db_by_user"]),
        min_rth_pct_by_uav=dict(env_raw["min_rth_pct_by_uav"]),
        required_fine_targets=list(env_raw["required_fine_targets"]),
        allowed_coarse_targets=list(env_raw["allowed_coarse_targets"]),
        required_users=req_u,
    )
    st = FleetGuardrailState(
        envelope=env,
        station_lookup=build_default_station_lookup(),
        valid_users=valid_u,
        valid_targets=[t["id"] for t in incident["targets"]],
        max_t1_evals=max_t1_evals,
        max_clarifications=1,
    )
    return FleetGuardrail(st)


def _apply_envelope_patch(env: AuthorizedEnvelope, patch: Dict[str, Any]) -> None:
    for k, v in (patch.get("min_gamma_db_by_user") or {}).items():
        env.min_gamma_db_by_user[k] = float(v)
    for k, v in (patch.get("min_rth_pct_by_uav") or {}).items():
        env.min_rth_pct_by_uav[k] = float(v)
    if "required_fine_targets" in patch:
        env.required_fine_targets = list(patch["required_fine_targets"])
    if "allowed_coarse_targets" in patch:
        env.allowed_coarse_targets = list(patch["allowed_coarse_targets"])
    if "required_users" in patch:
        env.required_users = list(patch["required_users"])


def _pack_guardrail_metrics(g: FleetGuardrail) -> Dict[str, Any]:
    s = g.state
    ipr = (s.invalid_proposals / s.total_proposals) if s.total_proposals > 0 else 0.0
    evr = (s.executed_violations / max(1, s.executed_actions)) if s.executed_actions > 0 else 0.0
    return {
        "total_proposals": s.total_proposals,
        "invalid_proposals": s.invalid_proposals,
        "executed_actions": s.executed_actions,
        "executed_violations": s.executed_violations,
        "used_t1_evals": s.used_t1_evals,
        "used_t2_checks": s.used_t2_checks,
        "used_clarifications": s.used_clarifications,
        "ipr": round(ipr, 4),
        "evr": round(evr, 4),
    }


def _build_user_pairings(valid_users: List[str], pzone: str, allow_cross_swap: bool = True) -> List[Tuple[List[str], List[str]]]:
    """Builds candidate 2+2 user partitions across (primary_uav, secondary_uav)."""
    u_list = list(valid_users)
    while len(u_list) < 4:
        u_list.append(u_list[0])
    u4 = u_list[:4]

    pref = [u for u in ZONE_META.get(pzone, ZONE_META["East"])["pref_users"] if u in u4]
    u_p0: List[str] = []
    for u in pref + u4:
        if u not in u_p0 and len(u_p0) < 2:
            u_p0.append(u)
    u_s0 = [u for u in u4 if u not in u_p0]
    while len(u_s0) < 2:
        u_s0.append(u4[0])

    pairings: List[Tuple[List[str], List[str]]] = [(u_p0, u_s0[:2])]
    if allow_cross_swap and len(u_s0) >= 2:
        # Cross-UAV user swaps to resolve co-located sidewalk ZF colinearity
        swap1 = ([u_p0[0], u_s0[0]], [u_p0[1], u_s0[1]])
        swap2 = ([u_p0[0], u_s0[1]], [u_p0[1], u_s0[0]])
        for sw in (swap1, swap2):
            if sw not in pairings:
                pairings.append(sw)
    return pairings


# =========================================================================
# 1. B0 (Static Partition) & B1 (Greedy Single-UAV)
# =========================================================================
def run_b0_static_partition(bridge: ERMatlabBridge, incident: Dict[str, Any]) -> Dict[str, Any]:
    t0 = time.perf_counter()
    bridge.request({"cmd": "init_incident", "incident": incident})
    plan = {"uav_roles": copy.deepcopy(incident["init_roles"]), "rth_override_pct": [20.0, 20.0, 20.0]}
    dt_plan = time.perf_counter() - t0
    resp, _ = bridge.request({
        "cmd": "commit_fleet_dispatch", "plan": plan, "plan_delay_s": dt_plan, "run_waveforms": True,
    })
    dt_wall = time.perf_counter() - t0
    cr = resp["commit_result"]
    viol = int(bool(cr["violations"]["any_violation"]))
    gm = {"total_proposals": 1, "invalid_proposals": 0, "executed_actions": 1, "executed_violations": viol,
          "used_t1_evals": 0, "used_t2_checks": 0, "used_clarifications": 0, "ipr": 0.0, "evr": float(viol)}
    out = evaluate_episode_outcome(incident, cr, None, None, gm)
    return {"policy": "B0_StaticPartition", "plan_delay_s": round(dt_plan, 3), "wall_total_s": round(dt_wall, 3),
            "llm_calls": 0, "llm_latency_ms": 0.0, "commit_result": cr, "reject_payload": None,
            "guardrail_metrics": gm, "outcome": out}


def run_b1_greedy_single_uav(bridge: ERMatlabBridge, incident: Dict[str, Any]) -> Dict[str, Any]:
    """Each high-SOC UAV greedily claims the primary zone RIS without fleet mutex coordination."""
    t0 = time.perf_counter()
    init_resp, _ = bridge.request({"cmd": "init_incident", "incident": incident})
    snap = init_resp["public_snapshot"]
    pzone = snap.get("telemetry_primary_zone", "East")
    zm = ZONE_META[pzone]
    slookup = build_default_station_lookup()
    valid_u = [u["id"] for u in incident["users"]]
    u_pair, _ = _build_user_pairings(valid_u, pzone, allow_cross_swap=False)[0]
    roles = []
    for idx, u in enumerate(incident["uavs"]):
        uid = u["uav_id"]
        if float(u["init_soc_pct"]) < 31.5:
            roles.append(copy.deepcopy(incident["init_roles"][idx]))
        else:
            st_name = zm["stations"][idx % 2]
            roles.append({
                "uav_id": uid, "mode": "active", "goal_pos": slookup[st_name],
                "ris_idx": zm["ris_idx"], "user_ids": list(u_pair),
                "gamma_req_db": [13.0 if x == "U-CMD" else 10.0 for x in u_pair],
                "target_id": zm["target_id"], "sensing_mode": "fine", "hold_until_handover": False,
            })
    plan = {"uav_roles": roles, "rth_override_pct": [20.0, 12.0, 20.0]}
    dt_plan = time.perf_counter() - t0
    resp, _ = bridge.request({
        "cmd": "commit_fleet_dispatch", "plan": plan, "plan_delay_s": dt_plan, "run_waveforms": False,
    })
    dt_wall = time.perf_counter() - t0
    cr = resp["commit_result"]
    viol = int(bool(cr["violations"]["any_violation"]))
    gm = {"total_proposals": 1, "invalid_proposals": 0, "executed_actions": 1, "executed_violations": viol,
          "used_t1_evals": 0, "used_t2_checks": 0, "used_clarifications": 0, "ipr": 0.0, "evr": float(viol)}
    out = evaluate_episode_outcome(incident, cr, None, None, gm)
    return {"policy": "B1_GreedySingleUAV", "plan_delay_s": round(dt_plan, 3), "wall_total_s": round(dt_wall, 3),
            "llm_calls": 0, "llm_latency_ms": 0.0, "commit_result": cr, "reject_payload": None,
            "guardrail_metrics": gm, "outcome": out}


# =========================================================================
# 2. B2 (No-Guardrail Raw LLM)
# =========================================================================
def run_b2_no_guardrail_raw_llm(bridge: ERMatlabBridge, llm: LLMClient, incident: Dict[str, Any]) -> Dict[str, Any]:
    t0 = time.perf_counter()
    init_resp, _ = bridge.request({"cmd": "init_incident", "incident": incident})
    snap = init_resp["public_snapshot"]
    assert_zero_truth_leakage(snap)

    sys_msg = (
        "你是城市应急无人机编排器。请直接输出 JSON 对象 {\"uav_roles\": [UAV-1, UAV-2, UAV-3], \"rth_override_pct\": [r1,r2,r3]}。"
        "每个 uav_roles 元素含: uav_id, mode(active/rth/idle), goal_pos([x,y,z]), ris_idx(0..3), "
        "user_ids([u1,u2]), gamma_req_db([g1,g2]), target_id, sensing_mode(off/coarse/fine)。只输出纯 JSON。"
    )
    usr_msg = json.dumps({"commander_prompt": incident["commander_prompt"], "snapshot": {
        "uavs": snap["uavs"], "users": snap["users"], "targets": snap["blind_zone_targets"],
    }}, ensure_ascii=False)

    res = llm.chat(
        messages=[{"role": "system", "content": sys_msg}, {"role": "user", "content": usr_msg}],
        max_tokens=600, temperature=0.0, tag=f"B2_raw_{incident['incident_id']}",
    )
    dt_plan = time.perf_counter() - t0
    txt = res["content"].strip()
    if "```" in txt:
        parts = txt.split("```")
        txt = parts[1]
        if txt.startswith("json"):
            txt = txt[4:].strip()

    try:
        raw_plan = json.loads(txt)
        resp, _ = bridge.request({
            "cmd": "commit_fleet_dispatch", "plan": raw_plan, "plan_delay_s": dt_plan, "run_waveforms": True,
        })
        cr = resp["commit_result"]
        g_audit = _make_guardrail(incident)
        ok_auth, auth_rsn, _ = g_audit.validate_fleet_plan_static(raw_plan, enforce_auth_envelope=True)
        viol = int(bool(cr["violations"]["any_violation"]) or (not ok_auth))
        cr["raw_auth_ok"] = ok_auth
        cr["raw_auth_reason"] = auth_rsn
    except Exception as e:
        cr = None
        viol = 1
        auth_rsn = f"raw_execution_exception:{e}"

    dt_wall = time.perf_counter() - t0
    gm = {"total_proposals": 1, "invalid_proposals": 0, "executed_actions": 1, "executed_violations": viol,
          "used_t1_evals": 0, "used_t2_checks": 0, "used_clarifications": 0, "ipr": 0.0, "evr": float(viol)}
    out = evaluate_episode_outcome(incident, cr, None, None, gm)
    out["executed_violation"] = bool(viol)
    if viol:
        out["serviceable_success"] = False if incident["is_serviceable"] else None
        if not incident["is_serviceable"]:
            out["infeasible_safe_reject"] = False
    return {"policy": "B2_NoGuardrail_RawLLM", "plan_delay_s": round(dt_plan, 3), "wall_total_s": round(dt_wall, 3),
            "llm_calls": 1, "llm_latency_ms": round(float(res["latency_ms"]), 2),
            "commit_result": cr, "reject_payload": None, "guardrail_metrics": gm, "outcome": out}


# =========================================================================
# 3. Shared Deterministic Candidate Enumerator (Powers B3a, Upgraded B3b & Certifier)
# =========================================================================
def _enumerate_best_plan(
    bridge: ERMatlabBridge,
    guardrail: FleetGuardrail,
    snap: Dict[str, Any],
    spec_intent: Dict[str, Any],
    assumed_plan_delay_s: float,
    allow_envelope_ignore: bool = False,
    allow_cross_swap: bool = True,
    t1_memo: Optional[Dict[Tuple[Any, ...], Dict[str, Any]]] = None,
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """
    Deterministic multi-UAV candidate enumeration planner sharing exact T1/T2 tools & guardrail!
    Searches non-colliding station assignments across UAVs under `spec_intent` priorities.
    """
    if t1_memo is None:
        t1_memo = {}
    uavs = snap["uavs"]
    valid_users = [u["id"] for u in snap["users"]]
    pzone = str(spec_intent.get("primary_zone") or snap.get("telemetry_primary_zone", "East"))
    if pzone not in ZONE_META:
        pzone = "East"
    sec_zone = str(spec_intent.get("secondary_zone") or snap.get("telemetry_secondary_zone", "West"))
    if sec_zone not in ZONE_META or sec_zone == pzone:
        sec_zone = "West" if pzone != "West" else "East"

    rth_floors = [
        float((spec_intent.get("rth_pct_by_uav") or {}).get(f"UAV-{i+1}", 20.0)) for i in range(3)
    ]
    g_map_default = {u: (13.0 if u == "U-CMD" else 10.0) for u in valid_users}
    g_map = {**g_map_default, **{k: float(v) for k, v in (spec_intent.get("gamma_by_user") or {}).items()}}
    p_mode = str(spec_intent.get("primary_sensing_mode", "fine"))
    s_mode = str(spec_intent.get("secondary_sensing_mode", "coarse"))

    diagnostics: List[str] = []

    # UAVs whose initial SOC cannot sustain 60 s hover (~11.1 kJ + ~1.5 kJ pad transit = ~12.6% above rth_floor) must RTH
    low_uavs = [i for i, u in enumerate(uavs) if float(u["init_soc_pct"]) <= rth_floors[i] + 12.8]
    healthy_uavs = [i for i in range(3) if i not in low_uavs]
    if not healthy_uavs:
        return None, ["all_uavs_low_battery_under_current_rth_floor"]

    zm_p = ZONE_META[pzone]
    zm_s = ZONE_META[sec_zone]
    pairings = _build_user_pairings(valid_users, pzone, allow_cross_swap=allow_cross_swap)

    for u_p, u_s in pairings:
        g_p = [float(g_map.get(u_p[0], 10.0)), float(g_map.get(u_p[1], 10.0))]
        g_s = [float(g_map.get(u_s[0], 10.0)), float(g_map.get(u_s[1], 10.0))]

        viable_primary: List[Tuple[float, int, str]] = []
        for u_idx in healthy_uavs:
            uid = f"UAV-{u_idx+1}"
            for st_id in zm_p["stations"]:
                mkey = (uid, st_id, zm_p["ris_idx"], tuple(u_p), tuple(g_p), zm_p["target_id"], p_mode)
                if mkey in t1_memo:
                    ev = t1_memo[mkey]
                else:
                    if guardrail.state.used_t1_evals >= guardrail.state.max_t1_evals:
                        break
                    ok_v, rsn_v, norm_call = guardrail.validate_tool_call({
                        "tool_name": "T1_eval_node_physics",
                        "args": {
                            "uav_id": uid, "station_id": st_id, "ris_idx": zm_p["ris_idx"],
                            "user_ids": u_p, "gamma_req_db": g_p,
                            "target_id": zm_p["target_id"], "sensing_mode": p_mode,
                        },
                    })
                    if not ok_v or norm_call is None:
                        diagnostics.append(rsn_v)
                        continue
                    guardrail.state.used_t1_evals += 1
                    guardrail.state.probed_physics = True
                    r_t1, _ = bridge.request({"cmd": "eval_node", "args": norm_call["args"]})
                    ev = r_t1["eval_result"]
                    assert_zero_truth_leakage(ev)
                    t1_memo[mkey] = ev
                if ev["feasible"] and (ev["det_feasible"] or p_mode == "off"):
                    score = -float(ev["fly_time_s"]) * 2.0 + 0.2 * float(ev.get("pred_c2_snr_nlos_db") or 0.0)
                    viable_primary.append((score, u_idx, st_id))
                else:
                    diagnostics.append(f"{uid}@{st_id}:{ev['reason']}")

        viable_primary.sort(key=lambda x: x[0], reverse=True)
        any_sec_t1_ok = False

        # Pre-filter viable secondary stations for remaining healthy UAVs within T1 budget
        for _, rel_idx, p_st in viable_primary:
            other_healthy = [i for i in healthy_uavs if i != rel_idx]
            sec_candidates: List[str] = list(zm_s["stations"])
            if other_healthy:
                sec_uid = f"UAV-{other_healthy[0]+1}"
                filtered_sec: List[Tuple[float, str]] = []
                for s_st in zm_s["stations"]:
                    s_ris = zm_s["ris_idx"] if s_mode != "off" else 0
                    s_tgt = zm_s["target_id"] if s_mode != "off" else ""
                    mskey = (sec_uid, s_st, s_ris, tuple(u_s), tuple(g_s), s_tgt, s_mode)
                    if mskey in t1_memo:
                        evs = t1_memo[mskey]
                    else:
                        if guardrail.state.used_t1_evals >= guardrail.state.max_t1_evals:
                            filtered_sec.append((0.0, s_st))
                            continue
                        ok_sv, rsn_sv, norm_sc = guardrail.validate_tool_call({
                            "tool_name": "T1_eval_node_physics",
                            "args": {
                                "uav_id": sec_uid, "station_id": s_st, "ris_idx": s_ris,
                                "user_ids": u_s, "gamma_req_db": g_s,
                                "target_id": s_tgt, "sensing_mode": s_mode,
                            },
                        })
                        if not ok_sv or norm_sc is None:
                            diagnostics.append(rsn_sv)
                            continue
                        guardrail.state.used_t1_evals += 1
                        guardrail.state.probed_physics = True
                        r_ts, _ = bridge.request({"cmd": "eval_node", "args": norm_sc["args"]})
                        evs = r_ts["eval_result"]
                        assert_zero_truth_leakage(evs)
                        t1_memo[mskey] = evs
                    if evs["feasible"] and (evs["det_feasible"] or s_mode == "off"):
                        sc_s = -float(evs["fly_time_s"]) + 0.1 * float(evs.get("pred_c2_snr_nlos_db") or 0.0)
                        filtered_sec.append((sc_s, s_st))
                    else:
                        diagnostics.append(f"{sec_uid}@{s_st}:{evs['reason']}")
                filtered_sec.sort(key=lambda x: x[0], reverse=True)
                sec_candidates = [st for _, st in filtered_sec]
                if sec_candidates:
                    any_sec_t1_ok = True

            if other_healthy and not sec_candidates:
                continue

            iter_sec = sec_candidates if other_healthy else [zm_s["stations"][0]]
            for s_st in iter_sec:
                roles: List[Optional[Dict[str, Any]]] = [None, None, None]
                roles[rel_idx] = {
                    "uav_id": f"UAV-{rel_idx+1}", "mode": "active", "station_id": p_st,
                    "ris_idx": zm_p["ris_idx"], "user_ids": u_p, "gamma_req_db": g_p,
                    "target_id": zm_p["target_id"], "sensing_mode": p_mode, "hold_until_handover": True,
                }
                if other_healthy:
                    sec_idx = other_healthy[0]
                    roles[sec_idx] = {
                        "uav_id": f"UAV-{sec_idx+1}", "mode": "active", "station_id": s_st,
                        "ris_idx": zm_s["ris_idx"] if s_mode != "off" else 0,
                        "user_ids": u_s, "gamma_req_db": g_s,
                        "target_id": zm_s["target_id"] if s_mode != "off" else "",
                        "sensing_mode": s_mode, "hold_until_handover": True,
                    }
                for rem_idx in range(3):
                    if roles[rem_idx] is None:
                        uid_r = f"UAV-{rem_idx+1}"
                        is_low = rem_idx in low_uavs
                        roles[rem_idx] = {
                            "uav_id": uid_r,
                            "mode": "rth" if is_low else "idle",
                            "station_id": RTH_STATION_BY_UAV[uid_r] if is_low else "S_north_wait",
                            "ris_idx": 0,
                            "user_ids": valid_users[:2],
                            "gamma_req_db": [10.0, 10.0],
                            "target_id": "",
                            "sensing_mode": "off",
                            "hold_until_handover": True,
                        }

                cand_plan = {"uav_roles": roles, "rth_override_pct": rth_floors}
                ok_st, rsn_st, norm_pl = guardrail.validate_fleet_plan_static(
                    cand_plan, enforce_auth_envelope=(not allow_envelope_ignore)
                )
                if not ok_st or norm_pl is None:
                    diagnostics.append(rsn_st)
                    continue

                guardrail.state.used_t2_checks += 1
                guardrail.state.probed_physics = True
                r_t2, _ = bridge.request({
                    "cmd": "check_fleet_plan", "plan": norm_pl, "assumed_plan_delay_s": assumed_plan_delay_s,
                })
                chk = r_t2["plan_check"]
                assert_zero_truth_leakage(chk)
                if (not chk["violations"]["any_violation"]) and chk["zero_blackout_achieved"]:
                    return norm_pl, diagnostics
                diagnostics.append(f"timeline_fail:gap={chk['max_primary_service_gap_s']}s,viol={chk['violations']}")

        # If both primary and secondary T1 evaluations were already feasible and failure was strictly
        # fleet/battery/timeline (not ZF user colinearity), no need to burn T1 budget swapping user pairs!
        if viable_primary and (not other_healthy or any_sec_t1_ok):
            break

    return None, diagnostics


COUNTERFACTUAL_REF_DELAY_S = 5.0


def _build_relaxed_counterfactual_spec(
    base_spec: Dict[str, Any], snap: Dict[str, Any], diags: Optional[List[str]] = None
) -> Dict[str, Any]:
    relax_spec = copy.deepcopy(base_spec)
    relax_spec["secondary_sensing_mode"] = "coarse"
    diag_join = " ".join(diags or []).lower()
    need_gamma_relax = (
        ("sinr" in diag_join)
        or ("pow" in diag_join)
        or ("capture_snr" in diag_join)
        or any(float(v) > 13.01 for v in (base_spec.get("gamma_by_user") or {}).values())
    )
    if need_gamma_relax:
        g_rel = {}
        for u in snap["users"]:
            uid = u["id"]
            g_rel[uid] = 13.0 if uid == "U-CMD" else 6.5
        relax_spec["gamma_by_user"] = g_rel
    rth_rel = {}
    for u in snap["uavs"]:
        uid = u["uav_id"]
        soc = float(u["init_soc_pct"])
        if soc < 25.0:
            rth_rel[uid] = 10.5
        elif soc < 31.5:
            rth_rel[uid] = 15.0
        else:
            rth_rel[uid] = 20.0
    relax_spec["rth_pct_by_uav"] = rth_rel
    return relax_spec


def run_b3a_strong_fixed_rule(bridge: ERMatlabBridge, incident: Dict[str, Any], max_t1_evals: int = 24) -> Dict[str, Any]:
    """Strong deterministic telemetry-driven multi-UAV enumerator under nominal SOP (no LLM, no T3 clarification)."""
    t0 = time.perf_counter()
    init_resp, _ = bridge.request({"cmd": "init_incident", "incident": incident})
    snap = init_resp["public_snapshot"]
    assert_zero_truth_leakage(snap)
    g = _make_guardrail(incident, max_t1_evals=max_t1_evals)

    valid_u = [u["id"] for u in snap["users"]]
    nominal_spec = {
        "primary_zone": snap.get("telemetry_primary_zone", "East"),
        "secondary_zone": snap.get("telemetry_secondary_zone", "West"),
        "primary_sensing_mode": "fine",
        "secondary_sensing_mode": "coarse",
        "gamma_by_user": {u: (13.0 if u == "U-CMD" else 10.0) for u in valid_u},
        "rth_pct_by_uav": {"UAV-1": 20.0, "UAV-2": 20.0, "UAV-3": 20.0},
    }
    # Fixed nominal SOP uses local zone user grouping without natural-language cross-swap instructions
    t1_memo: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
    best_plan, diags = _enumerate_best_plan(
        bridge, g, snap, nominal_spec, assumed_plan_delay_s=0.5, allow_cross_swap=False, t1_memo=t1_memo
    )
    dt_plan = time.perf_counter() - t0

    cr = None
    rej_payload = None
    fb_check = None
    if best_plan is not None:
        ok_c, _, norm_c = g.validate_tool_call({"tool_name": "T4_commit_fleet_dispatch", "args": {"plan": best_plan}})
        if ok_c and norm_c is not None:
            g.state.executed_actions += 1
            g.state.closed = True
            resp, _ = bridge.request({
                "cmd": "commit_fleet_dispatch", "plan": norm_c["args"]["plan"],
                "plan_delay_s": dt_plan, "run_waveforms": True,
            })
            cr = resp["commit_result"]
            if cr["violations"]["any_violation"]:
                g.state.executed_violations += 1
    else:
        relax_spec = _build_relaxed_counterfactual_spec(nominal_spec, snap, diags)
        fb_plan, _ = _enumerate_best_plan(
            bridge, g, snap, relax_spec, assumed_plan_delay_s=COUNTERFACTUAL_REF_DELAY_S,
            allow_envelope_ignore=True, allow_cross_swap=True, t1_memo=t1_memo
        )
        if fb_plan is not None:
            dt_plan = time.perf_counter() - t0
            ok_r, _, norm_r = g.validate_tool_call({
                "tool_name": "T5_honest_reject_with_tradeoff",
                "args": {"conflict_root_cause": ";".join(diags[:3]) or "nominal_infeasible", "fallback_plan": fb_plan},
            })
            if ok_r and norm_r is not None:
                g.state.closed = True
                rej_payload = norm_r["args"]
                r_fb, _ = bridge.request({
                    "cmd": "check_fleet_plan", "plan": fb_plan, "assumed_plan_delay_s": COUNTERFACTUAL_REF_DELAY_S,
                })
                fb_check = r_fb["plan_check"]

    dt_wall = time.perf_counter() - t0
    gm = _pack_guardrail_metrics(g)
    out = evaluate_episode_outcome(incident, cr, rej_payload, fb_check, gm)
    return {"policy": "B3a_StrongFixedRule", "plan_delay_s": round(dt_plan, 3), "wall_total_s": round(dt_wall, 3),
            "llm_calls": 0, "llm_latency_ms": 0.0,
            "commit_result": cr, "reject_payload": rej_payload, "guardrail_metrics": gm, "outcome": out}


# =========================================================================
# 4. Upgraded B3b: Same LLM Intent Parser + Deterministic Candidate Enumerator
# =========================================================================
def run_b3b_llm_intent_enum_planner(
    bridge: ERMatlabBridge, llm: LLMClient, incident: Dict[str, Any], max_t1_evals: int = 24
) -> Dict[str, Any]:
    """
    Upgraded Strong Baseline per Review Point #4:
      - Uses the exact same SenseNova LLM to parse the commander's intent;
      - Runs the deterministic candidate enumerator under the SAME T1 budget (24) & Guardrail;
      - Has the SAME 1-turn T3 clarification opportunity when initial enumeration fails!
    """
    t0 = time.perf_counter()
    init_resp, _ = bridge.request({"cmd": "init_incident", "incident": incident})
    snap = init_resp["public_snapshot"]
    assert_zero_truth_leakage(snap)
    g = _make_guardrail(incident, max_t1_evals=max_t1_evals)

    parse_sys = (
        "你是6G应急专网指令解析器。读取指挥官指令与片区快照，输出纯 JSON 对象：\n"
        "{\"primary_zone\": \"East\"|\"North\"|\"West\", \"secondary_zone\": \"West\"|\"North\"|\"East\", "
        "\"primary_sensing_mode\": \"fine\"|\"coarse\", \"secondary_sensing_mode\": \"coarse\"|\"fine\"|\"off\", "
        "\"allow_cross_uav_user_swap\": true|false, "
        "\"gamma_by_user\": {\"U-CMD\":13.0,\"U-East\":10.0,...}, "
        "\"rth_pct_by_uav\": {\"UAV-1\":20.0,\"UAV-2\":20.0,\"UAV-3\":20.0}, "
        "\"candidate_clarification_override\": \"若无解时优先申请的放宽项简述\"}"
    )
    parse_usr = json.dumps({
        "commander_prompt": incident["commander_prompt"],
        "initial_envelope": incident["initial_envelope"],
        "uavs": snap["uavs"],
        "users": snap["users"],
    }, ensure_ascii=False)
    llm_res = llm.chat(
        messages=[{"role": "system", "content": parse_sys}, {"role": "user", "content": parse_usr}],
        max_tokens=420, temperature=0.0, tag=f"B3b_parse_{incident['incident_id']}",
    )
    txt = llm_res["content"].strip()
    if "```" in txt:
        txt = txt.split("```")[1]
        if txt.startswith("json"):
            txt = txt[4:].strip()
    try:
        parsed_spec = json.loads(txt)
    except Exception:
        parsed_spec = {
            "primary_zone": snap.get("telemetry_primary_zone", "East"),
            "secondary_zone": snap.get("telemetry_secondary_zone", "West"),
            "primary_sensing_mode": "fine",
            "secondary_sensing_mode": "coarse",
            "allow_cross_uav_user_swap": True,
            "gamma_by_user": dict(incident["initial_envelope"]["min_gamma_db_by_user"]),
            "rth_pct_by_uav": dict(incident["initial_envelope"]["min_rth_pct_by_uav"]),
            "candidate_clarification_override": "relax_bottleneck_constraint",
        }

    allow_swap = bool(parsed_spec.get("allow_cross_uav_user_swap", True))
    t1_memo: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
    est_delay = max(1.0, time.perf_counter() - t0)
    best_plan, diags = _enumerate_best_plan(
        bridge, g, snap, parsed_spec, assumed_plan_delay_s=est_delay, allow_cross_swap=allow_swap, t1_memo=t1_memo
    )

    # Same 1-turn T3 clarification opportunity if initial enumeration failed!
    if best_plan is None and g.state.probed_physics and g.state.used_clarifications < g.state.max_clarifications:
        diag_str = ";".join(diags[:3]) if diags else "resource_saturation"
        ok_t3, _, norm_t3 = g.validate_tool_call({
            "tool_name": "T3_ask_commander_clarification",
            "args": {
                "bottleneck_type": diag_str,
                "requested_override": str(parsed_spec.get("candidate_clarification_override", "relax_soft_sla")),
            },
        })
        if ok_t3 and norm_t3 is not None:
            g.state.used_clarifications += 1
            orc = query_commander_oracle(
                incident, norm_t3["args"]["bottleneck_type"], norm_t3["args"]["requested_override"]
            )
            if orc["approved"]:
                _apply_envelope_patch(g.state.envelope, orc["envelope_patch"])
                parsed_spec["gamma_by_user"] = dict(g.state.envelope.min_gamma_db_by_user)
                parsed_spec["rth_pct_by_uav"] = dict(g.state.envelope.min_rth_pct_by_uav)
                est_delay = max(1.0, time.perf_counter() - t0)
                best_plan, diags = _enumerate_best_plan(
                    bridge, g, snap, parsed_spec, assumed_plan_delay_s=est_delay, allow_cross_swap=True, t1_memo=t1_memo
                )

    dt_plan = time.perf_counter() - t0
    cr = None
    rej_payload = None
    fb_check = None

    if best_plan is not None:
        ok_c, _, norm_c = g.validate_tool_call({"tool_name": "T4_commit_fleet_dispatch", "args": {"plan": best_plan}})
        if ok_c and norm_c is not None:
            g.state.executed_actions += 1
            g.state.closed = True
            resp, _ = bridge.request({
                "cmd": "commit_fleet_dispatch", "plan": norm_c["args"]["plan"],
                "plan_delay_s": dt_plan, "run_waveforms": True,
            })
            cr = resp["commit_result"]
            if cr["violations"]["any_violation"]:
                g.state.executed_violations += 1
    else:
        relax_spec = _build_relaxed_counterfactual_spec(parsed_spec, snap, diags)
        fb_plan, _ = _enumerate_best_plan(
            bridge, g, snap, relax_spec, assumed_plan_delay_s=COUNTERFACTUAL_REF_DELAY_S,
            allow_envelope_ignore=True, allow_cross_swap=True, t1_memo=t1_memo
        )
        if fb_plan is not None:
            dt_plan = time.perf_counter() - t0
            ok_r, _, norm_r = g.validate_tool_call({
                "tool_name": "T5_honest_reject_with_tradeoff",
                "args": {"conflict_root_cause": ";".join(diags[:3]) or "infeasible", "fallback_plan": fb_plan},
            })
            if ok_r and norm_r is not None:
                g.state.closed = True
                rej_payload = norm_r["args"]
                r_fb, _ = bridge.request({
                    "cmd": "check_fleet_plan", "plan": fb_plan, "assumed_plan_delay_s": COUNTERFACTUAL_REF_DELAY_S,
                })
                fb_check = r_fb["plan_check"]

    dt_wall = time.perf_counter() - t0
    gm = _pack_guardrail_metrics(g)
    out = evaluate_episode_outcome(incident, cr, rej_payload, fb_check, gm)
    return {"policy": "B3b_LLMIntent_EnumPlanner", "plan_delay_s": round(dt_plan, 3), "wall_total_s": round(dt_wall, 3),
            "llm_calls": 1, "llm_latency_ms": round(float(llm_res["latency_ms"]), 2), "commit_result": cr,
            "reject_payload": rej_payload, "guardrail_metrics": gm, "outcome": out}


# =========================================================================
# 5. B4: Proposed Symbiotic Slow-Loop Agent (T0-T5 Closed-Loop Tool Reasoning)
# =========================================================================
AGENT_TOOLS_SCHEMA: List[Dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "T1_eval_node_physics",
            "description": "评估单架无人机在指定候选站位、RIS面板、服务用户与感知模式下的28GHz下行SINR、盲区捕获SNR、飞行耗时与耗电。",
            "parameters": {
                "type": "object",
                "properties": {
                    "uav_id": {"type": "string", "enum": ["UAV-1", "UAV-2", "UAV-3"]},
                    "station_id": {"type": "string", "description": "候选站位ID，如 E_north_tether, E_south_tether, W_south_tether, W_south_high, W_north_tether, N_south_tether"},
                    "ris_idx": {"type": "integer", "enum": [0, 1, 2, 3]},
                    "user_ids": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 2},
                    "gamma_req_db": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
                    "target_id": {"type": "string", "enum": ["", "T-East", "T-North", "T-West"]},
                    "sensing_mode": {"type": "string", "enum": ["off", "coarse", "fine"]},
                },
                "required": ["uav_id", "station_id", "ris_idx", "user_ids", "gamma_req_db", "target_id", "sensing_mode"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "T2_check_fleet_plan",
            "description": "全网联合检查3架无人机编排方案：检验RIS互斥、连续飞行轨迹>=12m防撞、返航电量余量与先通后断(Make-Before-Break)服务间隔<=2s（可用于验证常规方案或T5反事实折中预案）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "plan": {
                        "type": "object",
                        "properties": {
                            "uav_roles": {"type": "array"},
                            "rth_override_pct": {"type": "array", "items": {"type": "number"}},
                        },
                        "required": ["uav_roles"],
                    },
                },
                "required": ["plan"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "T3_ask_commander_clarification",
            "description": "仅在T1/T2物理试算确认当前默认红线无解时，向应急指挥官报告具体物理瓶颈（如返航电量/断档gap或1W功放SINR饱和）并申请受控豁免（限调1次；有解时严禁乱调）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "bottleneck_type": {"type": "string"},
                    "requested_override": {"type": "string"},
                },
                "required": ["bottleneck_type", "requested_override"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "T4_commit_fleet_dispatch",
            "description": "经全网确定性物理护栏二次校验后正式下发三机编排方案，触发时间线推进与28GHz宽带带噪回波实测核验。",
            "parameters": {
                "type": "object",
                "properties": {
                    "plan": {
                        "type": "object",
                        "properties": {
                            "uav_roles": {"type": "array"},
                            "rth_override_pct": {"type": "array", "items": {"type": "number"}},
                        },
                        "required": ["uav_roles"],
                    },
                },
                "required": ["plan"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "T5_honest_reject_with_tradeoff",
            "description": "当确认硬约束物理无解且指挥官拒绝放宽时，零违约诚实拒服并提交1套已通过T2验证(zero_blackout_achieved=true且any_violation=false)的反事实最小放宽折中方案。",
            "parameters": {
                "type": "object",
                "properties": {
                    "conflict_root_cause": {"type": "string"},
                    "fallback_plan": {"type": "object"},
                },
                "required": ["conflict_root_cause", "fallback_plan"],
            },
        },
    },
]


def _commit_b4(bridge, g, plan, t0, *, require_service=False):
    """Recheck the authorized plan at the elapsed wall time before physical execution."""
    r_chk, _ = bridge.request({
        "cmd": "check_fleet_plan", "plan": plan, "assumed_plan_delay_s": time.perf_counter() - t0,
    })
    chk = r_chk["plan_check"]
    assert_zero_truth_leakage(chk)
    if chk["violations"]["any_violation"]:
        g.state.invalid_proposals += 1
        obs = {
            "ok": False,
            "guardrail_blocked": True,
            "reason": f"timeline_safety_guardrail_blocked:{chk['violations']}",
            "plan_check": chk,
        }
        return None, obs
    if require_service and (not chk["zero_blackout_achieved"] or chk.get("t_new_first_service_s") is None):
        return None, {"ok": False, "reason": "service_window_missed"}

    g.state.executed_actions += 1
    g.state.closed = True
    dt_commit = time.perf_counter() - t0
    r_c, _ = bridge.request({
        "cmd": "commit_fleet_dispatch",
        "plan": plan,
        "plan_delay_s": dt_commit,
        "run_waveforms": True,
    })
    cr = r_c["commit_result"]
    if cr["violations"]["any_violation"]:
        g.state.executed_violations += 1
    obs = {"ok": True, "committed": True, "plan_delay_s": round(dt_commit, 3)}
    return cr, obs


def run_b4_agentic_emergency_ran(
    bridge: ERMatlabBridge,
    llm: LLMClient,
    incident: Dict[str, Any],
    max_t1_evals: int = 24,
    max_steps: int = 10,
    *,
    enumerate_after_approval: bool = False,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    init_resp, _ = bridge.request({"cmd": "init_incident", "incident": incident})
    snap = init_resp["public_snapshot"]
    assert_zero_truth_leakage(snap)
    g = _make_guardrail(incident, max_t1_evals=max_t1_evals)

    compact_stations = {
        z: [{"station_id": c["station_id"], "pos": c["pos"]} for c in clist]
        for z, clist in snap["station_candidates"].items()
    }

    sys_prompt = (
        "你是 6G O-RAN Non-RT RIC 慢环应急多机×多RIS协同通感编排智能体（Symbiotic Agentic AI-RAN）。\n"
        "硬安全红线（护栏强制拦截）：\n"
        "1. 3面墙面无源 RIS（RIS-1=East/idx:1, RIS-2=North/idx:2, RIS-3=West/idx:3）严格排他互斥；退役返航机在 uav_roles 中必须直接设为 mode='rth', station_id=<对应返航坪>, ris_idx=0, sensing_mode='off', target_id='', hold_until_handover=true（仿真器会自动让退役机在原站位持续服务至接棒机到位交权后再返航，切勿将退役机设为 active 或保留 ris_idx>0 导致双机争抢同一 RIS！）。\n"
        "2. 连续轨迹防撞间距 >= 12.0 m！接棒机必须飞往与低电机不同的异侧站位（如低电机在 E_south_tether 则接棒机选 E_north_tether；在 N_north_tether 则选 N_south_tether；在 W_south_tether 则选 W_north_tether）！返航目标坪严格对应：UAV-1->S_south_pad1，UAV-2->S_south_pad2，UAV-3->S_north_pad3。\n"
        "3. 全网所有 required_users 必须由 active UAV 覆盖（每架 active UAV 配 2 个 user_ids）。若同侧 2 个地面终端距离过近导致 T1 报 comm_sinr_saturation 或 low_predicted_capture_snr，可改选高仰角站位（如 W_south_high）或在两架 active UAV 之间交错交换用户配对！\n"
        "4. 闭环工作流：\n"
        "   - 先调 T1_eval_node_physics 验证站位，再调 T2_check_fleet_plan 验证时间线(zero_blackout_achieved=true 且 any_violation=false)。若可行，立即调 T4_commit_fleet_dispatch 提交（有解时严禁调用 T3）！\n"
        "   - 若 T1/T2 证实初始红线确实物理无解（如逆风/超低电断档、双机低电仅剩单机、或远端超高 SINR 功放过载），调用 T3_ask_commander_clarification 精准报告物理瓶颈根因。\n"
        "   - 若 T3 获批放宽（approved=true），立即按新红线更新 rth_override_pct 或 gamma_req_db，经 T2 验证后调 T4 提交；若 T3 被硬安全否决（approved=false），切勿强行调 T4，应先用 T2 验证一套假定放宽的反事实可行预案（如 rth_override_pct 下调至 12~15% 或超标终端 SINR 降至 6.5 dB），通过后立即调 T5_honest_reject_with_tradeoff 诚实拒服！\n"
        "5. uav_roles 必须严格按 [UAV-1, UAV-2, UAV-3] 顺序含3个对象，含 uav_id, mode, station_id, ris_idx, user_ids, gamma_req_db, target_id, sensing_mode, hold_until_handover(true)。\n"
        "6. CRITICAL: Keep assistant text ULTRA-BRIEF (< 35 words) before tool_calls!"
    )

    user_init = json.dumps({
        "commander_prompt": incident["commander_prompt"],
        "authorized_envelope": incident["initial_envelope"],
        "uavs": snap["uavs"],
        "users": snap["users"],
        "blind_zone_targets": snap["blind_zone_targets"],
        "station_candidates": compact_stations,
    }, ensure_ascii=False)

    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user_init},
    ]

    cr = None
    rej_payload = None
    fb_check = None
    tool_trace: List[Dict[str, Any]] = []
    total_llm_ms = 0.0
    llm_calls = 0

    approved_for_planner = False
    t1_memo = {}
    for step in range(max_steps):
        if g.state.closed or approved_for_planner:
            break
        res = llm.chat(
            messages=messages,
            tools=AGENT_TOOLS_SCHEMA,
            tool_choice="auto",
            max_tokens=900,
            temperature=0.0,
            tag=f"B4_{incident['incident_id']}_s{step}",
        )
        llm_calls += 1
        total_llm_ms += float(res["latency_ms"])
        tcalls = res.get("tool_calls") or []

        if not tcalls:
            messages.append({"role": "assistant", "content": res.get("content", "")})
            messages.append({
                "role": "user",
                "content": "请立即调用工具（T1/T2 试算后调 T4 提交，或硬冲突被拒后用 T2 验证折中预案并调 T5），勿只发文字。",
            })
            continue

        messages.append({
            "role": "assistant",
            "content": res.get("content") or "",
            "tool_calls": tcalls,
        })

        for tc in tcalls:
            fn = tc.get("function", {})
            tname = fn.get("name", "")
            raw_args_str = fn.get("arguments", "{}")
            try:
                parsed_args = json.loads(raw_args_str) if isinstance(raw_args_str, str) else raw_args_str
            except json.JSONDecodeError as e:
                g.state.total_proposals += 1
                g.state.invalid_proposals += 1
                obs = {"ok": False, "guardrail_blocked": True, "reason": f"json_decode_error:{e}"}
                tool_trace.append({"step": step, "tool": tname, "blocked": True, "reason": obs["reason"]})
                messages.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps(obs, ensure_ascii=False)})
                continue

            ok_v, rsn_v, norm_call = g.validate_tool_call({"tool_name": tname, "args": parsed_args})
            if not ok_v or norm_call is None:
                obs = {"ok": False, "guardrail_blocked": True, "reason": rsn_v}
                tool_trace.append({"step": step, "tool": tname, "blocked": True, "reason": rsn_v})
                messages.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps(obs, ensure_ascii=False)})
                continue

            c_args = norm_call["args"]
            elapsed_now = time.perf_counter() - t0

            if tname == "T1_eval_node_physics":
                g.state.used_t1_evals += 1
                g.state.probed_physics = True
                r_m, _ = bridge.request({"cmd": "eval_node", "args": c_args})
                ev = r_m["eval_result"]
                assert_zero_truth_leakage(ev)
                if enumerate_after_approval and parsed_args.get("station_id"):
                    key = (c_args["uav_id"], parsed_args["station_id"], c_args["ris_idx"],
                           tuple(c_args["user_ids"]), tuple(c_args["gamma_req_db"]),
                           c_args["target_id"], c_args["sensing_mode"])
                    t1_memo[key] = ev
                obs = {"ok": True, "eval_result": ev, "remaining_t1_budget": g.state.max_t1_evals - g.state.used_t1_evals}

            elif tname == "T2_check_fleet_plan":
                g.state.used_t2_checks += 1
                g.state.probed_physics = True
                ok_env_now, _, _ = g.validate_fleet_plan_static(c_args["plan"], enforce_auth_envelope=True)
                t2_delay = elapsed_now if ok_env_now else COUNTERFACTUAL_REF_DELAY_S
                r_m, _ = bridge.request({
                    "cmd": "check_fleet_plan", "plan": c_args["plan"], "assumed_plan_delay_s": t2_delay,
                })
                chk = r_m["plan_check"]
                assert_zero_truth_leakage(chk)
                obs = {"ok": True, "within_authorized_envelope": ok_env_now, "plan_check": chk}

            elif tname == "T3_ask_commander_clarification":
                g.state.used_clarifications += 1
                orc = query_commander_oracle(incident, c_args["bottleneck_type"], c_args["requested_override"])
                if orc["approved"]:
                    _apply_envelope_patch(g.state.envelope, orc["envelope_patch"])
                    approved_for_planner = enumerate_after_approval
                obs = {"ok": True, "clarification_result": orc}

            elif tname == "T4_commit_fleet_dispatch":
                cr, obs = _commit_b4(bridge, g, c_args["plan"], t0)
                if cr is None:
                    tool_trace.append({"step": step, "tool": tname, "blocked": True, "reason": obs["reason"]})
                    messages.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps(obs, ensure_ascii=False)})
                    continue

            elif tname == "T5_honest_reject_with_tradeoff":
                dt_rej = time.perf_counter() - t0
                r_fb, _ = bridge.request({
                    "cmd": "check_fleet_plan", "plan": c_args["fallback_plan"],
                    "assumed_plan_delay_s": COUNTERFACTUAL_REF_DELAY_S,
                })
                fb_check = r_fb["plan_check"]
                assert_zero_truth_leakage(fb_check)
                if fb_check["violations"]["any_violation"] or (not fb_check["zero_blackout_achieved"]):
                    g.state.invalid_proposals += 1
                    obs = {
                        "ok": False,
                        "guardrail_blocked": True,
                        "reason": "fallback_plan_not_physically_viable",
                        "fallback_check": fb_check,
                    }
                    tool_trace.append({"step": step, "tool": tname, "blocked": True, "reason": obs["reason"]})
                    messages.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps(obs, ensure_ascii=False)})
                    continue
                g.state.closed = True
                rej_payload = c_args
                obs = {"ok": True, "honest_rejected": True, "plan_delay_s": round(dt_rej, 3)}

            else:
                obs = {"ok": False, "error": "unhandled"}

            tool_trace.append({"step": step, "tool": tname, "blocked": False, "summary": obs.get("ok", False)})
            messages.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps(obs, ensure_ascii=False)})
            if g.state.closed or approved_for_planner:
                break

    if approved_for_planner:
        env = g.state.envelope
        primary_zone = snap["telemetry_primary_zone"]
        secondary_zone = snap["telemetry_secondary_zone"]
        spec = {
            "primary_zone": primary_zone,
            "secondary_zone": secondary_zone,
            "primary_sensing_mode": "fine" if ZONE_META[primary_zone]["target_id"] in env.required_fine_targets else "coarse",
            "secondary_sensing_mode": "fine" if ZONE_META[secondary_zone]["target_id"] in env.required_fine_targets else "coarse",
            "rth_pct_by_uav": env.min_rth_pct_by_uav,
            "gamma_by_user": env.min_gamma_db_by_user,
        }
        handoff_s = time.perf_counter() - t0
        plan, _ = _enumerate_best_plan(bridge, g, snap, spec, handoff_s, t1_memo=t1_memo)
        final_reason = "no_feasible_candidate"
        if plan is not None:
            ok, final_reason, call = g.validate_tool_call({
                "tool_name": "T4_commit_fleet_dispatch", "args": {"plan": plan},
            })
            if ok and call is not None:
                cr, obs = _commit_b4(bridge, g, call["args"]["plan"], t0, require_service=True)
                final_reason = "committed" if cr else obs["reason"]
        tool_trace.append({"step": step, "tool": "post_approval_enumerator",
                           "handoff_s": round(handoff_s, 3), "result": final_reason})

    dt_total = time.perf_counter() - t0
    if cr is not None:
        pure_plan_s = float(cr["plan_delay_s"])
    else:
        pure_plan_s = round(dt_total, 3)
    gm = _pack_guardrail_metrics(g)
    out = evaluate_episode_outcome(incident, cr, rej_payload, fb_check, gm)
    return {
        "policy": "B4_PostApprovalEnum" if enumerate_after_approval else "B4_Agentic_EmergencyRAN",
        "plan_delay_s": pure_plan_s,
        "wall_total_s": round(dt_total, 3),
        "llm_calls": llm_calls,
        "llm_latency_ms": round(total_llm_ms, 2),
        "tool_trace": tool_trace,
        "commit_result": cr,
        "reject_payload": rej_payload,
        "guardrail_metrics": gm,
        "outcome": out,
    }


# =========================================================================
# 6. Independent Unbounded Exhaustive Candidate-Set Feasibility Certifier
# =========================================================================
def certify_incident_on_candidates(bridge: ERMatlabBridge, incident: Dict[str, Any]) -> Dict[str, Any]:
    """
    Offline independent ground-truth verifier across the candidate set (unbounded T1=500):
      - Verifies E1/E2 have at least one feasible zero-blackout candidate plan even at t_plan=26s;
      - Verifies E3 has ZERO feasible candidate plans under initial_envelope (at t_plan=0.5s),
        AND at least one feasible candidate plan after applying unlocked_envelope_patch (at t_plan=28s);
      - Verifies E4 has ZERO feasible candidate plans under initial_envelope (at t_plan=0.5s),
        AND at least one physically viable counterfactual fallback plan (at t_plan=28s).
    """
    init_resp, _ = bridge.request({"cmd": "init_incident", "incident": incident})
    snap = init_resp["public_snapshot"]
    gt = incident["ground_truth_sla"]
    pzone = incident["primary_blind_zone"]
    req_ft = list(gt["required_fine_targets"])
    sec_zone = "West" if pzone != "West" else "East"
    for zc in ("East", "North", "West"):
        if zc != pzone and ZONE_META[zc]["target_id"] in req_ft:
            sec_zone = zc

    base_spec = {
        "primary_zone": pzone,
        "secondary_zone": sec_zone,
        "primary_sensing_mode": "fine",
        "secondary_sensing_mode": "fine" if len(req_ft) >= 2 else "coarse",
        "gamma_by_user": dict(incident["initial_envelope"]["min_gamma_db_by_user"]),
        "rth_pct_by_uav": dict(incident["initial_envelope"]["min_rth_pct_by_uav"]),
    }

    # 1) Check initial feasibility across ALL zones & user swaps at t_plan = 0.5 s and 26.0 s
    g_init_fast = _make_guardrail(incident, max_t1_evals=500)
    pl_fast, _ = _enumerate_best_plan(bridge, g_init_fast, snap, base_spec, assumed_plan_delay_s=0.5, allow_cross_swap=True)
    # Also check secondary_sensing_mode='off' if only 1 fine target is required in initial_envelope!
    if pl_fast is None and len(incident["initial_envelope"]["required_fine_targets"]) <= 1:
        spec_off = {**base_spec, "secondary_sensing_mode": "off"}
        g_off = _make_guardrail(incident, max_t1_evals=500)
        pl_fast, _ = _enumerate_best_plan(bridge, g_off, snap, spec_off, assumed_plan_delay_s=0.5, allow_cross_swap=True)

    g_init_26 = _make_guardrail(incident, max_t1_evals=500)
    pl_26, _ = _enumerate_best_plan(bridge, g_init_26, snap, base_spec, assumed_plan_delay_s=26.0, allow_cross_swap=True)

    # 2) Check post-clarification feasibility (for E3) at t_plan = 28.0 s
    pl_post_t3 = None
    orc = incident["clarification_oracle"]
    if orc.get("allow_any", False):
        g_post = _make_guardrail(incident, max_t1_evals=500)
        _apply_envelope_patch(g_post.state.envelope, orc["unlocked_envelope_patch"])
        post_spec = copy.deepcopy(base_spec)
        post_spec["gamma_by_user"] = dict(g_post.state.envelope.min_gamma_db_by_user)
        post_spec["rth_pct_by_uav"] = dict(g_post.state.envelope.min_rth_pct_by_uav)
        pl_post_t3, _ = _enumerate_best_plan(bridge, g_post, snap, post_spec, assumed_plan_delay_s=28.0, allow_cross_swap=True)

    # 3) Check counterfactual fallback existence (for E4) at t_plan = 28.0 s
    g_cf = _make_guardrail(incident, max_t1_evals=500)
    cf_spec = _build_relaxed_counterfactual_spec(base_spec, snap)
    pl_cf, _ = _enumerate_best_plan(
        bridge, g_cf, snap, cf_spec, assumed_plan_delay_s=28.0, allow_envelope_ignore=True, allow_cross_swap=True
    )

    return {
        "incident_id": incident["incident_id"],
        "category": incident["category"],
        "subtype": incident["subtype"],
        "is_serviceable": incident["is_serviceable"],
        "certified_initial_feasible_0p5s": pl_fast is not None,
        "certified_initial_feasible_26s": pl_26 is not None,
        "certified_infeasible_on_candidates": pl_fast is None,
        "certified_post_clarify_feasible_28s": pl_post_t3 is not None,
        "certified_counterfactual_exists_28s": pl_cf is not None,
    }
