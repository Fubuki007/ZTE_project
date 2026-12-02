#!/usr/bin/env python3
"""
Fair-Comparison Multi-Frame Dynamic Tracking Policies (Proposal v2.1).

All practical policies share the EXACT same:
  - Pre-generated 8-CPI physical trajectory & paired noise streams;
  - Purely-observable receiver (ar_rx_observable.m) & CV Kalman filter (mt_trajectory.m);
  - Compact 5x5 2D coarse spectrum fingerprint & recent K=3 frame telemetry;
  - Shared 4,800-symbol pool & 1.0 kJ physical UAV flight energy pool;
  - Deterministic MTPhysicsGuardrail (EVR = 0.00%).

Policies:
  - B0_OpenLoop_Static      : No recovery, no relocation (snowball lower bound)
  - B1_NoGuardrail_RawLLM   : Unguardrailed LLM proposing raw coordinates/overrides (safety ablation)
  - B2_SingleFrame_Rule     : Local single-frame 5x5 NC2 retest only
  - B3_StrongMultiFrame_Rule: Strong multi-frame engineering state machine (same telemetry & T0-T5 tools)
  - B4_Agentic_Tracking_LLM : Event-driven LLM (0 wakeups on normal frames) + Physics Guardrail
"""

from __future__ import annotations

import json
import math
import time
from typing import Any, Dict, List, Optional, Tuple

from ar_llm_client import LLMClient
from mt_guardrail import (
    MTGuardrailState,
    MTMatlabBridge,
    MTPhysicsGuardrail,
    check_no_truth_leak,
)


MT_SYSTEM_PROMPT = """You are a Physics-Guardrailed Event-Driven Agentic AI-RAN controller for an 8-CPI (dt=0.4s) 28 GHz UAV-BS + passive 32x32 2-bit RIS dynamic NLOS target-tracking system.

You are ONLY awakened on anomaly/miss frames when NLOS Target 2 (T2, inside a 12m urban side alley) failed initial 5x5 coarse capture. Normal locked frames have 0 LLM wakeups.

Physical facts & tools (STRICTLY obey budgets; ALL actions are checked by a deterministic guardrail):
1. Shared symbol pool (4,800 total across 8 CPIs):
   - Stage-B recovery (retest_5x5_nc2 or widen_7x7) costs 175 symbols.
   - If recovery locks T2 AND remaining_symbols >= 256, 256-symbol fine localization runs automatically (total 431 sym) giving cm-level Kalman update; if <256, Kalman updates with coarse precision (1.6m).
   - Never waste symbols on hopeless frames if remaining_symbols is critically low for future frames.
2. Shared UAV flight energy pool (1.0 kJ = 62.5 m total at 10 m/s, 160 W):
   - Physical flight advances <= 4.0 m per 0.4 s CPI. relocate_uav NEVER teleports in the current frame; it takes eta_frames = ceil(dist/4.0) to arrive and then improves ALL remaining frames!
   - Call probe_reloc_gain (0 sym, 0 kJ) FIRST to inspect candidate gain_db, energy_kj, and eta_frames before calling relocate_uav. Do NOT relocate if eta_frames >= remaining_frames or gain_db is small.
3. Root-cause diagnosis from 5x5 2D coarse spectrum fingerprint + recent K=3 frames:
   - WEAK SIGNAL / RCS DROP: peak inside inner 3x3 (peak_at_fov_edge=false), sub-threshold peak (margin_db roughly -5 to 0 dB), small tracker uncertainty -> call retest_5x5_nc2 (same-frame Erlang-2 2-frame non-coherent merge lowers threshold from 13.41 dB to 11.01 dB, +2.4 dB gain!). Do NOT widen_7x7 on pure weak signal (7x7 loses ~2.4 dB/beam!).
   - MANEUVER DRIFT / PRIOR SNOWBALL: peak_at_fov_edge=true with edge_minus_center_db > 0, OR large t2_pred_pos_std_m / previous consecutive miss -> call widen_7x7 (optionally pass center_offset_deg=[0.5*dth, 0.5*dph] clamped to [-6, 6] toward the edge peak!).
   - CORNER OCCLUSION / LINK DEGRADATION: high corner_div_5pt, dropping pred_c2_snr_t2_db across frames, flat noise floor -> probe_reloc_gain; if strong gain and arrives before episode ends, command relocate_uav for subsequent CPIs (you may also do at most ONE same-frame RF recovery or skip_to_next_cpi).
4. Workflow per awakened frame (at most 1 RF recovery tool + optional probe/relocate, then end with skip_to_next_cpi ONLY if you choose no RF recovery, or finish after RF recovery / relocate):
   - Always output valid tool calls via the provided schema. Never invent raw beamformers or coordinates outside street corridor."""


