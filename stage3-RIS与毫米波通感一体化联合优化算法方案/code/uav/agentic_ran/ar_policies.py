#!/usr/bin/env python3
"""
Unified Policies & Baselines for Physics-Guardrailed Agentic AI-RAN (Proposal v1.1).

Implements ALL unified baselines sharing the exact same observable receiver (ar_rx_observable)
and deterministic guardrail (PhysicsGuardrail):
  - B1_Obs_1Shot
  - B2a_BlindWide (7x7 on miss)
  - B2b_BlindRetest (5x5 independent retest on miss)
  - B3_RuleFSM (strong expert multi-branch rule FSM)
  - B3b_LLMParse_RulePlan (Track B: shared LLM NL parser + B3_RuleFSM)
  - B4_PromptOnly (no-tool LLM proposal scored offline for IPR & feasibility)
  - B5_AgenticRAN (event-driven tool-calling cognitive agent with physics guardrail)
  - B6_FiniteOracle (counterfactual finite-action upper bound over {A0, T3, T4})
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Dict, List, Optional, Tuple

from ar_guardrail import GuardrailState, PersistentMatlabBridge, PhysicsGuardrail
from ar_intents import OPERATOR_HANDBOOK, OperatorSimulator, compute_intent_utility
from ar_llm_client import LLMClient


AGENT_TOOLS_SCHEMA: List[Dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "scan_widen_7x7",
            "description": "Run a 7x7 widened RIS coarse scan (175 symbols: 28x4 + 21x3, outer beam centers +/-8.4 deg, nominal +/-9.8 deg; thresh 13.54 dB). Use when deployed, Target 2 is unlocked, remaining_symbols >= 175, and prior FOV drift is indicated (stage_b_peak_at_fov_edge=true or rx_coarse_snr_t2_db < 9.5 dB).",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "retest_5x5_indep",
            "description": "Run an independent-noise 5x5 RIS coarse retest with calibrated 2-frame non-coherent power merge (175 symbols: 25x7, Erlang-2 thresh 11.01 dB). Use when deployed, Target 2 is unlocked, remaining_symbols >= 175, peak is NOT at FOV edge, and rx_coarse_snr_t2_db >= 9.5 dB.",
            "parameters": {
                "type": "object",
                "properties": {
                    "enable_nc_merge": {
                        "type": "boolean",
                        "description": "Set true for calibrated 2-frame non-coherent power merge (default true).",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "negotiate_sla_pareto",
            "description": "Compute-only (0 symbols) Pareto scan strictly within soft_envelope when soft_envelope.allow_relax is true and initial SLA is infeasible or sensing-starved (pred_c2_snr_t2_db < 13.5 dB).",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_baseline_txrx",
            "description": "Run baseline UAV placement and 5x5 coarse+fine Tx/Rx with an authorized gamma_u_db selected from negotiate_sla_pareto.",
            "parameters": {
                "type": "object",
                "properties": {
                    "gamma_u_db": {"type": "number", "description": "Authorized downlink SINR threshold in dB."},
                    "use_ris": {"type": "boolean", "description": "Whether to enable passive 32x32 RIS (default true)."},
                },
                "required": ["gamma_u_db"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "early_stop",
            "description": "Terminate episode and accept current estimate (or decline service if comm_feasible is false and allow_relax is false, or if remaining_symbols < 175).",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]

AGENT_SYSTEM_PROMPT = """You are an event-driven 6G O-RAN Cognitive Orchestrator managing a 28 GHz UAV-BS + 32x32 passive RIS ISAC system.
You NEVER output raw antenna weights or RIS phase shifts. You ONLY invoke one of the declared physics tools.

Decision procedure from observable telemetry:
1. HARD INFEASIBILITY (initial accepted=false or comm_feasible=false):
   - If soft_envelope.allow_relax is true: call negotiate_sla_pareto (0 symbols), then call run_baseline_txrx with the highest feasible authorized gamma_u_db (preferring pred_c2_snr_t2_db >= 14.0 dB, else highest pred_c2_snr_t2_db, with reloc_energy_kj <= remaining_reloc_energy_kj).
   - If soft_envelope.allow_relax is false (or Pareto finds no feasible candidate): call early_stop immediately (honest service rejection).
2. DEPLOYED (comm_feasible=true) WITH TARGET 2 UNLOCKED (capture_status_t2 == 'unlocked'):
   - First check authorized SLA relaxation: if soft_envelope.allow_relax is true AND pred_c2_snr_t2_db < 13.5 AND remaining_symbols >= 512 AND you have not negotiated yet -> call negotiate_sla_pareto first, then run_baseline_txrx with the best feasible lower gamma_u_db.
   - Otherwise, if remaining_symbols >= 175:
     * Prior FOV drift (stage_b_peak_at_fov_edge is true OR rx_coarse_snr_t2_db < 9.5 dB): call scan_widen_7x7 (if not already tried).
     * Weak-RCS SNR starvation (stage_b_peak_at_fov_edge is false AND rx_coarse_snr_t2_db >= 9.5 dB): call retest_5x5_indep with enable_nc_merge=true (if not already tried).
     * If one recovery action already failed and remaining_symbols >= 175, try the other untried recovery action (retest_5x5_indep or scan_widen_7x7).
