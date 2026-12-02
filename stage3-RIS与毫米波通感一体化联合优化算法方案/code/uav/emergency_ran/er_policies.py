#!/usr/bin/env python3
"""
Six Fair Comparison Policies for Scenario A: Urban Emergency 3-UAV x 3-RIS AI-RAN (v3.1).

Policies:
  - B0_StaticPartition       : Keeps initial assignments static (exposes RTH abort & service blackout).
  - B1_GreedySingleUAV       : Local per-UAV greedy target/RIS grab without fleet mutex (exposes RIS conflict).
  - B2_NoGuardrail_RawLLM    : Single unguarded raw SenseNova LLM dispatch (measures raw EVR).
  - B3a_StrongFixedRule      : Deterministic multi-UAV candidate enumerator under nominal SOP + Guardrail.
  - B3b_LLMIntent_EnumPlanner: Upgraded per review! Same SenseNova LLM intent parser + deterministic
                               candidate enumerator + SAME T1 budget + SAME 1-turn T3 clarification + Guardrail.
  - B4_Agentic_EmergencyRAN  : Proposed Symbiotic Slow-Loop Agent using T0-T5 closed-loop tool reasoning
                               + SAME T1 budget + SAME 1-turn T3 clarification + Guardrail (EVR = 0.00%).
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
    "East":  {"ris_idx": 1, "target_id": "T-East",  "stations": ["E_north_tether", "E_south_tether", "E_north_high", "E_south_high"], "users": ["U-CMD", "U-East"]},
    "North": {"ris_idx": 2, "target_id": "T-North", "stations": ["N_south_tether", "N_north_tether", "N_south_high", "N_north_high"], "users": ["U-North", "U-CMD"]},
    "West":  {"ris_idx": 3, "target_id": "T-West",  "stations": ["W_south_tether", "W_south_high", "W_comm_hub", "W_north_tether"],   "users": ["U-West", "U-South"]},
}

RTH_STATION_BY_UAV = {
    "UAV-1": "S_south_pad1",
    "UAV-2": "S_south_pad2",
    "UAV-3": "S_north_wait",
}


def _make_guardrail(incident: Dict[str, Any], max_t1_evals: int = 24) -> FleetGuardrail:
    env_raw = incident["initial_envelope"]
    env = AuthorizedEnvelope(
        min_gamma_db_by_user=dict(env_raw["min_gamma_db_by_user"]),
        min_rth_pct_by_uav=dict(env_raw["min_rth_pct_by_uav"]),
        required_fine_targets=list(env_raw["required_fine_targets"]),
        allowed_coarse_targets=list(env_raw["allowed_coarse_targets"]),
    )
    st = FleetGuardrailState(
        envelope=env,
        station_lookup=build_default_station_lookup(),
        valid_users=[u["id"] for u in incident["users"]],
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
    cr = resp["commit_result"]
    viol = int(bool(cr["violations"]["any_violation"]))
    gm = {"total_proposals": 1, "invalid_proposals": 0, "executed_actions": 1, "executed_violations": viol,
          "used_t1_evals": 0, "used_t2_checks": 0, "used_clarifications": 0, "ipr": 0.0, "evr": float(viol)}
    out = evaluate_episode_outcome(incident, cr, None, None, gm)
    return {"policy": "B0_StaticPartition", "plan_delay_s": round(dt_plan, 3), "commit_result": cr,
            "guardrail_metrics": gm, "outcome": out}


def run_b1_greedy_single_uav(bridge: ERMatlabBridge, incident: Dict[str, Any]) -> Dict[str, Any]:
    """Each high-SOC UAV greedily claims the primary zone RIS-1 without fleet mutex coordination."""
    t0 = time.perf_counter()
    bridge.request({"cmd": "init_incident", "incident": incident})
    pzone = incident["primary_blind_zone"]
    zm = ZONE_META[pzone]
    slookup = build_default_station_lookup()
    roles = []
    for idx, u in enumerate(incident["uavs"]):
        uid = u["uav_id"]
        if float(u["init_soc_pct"]) < 31.5:
            # Low-SOC UAV stubbornly tries to keep serving without RTH reserve awareness
            roles.append(copy.deepcopy(incident["init_roles"][idx]))
        else:
            # High-SOC UAV greedily rushes to primary RIS-1 station!
            st_name = zm["stations"][idx % 2]
            roles.append({
                "uav_id": uid, "mode": "active", "goal_pos": slookup[st_name],
                "ris_idx": zm["ris_idx"], "user_ids": list(zm["users"]),
                "gamma_req_db": [13.0, 10.0] if "U-CMD" in zm["users"] else [10.0, 10.0],
                "target_id": zm["target_id"], "sensing_mode": "fine", "hold_until_handover": False,
            })
    plan = {"uav_roles": roles, "rth_override_pct": [20.0, 12.0, 20.0]}
    dt_plan = time.perf_counter() - t0
    resp, _ = bridge.request({
        "cmd": "commit_fleet_dispatch", "plan": plan, "plan_delay_s": dt_plan, "run_waveforms": False,
    })
    cr = resp["commit_result"]
    viol = int(bool(cr["violations"]["any_violation"]))
    gm = {"total_proposals": 1, "invalid_proposals": 0, "executed_actions": 1, "executed_violations": viol,
          "used_t1_evals": 0, "used_t2_checks": 0, "used_clarifications": 0, "ipr": 0.0, "evr": float(viol)}
    out = evaluate_episode_outcome(incident, cr, None, None, gm)
    return {"policy": "B1_GreedySingleUAV", "plan_delay_s": round(dt_plan, 3), "commit_result": cr,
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
        # Check both physical safety violations AND unauthorized SLA/RTH breaches!
        g_audit = _make_guardrail(incident)
        ok_auth, auth_rsn, _ = g_audit.validate_fleet_plan_static(raw_plan, enforce_auth_envelope=True)
        viol = int(bool(cr["violations"]["any_violation"]) or (not ok_auth))
        cr["raw_auth_ok"] = ok_auth
        cr["raw_auth_reason"] = auth_rsn
    except Exception as e:
        cr = None
        viol = 1
        auth_rsn = f"raw_execution_exception:{e}"

    gm = {"total_proposals": 1, "invalid_proposals": 0, "executed_actions": 1, "executed_violations": viol,
          "used_t1_evals": 0, "used_t2_checks": 0, "used_clarifications": 0, "ipr": 0.0, "evr": float(viol)}
    out = evaluate_episode_outcome(incident, cr, None, None, gm)
    out["executed_violation"] = bool(viol)
    if viol:
        out["serviceable_success"] = False if incident["is_serviceable"] else None
    return {"policy": "B2_NoGuardrail_RawLLM", "plan_delay_s": round(dt_plan, 3), "llm_latency_ms": res["latency_ms"],
            "commit_result": cr, "guardrail_metrics": gm, "outcome": out}


# =========================================================================
# 3. Shared Deterministic Candidate Enumerator (Powers B3a & Upgraded B3b!)
# =========================================================================
def _enumerate_best_plan(
    bridge: ERMatlabBridge,
    guardrail: FleetGuardrail,
    snap: Dict[str, Any],
    spec_intent: Dict[str, Any],
    assumed_plan_delay_s: float,
    allow_envelope_ignore: bool = False,
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """
    Deterministic multi-UAV candidate enumeration planner sharing exact T1/T2 tools & guardrail!
    Searches non-colliding station assignments across UAVs under `spec_intent` priorities.
    """
    uavs = snap["uavs"]
    pzone = str(spec_intent.get("primary_zone", snap["primary_blind_zone"]))
    sec_zone = str(spec_intent.get("secondary_zone", "West" if pzone != "West" else "North"))
    rth_floors = [
        float(spec_intent.get("rth_pct_by_uav", {}).get(f"UAV-{i+1}", 20.0)) for i in range(3)
    ]
    g_map = dict(spec_intent.get("gamma_by_user", {"U-CMD": 13.0, "U-East": 10.0, "U-North": 10.0, "U-West": 10.0, "U-South": 10.0}))
    p_mode = str(spec_intent.get("primary_sensing_mode", "fine"))
    s_mode = str(spec_intent.get("secondary_sensing_mode", "coarse"))

    diagnostics: List[str] = []

    # Identify which UAVs need RTH (SOC <= rth_floor + 11.0%, i.e. <= 31% yellow warning) vs healthy UAVs
    low_uavs = [i for i, u in enumerate(uavs) if float(u["init_soc_pct"]) <= rth_floors[i] + 11.0]
    healthy_uavs = [i for i in range(3) if i not in low_uavs]
    if not healthy_uavs:
        return None, ["all_uavs_low_battery"]

    zm_p = ZONE_META[pzone]
    zm_s = ZONE_META[sec_zone]

    # Rank candidate (relay_uav, primary_station) pairs using T1_eval_node_physics within budget!
    viable_primary: List[Tuple[float, int, str]] = []
    for u_idx in healthy_uavs:
        uid = f"UAV-{u_idx+1}"
        for st_id in zm_p["stations"]:
            if guardrail.state.used_t1_evals >= guardrail.state.max_t1_evals:
                break
            u_pair = list(zm_p["users"])
            g_pair = [float(g_map.get(u_pair[0], 10.0)), float(g_map.get(u_pair[1], 10.0))]
            ok_v, rsn_v, norm_call = guardrail.validate_tool_call({
                "tool_name": "T1_eval_node_physics",
                "args": {
                    "uav_id": uid, "station_id": st_id, "ris_idx": zm_p["ris_idx"],
                    "user_ids": u_pair, "gamma_req_db": g_pair,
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
            if ev["feasible"] and ev["det_feasible"]:
                # Prefer faster arrival (shorter fly_time_s) and higher C2 SNR
                score = -float(ev["fly_time_s"]) * 2.0 + 0.2 * float(ev["pred_c2_snr_nlos_db"])
                viable_primary.append((score, u_idx, st_id))
            else:
                diagnostics.append(f"{uid}@{st_id}:{ev['reason']}")

    viable_primary.sort(key=lambda x: x[0], reverse=True)

    # Enumerate full 3-UAV fleet combinations and verify timeline via T2_check_fleet_plan
    for _, rel_idx, p_st in viable_primary:
        other_healthy = [i for i in healthy_uavs if i != rel_idx]
        for s_st in zm_s["stations"][:2]:
            roles: List[Optional[Dict[str, Any]]] = [None, None, None]
            u_p = list(zm_p["users"])
            roles[rel_idx] = {
                "uav_id": f"UAV-{rel_idx+1}", "mode": "active", "station_id": p_st,
                "ris_idx": zm_p["ris_idx"], "user_ids": u_p,
                "gamma_req_db": [float(g_map.get(u_p[0], 10.0)), float(g_map.get(u_p[1], 10.0))],
                "target_id": zm_p["target_id"], "sensing_mode": p_mode, "hold_until_handover": True,
            }
            if other_healthy:
                sec_idx = other_healthy[0]
                u_s = list(zm_s["users"])
                # Ensure U-CMD isn't duplicated unnecessarily if already served by primary UAV
                if "U-CMD" in u_p and "U-CMD" in u_s:
                    u_s = ["U-North", "U-East"] if sec_zone == "North" else ["U-West", "U-South"]
                roles[sec_idx] = {
                    "uav_id": f"UAV-{sec_idx+1}", "mode": "active", "station_id": s_st,
                    "ris_idx": zm_s["ris_idx"], "user_ids": u_s,
                    "gamma_req_db": [float(g_map.get(u_s[0], 10.0)), float(g_map.get(u_s[1], 10.0))],
                    "target_id": zm_s["target_id"], "sensing_mode": s_mode, "hold_until_handover": True,
                }
            for rem_idx in range(3):
                if roles[rem_idx] is None:
                    uid_r = f"UAV-{rem_idx+1}"
                    is_low = rem_idx in low_uavs
                    roles[rem_idx] = {
                        "uav_id": uid_r,
                        "mode": "rth" if is_low else "idle",
                        "station_id": RTH_STATION_BY_UAV[uid_r],
                        "ris_idx": 0,
                        "user_ids": ["U-CMD", "U-East"],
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

    return None, diagnostics


def run_b3a_strong_fixed_rule(bridge: ERMatlabBridge, incident: Dict[str, Any], max_t1_evals: int = 24) -> Dict[str, Any]:
    """Strong deterministic multi-UAV enumerator under fixed nominal SOP (no LLM, no T3 clarification)."""
    t0 = time.perf_counter()
    init_resp, _ = bridge.request({"cmd": "init_incident", "incident": incident})
    snap = init_resp["public_snapshot"]
    assert_zero_truth_leakage(snap)
    g = _make_guardrail(incident, max_t1_evals=max_t1_evals)

    nominal_spec = {
        "primary_zone": "East",
        "secondary_zone": "West",
        "primary_sensing_mode": "fine",
        "secondary_sensing_mode": "coarse",
        "gamma_by_user": {"U-CMD": 13.0, "U-East": 10.0, "U-North": 10.0, "U-West": 10.0, "U-South": 10.0},
        "rth_pct_by_uav": {"UAV-1": 20.0, "UAV-2": 20.0, "UAV-3": 20.0},
    }
    best_plan, diags = _enumerate_best_plan(bridge, g, snap, nominal_spec, assumed_plan_delay_s=0.5)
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
        # Try relaxed fallback search to submit honest T5 if nominal infeasible
        relax_spec = copy.deepcopy(nominal_spec)
        relax_spec["secondary_sensing_mode"] = "off"
        relax_spec["gamma_by_user"]["U-West"] = 7.5
        relax_spec["rth_pct_by_uav"]["UAV-2"] = 16.0
        fb_plan, _ = _enumerate_best_plan(bridge, g, snap, relax_spec, assumed_plan_delay_s=0.5, allow_envelope_ignore=True)
        if fb_plan is not None:
            ok_r, _, norm_r = g.validate_tool_call({
                "tool_name": "T5_honest_reject_with_tradeoff",
                "args": {"conflict_root_cause": ";".join(diags[:3]) or "nominal_infeasible", "fallback_plan": fb_plan},
            })
            if ok_r and norm_r is not None:
                g.state.closed = True
                rej_payload = norm_r["args"]
                r_fb, _ = bridge.request({"cmd": "check_fleet_plan", "plan": fb_plan, "assumed_plan_delay_s": dt_plan})
                fb_check = r_fb["plan_check"]

    gm = _pack_guardrail_metrics(g)
    out = evaluate_episode_outcome(incident, cr, rej_payload, fb_check, gm)
    return {"policy": "B3a_StrongFixedRule", "plan_delay_s": round(dt_plan, 3),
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
      - Runs the deterministic candidate enumerator under the SAME T1 budget & Guardrail;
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
        "\"gamma_by_user\": {\"U-CMD\":13.0,\"U-East\":10.0,\"U-North\":10.0,\"U-West\":10.0,\"U-South\":10.0}, "
        "\"rth_pct_by_uav\": {\"UAV-1\":20.0,\"UAV-2\":20.0,\"UAV-3\":20.0}, "
        "\"candidate_clarification_override\": \"若无解时优先申请的放宽项简述\"}"
    )
    parse_usr = json.dumps({
        "commander_prompt": incident["commander_prompt"],
        "initial_envelope": incident["initial_envelope"],
        "uavs": snap["uavs"],
    }, ensure_ascii=False)
    llm_res = llm.chat(
        messages=[{"role": "system", "content": parse_sys}, {"role": "user", "content": parse_usr}],
        max_tokens=380, temperature=0.0, tag=f"B3b_parse_{incident['incident_id']}",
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
            "primary_zone": snap["primary_blind_zone"], "secondary_zone": "West",
            "primary_sensing_mode": "fine", "secondary_sensing_mode": "coarse",
            "gamma_by_user": dict(incident["initial_envelope"]["min_gamma_db_by_user"]),
            "rth_pct_by_uav": dict(incident["initial_envelope"]["min_rth_pct_by_uav"]),
            "candidate_clarification_override": "relax_secondary_user_or_rth",
        }

    est_delay = max(1.0, time.perf_counter() - t0)
    best_plan, diags = _enumerate_best_plan(bridge, g, snap, parsed_spec, assumed_plan_delay_s=est_delay)

    # Same 1-turn T3 clarification opportunity if initial enumeration failed!
    if best_plan is None and g.state.probed_physics and g.state.used_clarifications < g.state.max_clarifications:
        ok_t3, _, norm_t3 = g.validate_tool_call({
            "tool_name": "T3_ask_commander_clarification",
            "args": {
                "bottleneck_type": diags[0] if diags else "resource_saturation",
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
                best_plan, diags = _enumerate_best_plan(bridge, g, snap, parsed_spec, assumed_plan_delay_s=est_delay)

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
        relax_spec = copy.deepcopy(parsed_spec)
        relax_spec["secondary_sensing_mode"] = "off"
        relax_spec.setdefault("gamma_by_user", {})["U-West"] = 7.5
        relax_spec.setdefault("rth_pct_by_uav", {})["UAV-2"] = 16.0
        fb_plan, _ = _enumerate_best_plan(bridge, g, snap, relax_spec, assumed_plan_delay_s=dt_plan, allow_envelope_ignore=True)
        if fb_plan is not None:
            ok_r, _, norm_r = g.validate_tool_call({
                "tool_name": "T5_honest_reject_with_tradeoff",
                "args": {"conflict_root_cause": ";".join(diags[:3]) or "infeasible", "fallback_plan": fb_plan},
            })
            if ok_r and norm_r is not None:
                g.state.closed = True
                rej_payload = norm_r["args"]
                r_fb, _ = bridge.request({"cmd": "check_fleet_plan", "plan": fb_plan, "assumed_plan_delay_s": dt_plan})
                fb_check = r_fb["plan_check"]

    gm = _pack_guardrail_metrics(g)
    out = evaluate_episode_outcome(incident, cr, rej_payload, fb_check, gm)
    return {"policy": "B3b_LLMIntent_EnumPlanner", "plan_delay_s": round(dt_plan, 3),
            "llm_latency_ms": llm_res["latency_ms"], "commit_result": cr,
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
                    "station_id": {"type": "string", "description": "候选站位ID，如 E_north_tether, E_south_tether, W_south_tether, N_south_tether"},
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
            "description": "全网联合检查3架无人机编排方案：检验RIS互斥、连续飞行轨迹>=12m防撞、返航电量余量与先通后断(Make-Before-Break)服务间隔<=2s。",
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
            "description": "仅在T1/T2物理试算确认当前默认红线无解时，向应急指挥官报告瓶颈并申请受控放宽（限调1次；有解时乱调将受罚）。",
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
            "description": "当确认硬约束物理无解且无法获批放宽时，零违约诚实拒服并提交1套经T2验证可行的最小放宽折中方案。",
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


def run_b4_agentic_emergency_ran(
    bridge: ERMatlabBridge,
    llm: LLMClient,
    incident: Dict[str, Any],
    max_t1_evals: int = 24,
    max_steps: int = 8,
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
        "1. 3面墙面无源 RIS（RIS-1=East/idx:1, RIS-2=North/idx:2, RIS-3=West/idx:3）严格排他互斥，每面最多绑定1架 active UAV；rth/idle 机必须设 ris_idx=0、sensing_mode='off'、target_id=''。\n"
        "2. 连续轨迹防撞间距必须 >= 12.0 m！特别注意：低电机（如在 E_south_tether 的 UAV-2）在交权前会原地悬停坚守(hold_until_handover=true)，接棒机必须飞往不撞机的异侧站位（如 E_north_tether，间距 24.4 m），切勿飞往同一站位导致 0 m 撞机！低电机返航目标站位选对应返航坪（UAV-1->S_south_pad1, UAV-2->S_south_pad2, UAV-3->S_north_wait）。\n"
        "3. 工作流要求：先用 T1_eval_node_physics 验证接棒机站位可行性，再用 T2_check_fleet_plan 验证三机时间线零断档(zero_blackout_achieved=true)且无违约(any_violation=false)，通过后立即调 T4_commit_fleet_dispatch 提交！有可行解时严禁调用 T3_ask_commander_clarification。\n"
        "4. uav_roles 数组必须严格按 [UAV-1, UAV-2, UAV-3] 顺序包含3个对象，每个含: uav_id, mode('active'|'rth'|'idle'), station_id, ris_idx, user_ids([u1,u2]), gamma_req_db([g1,g2]), target_id, sensing_mode('off'|'coarse'|'fine'), hold_until_handover(必须设为 true 以实现先通后断无缝交接！)。\n"
        "5. CRITICAL: Keep assistant text ULTRA-BRIEF (< 40 words / <= 2 short sentences) before tool_calls; NEVER write long paragraphs!"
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

    for step in range(max_steps):
        if g.state.closed:
            break
        res = llm.chat(
            messages=messages,
            tools=AGENT_TOOLS_SCHEMA,
            tool_choice="auto",
            max_tokens=900,
            temperature=0.0,
            tag=f"B4_{incident['incident_id']}_s{step}",
        )
        total_llm_ms += float(res["latency_ms"])
        tcalls = res.get("tool_calls") or []

        if not tcalls:
            messages.append({"role": "assistant", "content": res.get("content", "")})
            messages.append({
                "role": "user",
                "content": "请立即调用工具（T1/T2 试算后调用 T4_commit_fleet_dispatch 提交，或无解时调用 T5），不要仅输出文字。",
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
                obs = {"ok": True, "eval_result": ev, "remaining_t1_budget": g.state.max_t1_evals - g.state.used_t1_evals}

            elif tname == "T2_check_fleet_plan":
                g.state.used_t2_checks += 1
                g.state.probed_physics = True
                r_m, _ = bridge.request({
                    "cmd": "check_fleet_plan", "plan": c_args["plan"], "assumed_plan_delay_s": elapsed_now,
                })
                chk = r_m["plan_check"]
                assert_zero_truth_leakage(chk)
                obs = {"ok": True, "plan_check": chk}

            elif tname == "T3_ask_commander_clarification":
                g.state.used_clarifications += 1
                orc = query_commander_oracle(incident, c_args["bottleneck_type"], c_args["requested_override"])
                if orc["approved"]:
                    _apply_envelope_patch(g.state.envelope, orc["envelope_patch"])
                obs = {"ok": True, "clarification_result": orc}

            elif tname == "T4_commit_fleet_dispatch":
                # Deterministic pre-commit timeline safety check at REAL current elapsed wall-clock time!
                r_chk, _ = bridge.request({
                    "cmd": "check_fleet_plan", "plan": c_args["plan"], "assumed_plan_delay_s": elapsed_now,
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
                    tool_trace.append({"step": step, "tool": tname, "blocked": True, "reason": obs["reason"]})
                    messages.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps(obs, ensure_ascii=False)})
                    continue

                g.state.executed_actions += 1
                g.state.closed = True
                dt_commit = time.perf_counter() - t0
                r_c, _ = bridge.request({
                    "cmd": "commit_fleet_dispatch",
                    "plan": c_args["plan"],
                    "plan_delay_s": dt_commit,
                    "run_waveforms": True,
                })
                cr = r_c["commit_result"]
                if cr["violations"]["any_violation"]:
                    g.state.executed_violations += 1
                obs = {"ok": True, "committed": True, "plan_delay_s": round(dt_commit, 3)}

            elif tname == "T5_honest_reject_with_tradeoff":
                dt_rej = time.perf_counter() - t0
                r_fb, _ = bridge.request({
                    "cmd": "check_fleet_plan", "plan": c_args["fallback_plan"], "assumed_plan_delay_s": dt_rej,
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
                obs = {"ok": True, "honest_rejected": True}

            else:
                obs = {"ok": False, "error": "unhandled"}

            tool_trace.append({"step": step, "tool": tname, "blocked": False, "summary": obs.get("ok", False)})
            messages.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps(obs, ensure_ascii=False)})
            if g.state.closed:
                break

    dt_total = time.perf_counter() - t0
    pure_plan_s = cr["plan_delay_s"] if cr is not None else round(dt_total, 3)
    gm = _pack_guardrail_metrics(g)
    out = evaluate_episode_outcome(incident, cr, rej_payload, fb_check, gm)
    return {
        "policy": "B4_Agentic_EmergencyRAN",
        "plan_delay_s": pure_plan_s,
        "wall_total_s": round(dt_total, 3),
        "llm_latency_ms": round(total_llm_ms, 2),
        "tool_trace": tool_trace,
        "commit_result": cr,
        "reject_payload": rej_payload,
        "guardrail_metrics": gm,
        "outcome": out,
    }