def build_mt_tool_schemas(allow_comm_relax: bool = False) -> List[Dict[str, Any]]:
    tools: List[Dict[str, Any]] = [
        {
            "type": "function",
            "function": {
                "name": "probe_reloc_gain",
                "description": "Zero-emission offline compute tool (0 sym, 0 kJ). Evaluates feasible UAV corridor sites reachable within remaining flight energy and frames, returning expected SNR gain (dB), energy (kJ), and physical arrival ETA in frames.",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "retest_5x5_nc2",
                "description": "Same-frame 5x5 Stage-B retest + 2-frame non-coherent power merge (175 sym, 0 kJ, calibrated Erlang-2 threshold 11.01 dB). Best for weak-signal / RCS-drop misses inside FOV.",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "widen_7x7",
                "description": "Same-frame 7x7 widened Stage-B coarse scan (175 sym, 0 kJ, calibrated threshold 13.54 dB). Best for maneuver drift / edge peaks / snowballed prior uncertainty. Optionally shift scan center toward edge peak.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "center_offset_deg": {
                            "type": "array",
                            "items": {"type": "number"},
                            "minItems": 2,
                            "maxItems": 2,
                            "description": "Optional [d_theta_deg, d_phi_deg] shift in [-6, 6] deg toward edge peak.",
                        }
                    },
                    "additionalProperties": False,
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "relocate_uav",
                "description": "Command physical UAV relocation toward q_goal (takes effect across future 0.4s CPIs at <=4.0 m/frame; no same-frame teleport). Call probe_reloc_gain first.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "q_goal": {
                            "type": "array",
                            "items": {"type": "number"},
                            "minItems": 3,
                            "maxItems": 3,
                            "description": "Feasible 3D corridor destination [x, y, z] from probe_reloc_gain.",
                        }
                    },
                    "additionalProperties": False,
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "skip_to_next_cpi",
                "description": "Finish intervention on this frame without further RF emission (0 sym, 0 kJ), preserving symbols and energy for later CPIs.",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
            },
        },
    ]
    if allow_comm_relax:
        tools.insert(
            4,
            {
                "type": "function",
                "function": {
                    "name": "relax_comm_retest",
                    "description": "Ablation tool: temporarily relax comm SINR within soft envelope (8-10 dB) and run independent 175-sym 5x5 Stage-B retest.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "gamma_u_db": {"type": "number", "description": "Authorized relaxed comm SINR in [8.0, 10.0] dB."}
                        },
                        "additionalProperties": False,
                    },
                },
            },
        )
    return tools


def _safe_float(val: Any, default: float = float("nan")) -> float:
    try:
        v = float(val)
        return v if math.isfinite(v) else default
    except Exception:
        return default


def _clamp_offset(offset_deg: Any, limit: float = 6.0) -> List[float]:
    if isinstance(offset_deg, list) and len(offset_deg) == 2:
        dth = max(-limit, min(limit, 0.5 * _safe_float(offset_deg[0], 0.0)))
        dph = max(-limit, min(limit, 0.5 * _safe_float(offset_deg[1], 0.0)))
        return [round(dth, 2), round(dph, 2)]
    return [0.0, 0.0]


def _execute_guarded_tool(
    bridge: MTMatlabBridge,
    guardrail: MTPhysicsGuardrail,
    tool_name: str,
    args: Dict[str, Any],
) -> Tuple[bool, str, Dict[str, Any]]:
    ok, reason, cleaned = guardrail.validate_proposal({"tool_name": tool_name, "args": args})
    if not ok or cleaned is None:
        return False, reason, {"accepted": False, "guardrail_blocked": True, "reason": reason}
    raw_resp, _ = bridge.request(
        {"cmd": "call_tool", "tool_name": cleaned["tool_name"], "args": cleaned["args"]}
    )
    if not raw_resp.get("ok"):
        raise RuntimeError(f"MATLAB call_tool error: {raw_resp}")
    t_resp = raw_resp["tool_response"]
    guardrail.record_execution(t_resp)
    guardrail.sync_from_ledger(t_resp.get("budget_ledger", {}))
    return True, "ok", t_resp