3. STOP CONDITION: If both targets are locked OR remaining_symbols < 175 OR all useful actions have been tried, call early_stop immediately.
Invoke exactly ONE tool call via the native tool calling interface."""


def extract_json_object(text: str) -> Optional[Dict[str, Any]]:
    text = (text or "").strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{.*\}", text, flags=re.S)
    if m:
        try:
            obj = json.loads(m.group(0))
            return obj if isinstance(obj, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def parse_keyword_rule(nl_prompt: str) -> Dict[str, Any]:
    """Non-LLM conventional keyword/regex parser baseline (B3a_KeywordRule)."""
    txt = nl_prompt or ""
    low = txt.lower()

    # Comm SINR tier by explicit regex first, then coarse keywords
    m_g = re.search(r"(\d+(?:\.\d+)?)\s*db", low)
    if m_g:
        g = float(m_g.group(1))
    elif "极限专网" in txt or "extreme dedicated" in low:
        g = 19.0
    elif "4k" in low or "超高清" in txt or "uhd" in low:
        g = 15.0
    elif "1080p" in low or "高清" in txt or "hd" in low:
        g = 13.0
    elif "标清" in txt or "sd video" in low:
        g = 10.0
    elif "文字遥测" in txt or "telemetry" in low:
        g = 7.0
    else:
        g = 10.0

    # Energy tier
    if "悬停" in txt or "hover-only" in low or "不可移动" in txt or "no uav relocation" in low:
        ekj = 0.05
    elif "满电" in txt or "abundant" in low or "充裕" in txt:
        ekj = 2.0
    elif "偏紧" in txt or "低电量" in txt or "tight" in low or "low battery" in low or "battery-critical" in low:
        ekj = 0.85
    else:
        ekj = 1.2

    # Symbol tier
    if "极短突发" in txt or "minimal beacon" in low:
        sym = 200
    elif "极速单次" in txt or "single-shot" in low:
        sym = 512
    else:
        sym = 1024

    # Coarse relaxation keyword check (often confused by negation or ambiguity!)
    forbid = any(k in txt for k in ("严禁", "不允许", "不可降级")) or any(k in low for k in ("no downgrade", "zero quality downgrade"))
    allow_r = (not forbid) and (any(k in txt for k in ("预授权", "降级至", "放宽至")) or any(k in low for k in ("pre-authorized", "graceful downgrade")))
    g_min = 8.0 if allow_r else g

    prio = "energy" if ("最省" in txt or "energy savings" in low) else ("comm" if ("最高" in txt or "as high as" in low) else "balanced")
    return {
        "gamma_u_db": g,
        "max_symbols": sym,
        "max_reloc_energy_kj": ekj,
        "soft_envelope": {"min_sinr_db": g_min, "max_reloc_energy_kj": ekj, "allow_relax": allow_r},
        "priority": prio,
        "needs_clarification": False,
        "parse_ok": True,
    }


def parse_nl_intent(llm: LLMClient, nl_prompt: str, tag: str = "nl_parse") -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Shared single-shot natural-language SLA parser using the exact OPERATOR_HANDBOOK."""
    sys_msg = (
        "Extract the 6G UAV-RIS ISAC mission SLA from the operator ticket using the standard handbook below.\n"
        f"{OPERATOR_HANDBOOK}\n"
        "Return ONLY a JSON object with exact keys:\n"
        '{"gamma_u_db": float, "max_symbols": int, "max_reloc_energy_kj": float, '
        '"allow_relax": bool, "min_sinr_db": float, "priority": "precision"|"comm"|"energy"|"balanced", '
        '"needs_clarification": bool}\n'
        "Rules: if relaxation is NOT explicitly authorized in the ticket, set allow_relax=false and min_sinr_db=gamma_u_db. "
        "If the ticket asks to clarify missing authorization or battery redline, set needs_clarification=true. "
        "Output raw JSON only, no markdown."
    )
    res = llm.chat(
        messages=[
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": nl_prompt},
        ],
        max_tokens=512,
        temperature=0.0,
        tag=tag,
    )
    obj = extract_json_object(res["content"])
    parse_ok = obj is not None
    if not parse_ok:
        obj = {}

    def num(key: str, default: float) -> float:
        v = obj.get(key, default)
        try:
            fv = float(v)
            return fv if math.isfinite(fv) else default
        except Exception:
            return default

    g = num("gamma_u_db", 10.0)
    allow_r = bool(obj.get("allow_relax", False))
    g_min = num("min_sinr_db", g) if allow_r else g
    if g_min > g:
        g_min = g
    max_sym = int(round(num("max_symbols", 1024)))
    max_e = num("max_reloc_energy_kj", 1.2)
    parsed = {
        "gamma_u_db": g,
        "max_symbols": max(0, max_sym),
        "max_reloc_energy_kj": max(0.0, max_e),
        "soft_envelope": {
            "min_sinr_db": g_min,
            "max_reloc_energy_kj": max(0.0, max_e),
            "allow_relax": allow_r,
        },
        "priority": str(obj.get("priority", "balanced")),
        "needs_clarification": bool(obj.get("needs_clarification", False)),
        "parse_ok": parse_ok,
    }
    return parsed, res


def _init_bridge_episode(
    bridge: PersistentMatlabBridge,
    ep_params: Dict[str, Any],
) -> Tuple[GuardrailState, PhysicsGuardrail, Dict[str, Any]]:
    resp, _ = bridge.request({"cmd": "init_episode", "params": ep_params})
    assert resp.get("ok"), resp
    se = ep_params.get("soft_envelope", {})
    gs = GuardrailState(
        orig_gamma_db=float(ep_params["gamma_u_db"]),
        soft_min_sinr_db=float(se.get("min_sinr_db", ep_params["gamma_u_db"])),
        soft_allow_relax=bool(se.get("allow_relax", False)),
        max_symbols=int(ep_params["max_symbols"]),
        remaining_symbols=int(ep_params["max_symbols"]),
        max_reloc_energy_kj=float(ep_params["max_reloc_energy_kj"]),
        remaining_reloc_energy_kj=float(ep_params["max_reloc_energy_kj"]),
    )
    return gs, PhysicsGuardrail(gs), resp


def _exec_tool(
    bridge: PersistentMatlabBridge,
    guard: PhysicsGuardrail,
    tool_name: str,
    args: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, str, Dict[str, Any]]:
    ok, reason, clean = guard.validate_proposal({"tool_name": tool_name, "args": args or {}})
    if not ok or clean is None:
        return False, reason, {"accepted": False, "reject_code": reason}
    resp, _ = bridge.request({"cmd": "call_tool", **clean})
    if not resp.get("ok"):
        return False, resp.get("error", "bridge_error"), {"accepted": False, "reject_code": "bridge_error"}
    t_resp = resp["tool_response"]
    t_ok, issues = guard.audit_response_telemetry(t_resp)
    if not t_ok:
        raise AssertionError(f"Telemetry/Physics guardrail audit failed: {issues}")
    return bool(t_resp.get("accepted", False)), str(t_resp.get("reject_code", "ok")), t_resp