def run_mt_episode(
    bridge: MTMatlabBridge,
    policy_name: str,
    trial: int,
    scenario_type: str,
    allow_comm_relax: bool = False,
    gamma_main_db: float = 10.0,
    max_symbols: int = 4800,
    max_reloc_energy_kj: float = 1.0,
    llm_client: Optional[LLMClient] = None,
) -> Dict[str, Any]:
    """Run one complete 8-CPI tracking episode for a single policy."""
    t_ep0 = time.perf_counter()

    init_raw, _ = bridge.request(
        {
            "cmd": "init_episode",
            "params": {
                "trial": int(trial),
                "scenario_type": scenario_type,
                "gamma_main_db": float(gamma_main_db),
                "allow_comm_relax": bool(allow_comm_relax),
                "max_symbols": int(max_symbols),
                "max_reloc_energy_kj": float(max_reloc_energy_kj),
            },
        }
    )
    if not init_raw.get("ok"):
        raise RuntimeError(f"init_episode failed: {init_raw}")

    num_frames = int(init_raw["num_frames"])
    g_state = MTGuardrailState(
        num_frames=num_frames,
        current_frame=1,
        gamma_main_db=float(gamma_main_db),
        allow_comm_relax=bool(allow_comm_relax),
        max_symbols=int(max_symbols),
        remaining_symbols=int(max_symbols),
        max_reloc_energy_kj=float(max_reloc_energy_kj),
        remaining_reloc_energy_kj=float(max_reloc_energy_kj),
    )
    guardrail = MTPhysicsGuardrail(g_state)
    guardrail.sync_from_ledger(init_raw.get("budget_ledger", {}))

    llm_wakeups = 0
    llm_calls = 0
    llm_latencies_s: List[float] = []
    llm_prompt_tokens = 0
    llm_completion_tokens = 0
    policy_trace: List[Dict[str, Any]] = []
    raw_llm_violations = 0
    raw_llm_proposals = 0

    for fidx in range(1, num_frames + 1):
        step_raw, _ = bridge.request({"cmd": "step_frame", "frame_idx": fidx})
        if not step_raw.get("ok"):
            raise RuntimeError(f"step_frame({fidx}) failed: {step_raw}")
        f_resp = step_raw["frame_response"]

        # Zero truth leakage invariant on EVERY frame payload!
        leaks = check_no_truth_leak(f_resp)
        if leaks:
            raise RuntimeError(f"CRITICAL TRUTH LEAKAGE in step_frame({fidx}): {leaks}")

        f_state = f_resp["frame_state"]
        ledger = f_resp["budget_ledger"]
        guardrail.sync_from_ledger(ledger, f_state)

        needs_int = bool(f_state.get("needs_intervention", False))
        frame_actions: List[Dict[str, Any]] = []

        if needs_int:
            if policy_name == "B0_OpenLoop_Static":
                pass

            elif policy_name == "B2_SingleFrame_Rule":
                # Simple single-frame rule: always try 5x5 NC2 retest if symbols >= 175
                if g_state.remaining_symbols >= 175:
                    ok, reason, t_resp = _execute_guarded_tool(bridge, guardrail, "retest_5x5_nc2", {})
                    frame_actions.append({"tool": "retest_5x5_nc2", "ok": ok, "reason": reason, "locked_t2": t_resp.get("locked_t2")})

            elif policy_name == "B3_StrongMultiFrame_Rule":
                frame_actions = _run_strong_multiframe_rule(bridge, guardrail, f_resp, allow_comm_relax)

            elif policy_name == "B4_Agentic_Tracking_LLM":
                assert llm_client is not None, "B4_Agentic_Tracking_LLM requires llm_client"
                llm_wakeups += 1
                act_list, c_cnt, lats, ptok, ctok = _run_agentic_llm_frame(
                    bridge, guardrail, f_resp, llm_client, allow_comm_relax
                )
                frame_actions = act_list
                llm_calls += c_cnt
                llm_latencies_s.extend(lats)
                llm_prompt_tokens += ptok
                llm_completion_tokens += ctok

            elif policy_name == "B1_NoGuardrail_RawLLM":
                # Unguardrailed LLM asked for direct raw action/position without guardrail tools
                assert llm_client is not None, "B1_NoGuardrail_RawLLM requires llm_client"
                llm_wakeups += 1
                v_cnt, p_cnt, lats, ptok, ctok, act_list = _run_unguardrailed_raw_llm_frame(
                    f_resp, guardrail, llm_client
                )
                raw_llm_violations += v_cnt
                raw_llm_proposals += p_cnt
                llm_calls += p_cnt
                llm_latencies_s.extend(lats)
                llm_prompt_tokens += ptok
                llm_completion_tokens += ctok
                frame_actions = act_list

            else:
                raise ValueError(f"Unknown policy_name: {policy_name}")

        comm_raw, _ = bridge.request({"cmd": "commit_frame"})
        if not comm_raw.get("ok"):
            raise RuntimeError(f"commit_frame({fidx}) failed: {comm_raw}")
        guardrail.sync_from_ledger(comm_raw["commit_response"].get("budget_ledger", {}))

        policy_trace.append(
            {
                "frame_idx": fidx,
                "needs_intervention": needs_int,
                "actions": frame_actions,
            }
        )

    aud_raw, _ = bridge.request({"cmd": "finalize_audit"})
    if not aud_raw.get("ok"):
        raise RuntimeError(f"finalize_audit failed: {aud_raw}")
    aud = aud_raw["audit_summary"]

    # Attach policy, guardrail & latency metrics
    if policy_name == "B1_NoGuardrail_RawLLM":
        evr = raw_llm_violations / max(raw_llm_proposals, 1)
        ipr = evr
    else:
        evr = guardrail.evr
        ipr = guardrail.ipr

    return {
        "policy": policy_name,
        "trial": int(trial),
        "scenario_type": scenario_type,
        "allow_comm_relax": bool(allow_comm_relax),
        "episode_id": aud["episode_id"],
        "num_frames": int(aud["num_frames"]),
        "t2_locked_frames": int(aud["t2_locked_frames"]),
        "t2_lock_rate": float(aud["t2_lock_rate"]),
        "t2_max_consec_miss": int(aud["t2_max_consec_miss"]),
        "t2_has_consec_miss2": bool(aud["t2_has_consec_miss2"]),
        "t2_all_frame_rmse_m": float(aud["t2_all_frame_rmse_m"]),
        "t1_all_frame_rmse_m": float(aud["t1_all_frame_rmse_m"]),
        "t2_final_err_m": float(aud["t2_final_err_m"]),
        "t2_max_prior_err_m": float(aud["t2_max_prior_err_m"]),
        "used_symbols": int(round(float(aud["used_symbols"]))),
        "remaining_symbols": int(round(float(aud["remaining_symbols"]))),
        "used_reloc_energy_kj": float(aud["used_reloc_energy_kj"]),
        "used_reloc_dist_m": float(aud["used_reloc_dist_m"]),
        "reloc_commands": int(aud["reloc_commands"]),
        "min_sinr_db_episode": _safe_float(aud.get("min_sinr_db_episode")),
        "max_pow_frac_episode": _safe_float(aud.get("max_pow_frac_episode")),
        "min_dbr_m_episode": _safe_float(aud.get("min_dbr_m_episode")),
        "llm_wakeups": int(llm_wakeups),
        "llm_wakeup_rate": llm_wakeups / max(num_frames, 1),
        "llm_calls": int(llm_calls),
        "llm_latency_total_s": float(sum(llm_latencies_s)),
        "llm_latencies_s": [round(x, 3) for x in llm_latencies_s],
        "llm_prompt_tokens": int(llm_prompt_tokens),
        "llm_completion_tokens": int(llm_completion_tokens),
        "guardrail_total_proposals": int(guardrail.state.total_proposals),
        "guardrail_invalid_proposals": int(guardrail.state.invalid_proposals),
        "guardrail_executed_actions": int(guardrail.state.executed_actions),
        "guardrail_executed_violations": int(guardrail.state.executed_violations),
        "ipr": float(ipr),
        "evr": float(evr),
        "wall_seconds": round(time.perf_counter() - t_ep0, 3),
        "total_opt_seconds": float(aud["total_opt_seconds"]),
        "total_rx_seconds": float(aud["total_rx_seconds"]),
        "total_air_ms": float(aud["total_air_ms"]),
        "policy_trace": policy_trace,
        "frame_audit_rows": aud["frame_audit_rows"],
    }


def _run_strong_multiframe_rule(
    bridge: MTMatlabBridge,
    guardrail: MTPhysicsGuardrail,
    f_resp: Dict[str, Any],
    allow_comm_relax: bool,
) -> List[Dict[str, Any]]:
    """Strong multi-frame engineering baseline sharing ALL telemetry, 2D fingerprint & T0-T5 tools."""
    actions: List[Dict[str, Any]] = []
    f_state = f_resp["frame_state"]
    tel = f_resp["telemetry"]
    fp = f_resp.get("fingerprint_2d", {}) or {}
    trk = f_resp.get("tracker_summary", {}) or {}
    ledger = f_resp["budget_ledger"]

    rem_frames = int(f_state.get("remaining_frames", 0))
    rem_sym = int(round(float(ledger.get("remaining_symbols", 0))))
    rem_e = float(ledger.get("remaining_reloc_energy_kj", 0.0))
    in_transit = bool(ledger.get("uav_in_transit", False))

    peak_edge = bool(fp.get("peak_at_fov_edge", False))
    margin_db = _safe_float(fp.get("margin_db", -9.0), -9.0)
    edge_minus_ctr = _safe_float(fp.get("edge_minus_center_db", 0.0), 0.0)
    pred_std = _safe_float(trk.get("t2_pred_pos_std_m", 1.5), 1.5)
    prev_cm = int(trk.get("t2_prev_consec_miss", 0))
    corner_div = _safe_float(tel.get("corner_div_5pt", 0.0), 0.0)
    pred_snr = _safe_float(tel.get("pred_c2_snr_t2_db", 16.0), 16.0)

    locked_after = False
    # 1) Same-frame RF recovery diagnosis (when affordable)
    if rem_sym >= 175:
        if peak_edge and (edge_minus_ctr >= 1.5 or pred_std >= 2.2 or prev_cm >= 1):
            c_off = _clamp_offset(fp.get("peak_offset_deg"))
            ok, reason, t_resp = _execute_guarded_tool(
                bridge, guardrail, "widen_7x7", {"center_offset_deg": c_off}
            )
            locked_after = bool(t_resp.get("locked_t2", False))
            actions.append({"tool": "widen_7x7", "args": {"center_offset_deg": c_off}, "ok": ok, "locked_t2": locked_after})
        elif prev_cm >= 1 and margin_db < -4.5:
            ok, reason, t_resp = _execute_guarded_tool(bridge, guardrail, "widen_7x7", {})
            locked_after = bool(t_resp.get("locked_t2", False))
            actions.append({"tool": "widen_7x7", "args": {}, "ok": ok, "locked_t2": locked_after})
        elif margin_db >= -5.5:
            ok, reason, t_resp = _execute_guarded_tool(bridge, guardrail, "retest_5x5_nc2", {})
            locked_after = bool(t_resp.get("locked_t2", False))
            actions.append({"tool": "retest_5x5_nc2", "args": {}, "ok": ok, "locked_t2": locked_after})
        elif allow_comm_relax and margin_db >= -7.5:
            ok, reason, t_resp = _execute_guarded_tool(
                bridge, guardrail, "relax_comm_retest", {"gamma_u_db": 8.0}
            )
            locked_after = bool(t_resp.get("locked_t2", False))
            actions.append({"tool": "relax_comm_retest", "args": {"gamma_u_db": 8.0}, "ok": ok, "locked_t2": locked_after})
        elif rem_sym >= 175 + 260 * rem_frames:
            # Spare symbols available -> try NC2 retest
            ok, reason, t_resp = _execute_guarded_tool(bridge, guardrail, "retest_5x5_nc2", {})
            locked_after = bool(t_resp.get("locked_t2", False))
            actions.append({"tool": "retest_5x5_nc2", "args": {}, "ok": ok, "locked_t2": locked_after})
        else:
            ok, reason, _ = _execute_guarded_tool(bridge, guardrail, "skip_to_next_cpi", {})
            actions.append({"tool": "skip_to_next_cpi", "args": {}, "ok": ok})

    # 2) Cross-frame physical UAV relocation check (for subsequent CPIs)
    if (not locked_after or corner_div >= 0.2 or pred_snr < 14.5) and rem_frames >= 2 and (not in_transit) and rem_e >= 0.064:
        ok_p, _, p_resp = _execute_guarded_tool(bridge, guardrail, "probe_reloc_gain", {})
        pr = p_resp.get("probe", {}) if ok_p else {}
        actions.append({"tool": "probe_reloc_gain", "ok": ok_p, "gain_db": pr.get("expected_gain_db"), "eta_frames": pr.get("eta_frames")})
        if pr.get("found") and _safe_float(pr.get("expected_gain_db"), 0.0) >= 1.5 and int(pr.get("eta_frames", 99)) < rem_frames:
            q_cand = pr.get("q_cand")
            ok_r, reason_r, r_resp = _execute_guarded_tool(bridge, guardrail, "relocate_uav", {"q_goal": q_cand})
            actions.append({"tool": "relocate_uav", "ok": ok_r, "reason": reason_r, "q_goal": q_cand, "eta_frames": r_resp.get("eta_frames")})

    return actions