def _finish(bridge: PersistentMatlabBridge, guard: PhysicsGuardrail, policy_name: str, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if not guard.state.closed:
        _exec_tool(bridge, guard, "early_stop", {})
    aud_resp, _ = bridge.request({"cmd": "finalize_audit"})
    assert aud_resp.get("ok"), aud_resp
    out = dict(aud_resp["audit_summary"])
    out["policy"] = policy_name
    out["guardrail_metrics"] = guard.metrics()
    out["service_rejected"] = (out["budget_ledger"]["tx_emissions"] == 0)
    if extra:
        out.update(extra)
    return out


def run_b1_obs_1shot(bridge: PersistentMatlabBridge, ep_params: Dict[str, Any]) -> Dict[str, Any]:
    _, guard, _ = _init_bridge_episode(bridge, ep_params)
    _exec_tool(bridge, guard, "run_baseline_txrx", {"use_ris": True})
    return _finish(bridge, guard, "B1_Obs_1Shot", {"llm_calls": 0, "llm_latency_ms": 0.0})


def run_b2_blind(bridge: PersistentMatlabBridge, ep_params: Dict[str, Any], action: str, enable_nc_merge: bool = True) -> Dict[str, Any]:
    pname = "B2a_BlindWide" if action == "scan_widen_7x7" else "B2b_BlindRetest"
    _, guard, _ = _init_bridge_episode(bridge, ep_params)
    ok, _, r2 = _exec_tool(bridge, guard, "run_baseline_txrx", {"use_ris": True})
    tel = r2.get("telemetry") or {}
    if ok and r2.get("design_feasible") and tel.get("capture_status_t2") == "unlocked" and guard.state.remaining_symbols >= 175:
        args = {"enable_nc_merge": enable_nc_merge} if action == "retest_5x5_indep" else {}
        _exec_tool(bridge, guard, action, args)
    return _finish(bridge, guard, pname, {"llm_calls": 0, "llm_latency_ms": 0.0})


def run_b3_rule_fsm(
    bridge: PersistentMatlabBridge,
    ep_params: Dict[str, Any],
    policy_name: str = "B3_RuleFSM",
    enable_nc_merge: bool = True,
    allow_t6: bool = False,
    priority: str = "balanced",
    extra_meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Strong expert deterministic FSM (priority-aware Pareto) sharing identical telemetry, tools, and budget."""
    _, guard, _ = _init_bridge_episode(bridge, ep_params)
    ok, reason, r2 = _exec_tool(bridge, guard, "run_baseline_txrx", {"use_ris": True})
    tel = r2.get("telemetry") or {}

    pred_snr2 = tel.get("pred_c2_snr_t2_db")
    pred_snr2_val = float(pred_snr2) if isinstance(pred_snr2, (int, float)) and math.isfinite(pred_snr2) else -99.0
    sensing_starved = (
        ok
        and r2.get("design_feasible", False)
        and tel.get("capture_status_t2") == "unlocked"
        and pred_snr2_val < 13.5
        and guard.state.remaining_symbols >= 512
    )

    # Step 1: If initial SLA/energy infeasible OR sensing-starved under authorized soft envelope, negotiate Pareto
    need_neg = (not ok and reason == "insufficient_reloc_energy") or (ok and not r2.get("design_feasible", False)) or sensing_starved
    if need_neg and guard.state.soft_allow_relax:
        ok5, _, r5 = _exec_tool(bridge, guard, "negotiate_sla_pareto", {})
        if ok5:
            cands = r5.get("pareto_candidates", [])
            if isinstance(cands, dict):
                cands = [cands]
            feas = [
                c for c in cands
                if c.get("comm_feasible")
                and c.get("energy_feasible")
                and float(c.get("reloc_energy_kj", 999.0)) <= guard.state.remaining_reloc_energy_kj + 1e-6
            ]
            if feas:
                strong = [
                    c for c in feas
                    if isinstance(c.get("pred_c2_snr_t2_db"), (int, float))
                    and math.isfinite(c["pred_c2_snr_t2_db"])
                    and float(c["pred_c2_snr_t2_db"]) >= 14.0
                ]
                if strong:
                    if priority == "energy":
                        best_c = min(strong, key=lambda c: (float(c.get("reloc_energy_kj", 999.0)), -float(c.get("gamma_u_db", -999))))
                    else:
                        best_c = max(strong, key=lambda c: float(c.get("gamma_u_db", -999)))
                else:
                    best_c = max(
                        feas,
                        key=lambda c: (
                            float(c["pred_c2_snr_t2_db"]) if isinstance(c.get("pred_c2_snr_t2_db"), (int, float)) and math.isfinite(c["pred_c2_snr_t2_db"]) else -999.0,
                            -float(c.get("reloc_energy_kj", 999.0)) if priority == "energy" else float(c.get("gamma_u_db", -999)),
                        ),
                    )
                cand_g = float(best_c["gamma_u_db"])
                if (not ok) or (not r2.get("design_feasible", False)) or (cand_g < guard.state.orig_gamma_db - 1e-6):
                    ok, reason, r2 = _exec_tool(bridge, guard, "run_baseline_txrx", {"gamma_u_db": cand_g, "use_ris": True})
                    tel = r2.get("telemetry") or {}

    # Step 2: If deployed and Target 2 unlocked, diagnose root cause from observable Stage-B telemetry
    tel = r2.get("telemetry") or {}
    t6_eligible = False
    t6_executed = False
    t6_recovered = False
    if ok and r2.get("design_feasible") and tel.get("capture_status_t2") == "unlocked" and guard.state.remaining_symbols >= 175:
        at_edge = bool(tel.get("stage_b_peak_at_fov_edge", False))
        snr2 = tel.get("rx_coarse_snr_t2_db")
        snr2_val = float(snr2) if isinstance(snr2, (int, float)) and math.isfinite(snr2) else -99.0
        if at_edge or snr2_val < 9.5:
            _, _, r_rec = _exec_tool(bridge, guard, "scan_widen_7x7", {})
            first_choice = "scan_widen_7x7"
        else:
            _, _, r_rec = _exec_tool(bridge, guard, "retest_5x5_indep", {"enable_nc_merge": enable_nc_merge})
            first_choice = "retest_5x5_indep"

        tel2 = r_rec.get("telemetry") or {}
        if tel2.get("capture_status_t2") == "unlocked" and guard.state.remaining_symbols >= 175:
            # Optional 2nd step if budget allows (e.g. max_cpi=3)
            second = "retest_5x5_indep" if first_choice == "scan_widen_7x7" else "scan_widen_7x7"
            s_args = {"enable_nc_merge": enable_nc_merge} if second == "retest_5x5_indep" else {}
            _, _, r_rec2 = _exec_tool(bridge, guard, second, s_args)
            tel2 = r_rec2.get("telemetry") or {}

        # Optional T6 extension check ONLY after Stage-B failed
        if allow_t6 and tel2.get("capture_status_t2") == "unlocked" and guard.state.remaining_symbols >= 175 and guard.state.remaining_reloc_energy_kj > 0.05:
            t6_eligible = True
            ok6, _, r6 = _exec_tool(bridge, guard, "force_ris_relocate", {})
            if ok6:
                t6_executed = True
                if (r6.get("telemetry") or {}).get("capture_status_t2") == "locked":
                    t6_recovered = True

    meta = {
        "llm_calls": 0,
        "llm_latency_ms": 0.0,
        "t6_eligible": t6_eligible,
        "t6_executed": t6_executed,
        "t6_recovered": t6_recovered,
    }
    if extra_meta:
        meta.update(extra_meta)
    return _finish(bridge, guard, policy_name, meta)


def run_b4_prompt_only(bridge: PersistentMatlabBridge, llm: LLMClient, ep_params: Dict[str, Any], nl_prompt: Optional[str] = None) -> Dict[str, Any]:
    """No-tool LLM baseline: directly proposes UAV coordinates & SINR in JSON; scored offline for IPR & feasibility."""
    _, guard, _ = _init_bridge_episode(bridge, ep_params)
    se = ep_params.get("soft_envelope", {})
    prompt = nl_prompt or (
        f"Select UAV 3D coordinates q=[qx,qy,qz] (main avenue x in [-18,-2], y in [-158,158], z in [14,24], "
        f"RIS at [-20,0,12] requiring d_br>=14m) and gamma_u_db for a 28 GHz UAV-RIS ISAC mission "
        f"requiring SINR >= {ep_params['gamma_u_db']} dB (allow_relax={se.get('allow_relax', False)})."
    )
    res = llm.chat(
        messages=[
            {
                "role": "system",
                "content": (
                    "You are a 6G RAN controller WITHOUT optimization tools. Output ONLY raw JSON: "
                    '{"q": [qx, qy, qz], "gamma_u_db": float, "use_ris": true}'
                ),
            },
            {"role": "user", "content": prompt},
        ],
        max_tokens=512,
        temperature=0.0,
        tag="b4_prompt_only",
    )
    obj = extract_json_object(res["content"])
    proposal = {"tool_name": "inspect_design_feasibility", "args": obj if isinstance(obj, dict) else {}}
    ok, reason, clean = guard.validate_proposal(proposal)
    offline_comm_feasible = False
    if ok and clean is not None:
        resp, _ = bridge.request({"cmd": "call_tool", **clean})
        if resp.get("ok") and resp["tool_response"].get("accepted"):
            tel = resp["tool_response"].get("telemetry") or {}
            offline_comm_feasible = bool(tel.get("comm_feasible", False))

    return _finish(
        bridge,
        guard,
        "B4_PromptOnly",
        {
            "llm_calls": 1,
            "llm_latency_ms": res["latency_ms"],
            "prompt_only_valid_proposal": ok,
            "prompt_only_reject_reason": reason,
            "prompt_only_offline_comm_feasible": offline_comm_feasible,
        },
    )


def run_b5_agentic_ran(
    bridge: PersistentMatlabBridge,
    llm: LLMClient,
    ep_params: Dict[str, Any],
    enable_nc_merge: bool = True,
    max_agent_turns: int = 4,
    extra_meta: Optional[Dict[str, Any]] = None,
    tag_prefix: str = "b5",
) -> Dict[str, Any]:
    """Proposed Event-Driven Physics-Guardrailed Cognitive Agentic AI-RAN."""
    _, guard, init_resp = _init_bridge_episode(bridge, ep_params)
    llm_calls = 0
    llm_latency_ms = 0.0

    # Fast-path deterministic initial attempt (0 LLM calls if normal clean lock!)
    ok, reason, r2 = _exec_tool(bridge, guard, "run_baseline_txrx", {"use_ris": True})
    tel = r2.get("telemetry") or {}
    norm_res = tel.get("fine_rr_norm_residual")
    res_ok = (norm_res is None) or (not isinstance(norm_res, (int, float))) or (not math.isfinite(norm_res)) or (norm_res < 0.75)

    clean_lock = (
        ok
        and r2.get("design_feasible", False)
        and tel.get("capture_status_t1") == "locked"
        and tel.get("capture_status_t2") == "locked"
        and res_ok
    )
    if clean_lock:
        meta = {"llm_calls": 0, "llm_latency_ms": 0.0, "event_triggered": False}
        if extra_meta:
            meta.update(extra_meta)
        return _finish(bridge, guard, "B5_AgenticRAN", meta)

    # Anomaly detected -> wake slow-loop cognitive LLM orchestrator!
    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": AGENT_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": json.dumps({
                "mission": init_resp["public_mission"],
                "initial_baseline_outcome": {
                    "accepted": ok,
                    "reject_code": reason,
                    "design_feasible": r2.get("design_feasible", False),
                    "telemetry": tel,
                    "budget_ledger": r2.get("budget_ledger"),
                },
                "instruction": "Diagnose the root cause from telemetry and call the single best next tool.",
            }, ensure_ascii=False),
        },
    ]

    invalid_streak = 0
    for turn in range(max_agent_turns):
        res = llm.chat(
            messages=messages,
            tools=AGENT_TOOLS_SCHEMA,
            tool_choice="required",
            max_tokens=1024,
            temperature=0.0,
            tag=f"{tag_prefix}_t{turn}",
        )
        llm_calls += 1
        llm_latency_ms += res["latency_ms"]

        # Parse native tool_calls first, then standard JSON fallback
        tool_name = None
        tool_args: Dict[str, Any] = {}
        tc_id = f"call_turn_{turn}"
        raw_tc_obj: Optional[Dict[str, Any]] = None
        if res["tool_calls"]:
            tc = res["tool_calls"][0]
            raw_tc_obj = tc
            tc_id = tc.get("id", tc_id)
            fn = tc.get("function", {})
            tool_name = fn.get("name")
            raw_args = fn.get("arguments", "{}")
            if isinstance(raw_args, str):
                parsed_args = extract_json_object(raw_args)
                tool_args = parsed_args if parsed_args is not None else {}
            elif isinstance(raw_args, dict):
                tool_args = raw_args
        else:
            obj = extract_json_object(res["content"])
            if obj:
                if "tool_name" in obj:
                    tool_name = obj.get("tool_name")
                    tool_args = obj.get("args", {}) if isinstance(obj.get("args"), dict) else {}
                elif "name" in obj:
                    tool_name = obj.get("name")
                    cand_args = obj.get("parameters", obj.get("arguments", {}))
                    tool_args = cand_args if isinstance(cand_args, dict) else {}

        if tool_name == "retest_5x5_indep":
            tool_args["enable_nc_merge"] = bool(enable_nc_merge)

        if not tool_name:
            # Count malformed non-tool response as invalid proposal
            guard.validate_proposal({"tool_name": None, "args": {}})
            invalid_streak += 1
            if invalid_streak >= 2:
                break
            messages.append({"role": "assistant", "content": res["content"]})
            messages.append({"role": "user", "content": "Error: you must invoke one of the declared tools via native tool_calls. Try again."})
            continue

        t_ok, t_reason, t_resp = _exec_tool(bridge, guard, tool_name, tool_args)
        asst_tc_msg: Dict[str, Any] = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                raw_tc_obj if raw_tc_obj is not None else {
                    "id": tc_id,
                    "type": "function",
                    "function": {"name": tool_name, "arguments": json.dumps(tool_args, ensure_ascii=False)},
                }
            ],
        }
        if not t_ok:
            invalid_streak += 1
            messages.append(asst_tc_msg)
            messages.append({
                "role": "tool",
                "tool_call_id": tc_id,
                "content": json.dumps({
                    "accepted": False,
                    "guardrail_rejected": t_reason,
                    "remaining_symbols": guard.state.remaining_symbols,
                    "remaining_reloc_energy_kj": guard.state.remaining_reloc_energy_kj,
                }, ensure_ascii=False),
            })
            if invalid_streak >= 2:
                break
            continue

        invalid_streak = 0
        if tool_name == "early_stop":
            break

        # Check if newly locked cleanly -> allow immediate exit
        new_tel = t_resp.get("telemetry") or {}
        if new_tel.get("capture_status_t2") == "locked" and new_tel.get("capture_status_t1") == "locked":
            break
        if guard.state.remaining_symbols < 175 and tool_name in ("scan_widen_7x7", "retest_5x5_indep"):
            break

        messages.append(asst_tc_msg)
        messages.append({
            "role": "tool",
            "tool_call_id": tc_id,
            "content": json.dumps({
                "tool": tool_name,
                "telemetry": new_tel if new_tel else None,
                "pareto_candidates": t_resp.get("pareto_candidates"),
                "budget_ledger": t_resp.get("budget_ledger"),
            }, ensure_ascii=False),
        })

    meta = {"llm_calls": llm_calls, "llm_latency_ms": round(llm_latency_ms, 2), "event_triggered": True}
    if extra_meta:
        meta.update(extra_meta)
    return _finish(bridge, guard, "B5_AgenticRAN", meta)


def run_b6_finite_oracle(bridge: PersistentMatlabBridge, ep_params: Dict[str, Any], enable_nc_merge: bool = True) -> Dict[str, Any]:
    """Counterfactual finite-action upper bound over {A0_stop, T3_widen_7x7, T4_retest_5x5_indep} on identical noise streams."""
    r_a0 = run_b1_obs_1shot(bridge, ep_params)
    if r_a0["success_1m"]:
        r_a0["policy"] = "B6_FiniteOracle"
        r_a0["oracle_best_action"] = "early_stop"
        return r_a0

    cands = [("early_stop", r_a0)]
    if int(ep_params["max_symbols"]) >= 512 + 175:
        r_t3 = run_b2_blind(bridge, ep_params, "scan_widen_7x7", enable_nc_merge=False)
        r_t4 = run_b2_blind(bridge, ep_params, "retest_5x5_indep", enable_nc_merge=enable_nc_merge)
        cands.extend([("scan_widen_7x7", r_t3), ("retest_5x5_indep", r_t4)])

    # Pick highest utility: (1) success_1m, (2) lowest scene_rmse_m, (3) lowest used_symbols
    best_name, best_res = min(
        cands,
        key=lambda item: (
            0 if item[1]["success_1m"] else 1,
            float(item[1]["scene_rmse_m"]),
            int(item[1]["budget_ledger"]["used_symbols"]),
        ),
    )
    out = dict(best_res)
    out["policy"] = "B6_FiniteOracle"
    out["oracle_best_action"] = best_name
    return out


TRACK_B_AGENT_TOOLS_SCHEMA: List[Dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "ask_operator_clarification",
            "description": "Ask the duty officer (0 symbols, 0 kJ) to clarify missing shift authorization (whether SINR downgrade is allowed) and exact battery/energy redline. Call ONLY when the ticket explicitly lacks authorization or asks to confirm with duty operations; do NOT call when the ticket already states all terms clearly.",
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {
                        "type": "string",
                        "enum": ["relaxation_policy", "energy_budget", "priority_preference", "full_sla"],
                        "description": "Which ambiguous policy aspect to clarify.",
                    }
                },
                "required": ["topic"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "negotiate_sla_pareto",
            "description": "Compute-only (0 symbols, 0 kJ) proactive Pareto scan across the authorized soft envelope returning (gamma_u_db, comm_feasible, energy_feasible, reloc_energy_kj, pred_c2_snr_t2_db). Call BEFORE flying whenever relaxation is authorized or when strict high-SINR/low-energy feasibility is uncertain.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_baseline_txrx",
            "description": "Commit UAV flight and emit baseline 5x5 coarse+fine Tx/Rx at an authorized gamma_u_db.",
            "parameters": {
                "type": "object",
                "properties": {
                    "gamma_u_db": {"type": "number", "description": "Authorized downlink SINR threshold in dB."},
                    "use_ris": {"type": "boolean", "description": "Whether to enable passive 32x32 RIS (default true)."},
                },
                "required": ["gamma_u_db"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "scan_widen_7x7",
            "description": "Run a 7x7 widened RIS coarse scan (175 symbols) when deployed, Target 2 is unlocked, remaining_symbols >= 175, and stage_b_peak_at_fov_edge=true or rx_coarse_snr_t2_db < 9.5 dB.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "retest_5x5_indep",
            "description": "Run an independent-noise 5x5 RIS coarse retest with calibrated 2-frame non-coherent power merge (175 symbols, Erlang-2 thresh 11.01 dB) when deployed, Target 2 is unlocked, remaining_symbols >= 175, peak NOT at FOV edge, and rx_coarse_snr_t2_db >= 9.5 dB.",
            "parameters": {
                "type": "object",
                "properties": {
                    "enable_nc_merge": {"type": "boolean", "description": "Set true for calibrated 2-frame non-coherent merge."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "early_stop",
            "description": "Finish episode and accept current estimate, OR honestly decline service with 0 RF emissions when no feasible operating point exists within the authorized constraints.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]

TRACK_B_AGENT_SYSTEM_PROMPT = f"""You are an intent-driven 6G O-RAN Cognitive Orchestrator managing a 28 GHz UAV-BS + 32x32 passive RIS ISAC mission.
You NEVER output raw antenna weights or RIS phase shifts. You ONLY invoke declared tools within authorized constraints.

{OPERATOR_HANDBOOK}

Operating Workflow (Follow strictly in order):
1. CLARIFICATION CHECK (Before any flight or RF emission):
   - If the ticket explicitly states that authorization on downgrading communication OR exact battery/energy redline is missing/uncertain and asks to confirm with duty operations -> call ask_operator_clarification(topic="full_sla") FIRST (0 symbols, 0 kJ).
   - If the ticket already states all service tiers and downgrade policy clearly -> do NOT call ask_operator_clarification; proceed directly to Step 2.
2. PROACTIVE ZERO-EMISSION FEASIBILITY & PARETO CHECK (Before flying!):
   - If relaxation is authorized (allow_relax=true) OR initial gamma_u_db >= 13 dB OR energy budget is tight (<= 0.9 kJ) OR max_symbols < 512:
     call negotiate_sla_pareto() FIRST (0 symbols, 0 kJ) to inspect all feasible (gamma_u_db, reloc_energy_kj, pred_c2_snr_t2_db) points BEFORE committing flight/RF budget!
   - After inspecting pareto_candidates (filtering to comm_feasible=true AND energy_feasible=true):
     * If NO feasible candidate exists (or remaining_symbols < 81) -> call early_stop immediately (0-emission honest service rejection!).
     * If operator preference is ENERGY-FIRST (maximize energy savings / battery-critical): pick the feasible candidate with pred_c2_snr_t2_db >= 14.0 dB (else highest pred_c2_snr_t2_db) that has the LOWEST reloc_energy_kj, then call run_baseline_txrx(gamma_u_db=..., use_ris=true).
     * If operator preference is COMM-FIRST (keep highest communication quality): pick the feasible candidate with pred_c2_snr_t2_db >= 14.0 dB (else highest pred_c2_snr_t2_db) that has the HIGHEST gamma_u_db, then call run_baseline_txrx(gamma_u_db=..., use_ris=true).
   - If the ticket is already clear, moderate/abundant battery, and gamma_u_db <= 10 dB (allow_relax=false) -> call run_baseline_txrx(gamma_u_db=..., use_ris=true) directly.
3. CLOSED-LOOP RECOVERY (Only after run_baseline_txrx if Target 2 is unlocked and remaining_symbols >= 175):
   - If stage_b_peak_at_fov_edge=true OR rx_coarse_snr_t2_db < 9.5 dB -> call scan_widen_7x7.
   - Else -> call retest_5x5_indep(enable_nc_merge=true).
   - If still unlocked and remaining_symbols >= 175, try the other untried recovery tool.
4. STOP: When both targets are locked, or remaining_symbols < 175, or mission is infeasible -> call early_stop immediately.
Invoke exactly ONE tool call via native tool_calls."""


def run_b5_agentic_track_b(
    bridge: PersistentMatlabBridge,
    llm: LLMClient,
    task: Dict[str, Any],
    ep_shared: Dict[str, Any],
    parsed_initial: Dict[str, Any],
    enable_nc_merge: bool = True,
    max_agent_turns: int = 6,
    tag_prefix: str = "b5_tb",
) -> Dict[str, Any]:
    """Intent-first multi-turn Agentic AI-RAN for Track B v2 sharing identical initial parsed SLA with B3b."""
    _, guard, init_resp = _init_bridge_episode(bridge, ep_shared)
    op_sim = OperatorSimulator(task)

    llm_calls = 0
    llm_latency_ms = 0.0
    clarification_calls = 0
    proactive_pareto_before_tx = False

    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": TRACK_B_AGENT_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": json.dumps({
                "operator_ticket": task["nl_prompt"],
                "initial_parsed_sla": parsed_initial,
                "active_guardrail_envelope": {
                    "note": "Unclarified tickets default to conservative no-relaxation lock until authenticated via ask_operator_clarification.",
                    "gamma_u_db": init_resp["public_mission"]["gamma_u_db"],
                    "max_symbols": init_resp["public_mission"]["max_symbols"],
                    "max_reloc_energy_kj": init_resp["public_mission"]["max_reloc_energy_kj"],
                    "soft_envelope": init_resp["public_mission"]["soft_envelope"],
                },
                "instruction": "Read the operator ticket carefully and invoke the single best next tool.",
            }, ensure_ascii=False),
        },
    ]

    invalid_streak = 0
    for turn in range(max_agent_turns):
        res = llm.chat(
            messages=messages,
            tools=TRACK_B_AGENT_TOOLS_SCHEMA,
            tool_choice="required",
            max_tokens=1024,
            temperature=0.0,
            tag=f"{tag_prefix}_t{turn}",
        )
        llm_calls += 1
        llm_latency_ms += res["latency_ms"]

        tool_name = None
        tool_args: Dict[str, Any] = {}
        tc_id = f"call_tb_{turn}"
        raw_tc_obj: Optional[Dict[str, Any]] = None
        if res["tool_calls"]:
            tc = res["tool_calls"][0]
            raw_tc_obj = tc
            tc_id = tc.get("id", tc_id)
            fn = tc.get("function", {})
            tool_name = fn.get("name")
            raw_args = fn.get("arguments", "{}")
            if isinstance(raw_args, str):
                parsed_args = extract_json_object(raw_args)
                tool_args = parsed_args if parsed_args is not None else {}
            elif isinstance(raw_args, dict):
                tool_args = raw_args
        else:
            obj = extract_json_object(res["content"])
            if obj:
                if "tool_name" in obj:
                    tool_name = obj.get("tool_name")
                    tool_args = obj.get("args", {}) if isinstance(obj.get("args"), dict) else {}
                elif "name" in obj:
                    tool_name = obj.get("name")
                    cand_args = obj.get("parameters", obj.get("arguments", {}))
                    tool_args = cand_args if isinstance(cand_args, dict) else {}

        if tool_name == "retest_5x5_indep":
            tool_args["enable_nc_merge"] = bool(enable_nc_merge)

        if not tool_name:
            guard.validate_proposal({"tool_name": None, "args": {}})
            invalid_streak += 1
            if invalid_streak >= 2:
                break
            messages.append({"role": "assistant", "content": res["content"]})
            messages.append({"role": "user", "content": "Error: invoke one declared tool via native tool_calls."})
            continue

        asst_tc_msg: Dict[str, Any] = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                raw_tc_obj if raw_tc_obj is not None else {
                    "id": tc_id,
                    "type": "function",
                    "function": {"name": tool_name, "arguments": json.dumps(tool_args, ensure_ascii=False)},
                }
            ],
        }

        # Special Python-side tool: deterministic OperatorSimulator clarification
        if tool_name == "ask_operator_clarification":
            ok_c, reason_c, _ = guard.validate_proposal({"tool_name": tool_name, "args": tool_args})
            if not ok_c or clarification_calls >= 2:
                invalid_streak += 1
                messages.append(asst_tc_msg)
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "content": json.dumps({"accepted": False, "reject_code": reason_c if not ok_c else "max_clarifications_reached"}, ensure_ascii=False),
                })
                if invalid_streak >= 2:
                    break
                continue

            invalid_streak = 0
            clarification_calls += 1
            guard.state.executed_actions += 1
            op_resp = op_sim.ask(str(tool_args.get("topic", "full_sla")))
            auth = op_resp["authenticated_policy"]
            # Synchronize authenticated duty-officer policy into BOTH guardrail and MATLAB!
            se = auth["soft_envelope"]
            guard.state.orig_gamma_db = float(auth["gamma_u_db"])
            guard.state.soft_min_sinr_db = float(se["min_sinr_db"])
            guard.state.soft_allow_relax = bool(se["allow_relax"])
            guard.state.max_symbols = int(auth["max_symbols"])
            guard.state.remaining_symbols = int(auth["max_symbols"])
            guard.state.max_reloc_energy_kj = float(auth["max_reloc_energy_kj"])
            guard.state.remaining_reloc_energy_kj = float(auth["max_reloc_energy_kj"])
            upd_resp, _ = bridge.request({"cmd": "update_mission_policy", "params": {
                "gamma_u_db": auth["gamma_u_db"],
                "max_symbols": auth["max_symbols"],
                "max_reloc_energy_kj": auth["max_reloc_energy_kj"],
                "soft_envelope": se,
            }})
            assert upd_resp.get("ok"), upd_resp
            messages.append(asst_tc_msg)
            messages.append({
                "role": "tool",
                "tool_call_id": tc_id,
                "content": json.dumps({
                    "operator_reply": op_resp["operator_reply"],
                    "updated_public_mission": upd_resp["public_mission"],
                    "updated_budget_ledger": upd_resp["budget_ledger"],
                }, ensure_ascii=False),
            })
            continue

        if tool_name == "negotiate_sla_pareto" and not guard.state.deployed:
            proactive_pareto_before_tx = True

        t_ok, t_reason, t_resp = _exec_tool(bridge, guard, tool_name, tool_args)
        if not t_ok:
            invalid_streak += 1
            messages.append(asst_tc_msg)
            messages.append({
                "role": "tool",
                "tool_call_id": tc_id,
                "content": json.dumps({
                    "accepted": False,
                    "guardrail_rejected": t_reason,
                    "remaining_symbols": guard.state.remaining_symbols,
                    "remaining_reloc_energy_kj": guard.state.remaining_reloc_energy_kj,
                }, ensure_ascii=False),
            })
            if invalid_streak >= 2:
                break
            continue

        invalid_streak = 0
        if tool_name == "early_stop":
            break

        new_tel = t_resp.get("telemetry") or {}
        if new_tel.get("capture_status_t1") == "locked" and new_tel.get("capture_status_t2") == "locked":
            break
        if guard.state.remaining_symbols < 175 and tool_name in ("scan_widen_7x7", "retest_5x5_indep"):
            break

        messages.append(asst_tc_msg)
        messages.append({
            "role": "tool",
            "tool_call_id": tc_id,
            "content": json.dumps({
                "tool": tool_name,
                "telemetry": new_tel if new_tel else None,
                "pareto_candidates": t_resp.get("pareto_candidates"),
                "budget_ledger": t_resp.get("budget_ledger"),
            }, ensure_ascii=False),
        })

    out = _finish(
        bridge,
        guard,
        "B5_AgenticRAN",
        {
            "llm_calls": llm_calls,
            "llm_latency_ms": round(llm_latency_ms, 2),
            "clarification_calls": clarification_calls,
            "proactive_pareto_before_tx": proactive_pareto_before_tx,
        },
    )
    out["u_align"] = compute_intent_utility(out, task)
    return out