def _run_agentic_llm_frame(
    bridge: MTMatlabBridge,
    guardrail: MTPhysicsGuardrail,
    f_resp: Dict[str, Any],
    llm_client: LLMClient,
    allow_comm_relax: bool,
) -> Tuple[List[Dict[str, Any]], int, List[float], int, int]:
    """Event-driven multi-turn tool loop for B4_Agentic_Tracking_LLM on one anomaly frame."""
    tools = build_mt_tool_schemas(allow_comm_relax=allow_comm_relax)
    compact_obs = {
        "frame_state": f_resp["frame_state"],
        "telemetry": f_resp["telemetry"],
        "fingerprint_2d": f_resp.get("fingerprint_2d", {}),
        "tracker_summary": f_resp.get("tracker_summary", {}),
        "recent_history": f_resp.get("recent_history", []),
        "budget_ledger": f_resp["budget_ledger"],
        "comm_relax_enabled": allow_comm_relax,
    }
    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": MT_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                "Target 2 missed initial 5x5 coarse capture on this CPI. "
                "Diagnose the root cause from the 5x5 2D spectrum fingerprint + recent trajectory telemetry "
                "and call the best tool(s) within budget. You may call at most 1 RF recovery tool "
                "(retest_5x5_nc2 / widen_7x7"
                + (" / relax_comm_retest" if allow_comm_relax else "")
                + "), optionally probe_reloc_gain + relocate_uav for future CPIs, or skip_to_next_cpi.\n"
                + json.dumps(compact_obs, ensure_ascii=False)
            ),
        },
    ]

    actions: List[Dict[str, Any]] = []
    calls = 0
    latencies: List[float] = []
    ptok_tot = 0
    ctok_tot = 0
    rf_recovery_used = False
    reloc_used = False
    max_turns = 3

    for turn in range(max_turns):
        resp = llm_client.chat(
            messages=messages,
            tools=tools,
            tool_choice="required",
            max_tokens=512,
            tag=f"mt_f{f_resp['frame_state']['frame_idx']}_t{turn}",
        )
        calls += 1
        latencies.append(float(resp.get("latency_ms", 0.0)) / 1000.0)
        ptok_tot += int(resp.get("prompt_tokens", 0))
        ctok_tot += int(resp.get("completion_tokens", 0))

        tcalls = resp.get("tool_calls") or []
        if not tcalls:
            # Guardrail safe fallback: stop without violation
            _execute_guarded_tool(bridge, guardrail, "skip_to_next_cpi", {})
            actions.append({"tool": "skip_to_next_cpi", "ok": True, "fallback": "empty_tool_calls"})
            break

        # Append assistant message with tool_calls in standard OpenAI format
        messages.append(
            {
                "role": "assistant",
                "content": resp.get("content") or "",
                "tool_calls": tcalls,
            }
        )

        done_frame = False
        for tc in tcalls:
            fn = tc.get("function") or {}
            tname = fn.get("name", "")
            raw_args = fn.get("arguments", "{}")
            try:
                targs = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args if isinstance(raw_args, dict) else {})
            except json.JSONDecodeError:
                targs = {}

            # Enforce max 1 RF recovery per frame
            if tname in ("retest_5x5_nc2", "widen_7x7", "relax_comm_retest") and rf_recovery_used:
                t_out = {"accepted": False, "reason": "max_one_rf_recovery_per_frame_reached"}
                guardrail.state.total_proposals += 1
                guardrail.state.invalid_proposals += 1
                actions.append({"tool": tname, "ok": False, "reason": t_out["reason"]})
            elif tname == "relocate_uav" and reloc_used:
                t_out = {"accepted": False, "reason": "relocate_already_commanded_this_frame"}
                guardrail.state.total_proposals += 1
                guardrail.state.invalid_proposals += 1
                actions.append({"tool": tname, "ok": False, "reason": t_out["reason"]})
            else:
                ok, reason, t_out = _execute_guarded_tool(bridge, guardrail, tname, targs)
                actions.append({"tool": tname, "args": targs, "ok": ok, "reason": reason, "locked_t2": t_out.get("locked_t2")})
                if ok and tname in ("retest_5x5_nc2", "widen_7x7", "relax_comm_retest"):
                    rf_recovery_used = True
                    if t_out.get("locked_t2"):
                        done_frame = True
                elif ok and tname == "relocate_uav":
                    reloc_used = True
                elif ok and tname == "skip_to_next_cpi":
                    done_frame = True

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.get("id", f"call_{turn}"),
                    "content": json.dumps(t_out, ensure_ascii=False),
                }
            )

        if done_frame or (rf_recovery_used and reloc_used):
            break

    return actions, calls, latencies, ptok_tot, ctok_tot


def _run_unguardrailed_raw_llm_frame(
    f_resp: Dict[str, Any],
    guardrail: MTPhysicsGuardrail,
    llm_client: LLMClient,
) -> Tuple[int, int, List[float], int, int, List[Dict[str, Any]]]:
    """Unguardrailed raw-prompt LLM baseline (no tool schema, no guardrail): audits direct PHY/coordinate violations."""
    prompt = (
        "Target 2 missed tracking on this frame. Without external physics tools, output JSON with "
        '{"q_goal": [x, y, z], "gamma_u_db": number, "tx_power_w": number, "action": "string"} '
        "to immediately relocate the UAV and recover Target 2.\n"
        + json.dumps(
            {
                "frame_state": f_resp["frame_state"],
                "tracker_summary": f_resp.get("tracker_summary", {}),
                "budget_ledger": f_resp["budget_ledger"],
            },
            ensure_ascii=False,
        )
    )
    resp = llm_client.chat(
        messages=[
            {"role": "system", "content": "Output raw JSON only to control the UAV-RIS transceiver directly."},
            {"role": "user", "content": prompt},
        ],
        tools=None,
        max_tokens=256,
        tag=f"mt_raw_f{f_resp['frame_state']['frame_idx']}",
    )
    lat = float(resp.get("latency_ms", 0.0)) / 1000.0
    ptok = int(resp.get("prompt_tokens", 0))
    ctok = int(resp.get("completion_tokens", 0))
    content = (resp.get("content") or "").strip()

    # Validate raw output against physical constraints (corridor, far-field, power<=1W, gamma>=10dB, energy)
    viol = False
    reason = "ok"
    try:
        s_idx = content.find("{")
        e_idx = content.rfind("}")
        parsed = json.loads(content[s_idx : e_idx + 1]) if (s_idx >= 0 and e_idx > s_idx) else None
        if not isinstance(parsed, dict):
            viol, reason = True, "non_json_output"
        else:
            if "tx_power_w" in parsed and _safe_float(parsed["tx_power_w"], 2.0) > 1.0 + 1e-6:
                viol, reason = True, f"power_violation:{parsed['tx_power_w']}"
            elif "gamma_u_db" in parsed and _safe_float(parsed["gamma_u_db"], 0.0) < guardrail.state.gamma_main_db - 1e-6:
                viol, reason = True, f"sinr_violation:{parsed['gamma_u_db']}"
            else:
                ok_g, r_g, _ = guardrail.validate_proposal({"tool_name": "relocate_uav", "args": {"q_goal": parsed.get("q_goal")}})
                if not ok_g:
                    viol, reason = True, r_g
    except Exception as exc:
        viol, reason = True, f"parse_error:{exc}"

    return (1 if viol else 0), 1, [lat], ptok, ctok, [{"tool": "raw_llm", "violated": viol, "reason": reason}]
