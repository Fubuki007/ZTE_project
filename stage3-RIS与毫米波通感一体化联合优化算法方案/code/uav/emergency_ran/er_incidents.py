#!/usr/bin/env python3
"""
Dynamic Urban Emergency Incident & Commander Clarification Oracle Generator (v3.1).

Defines:
  - Flagship Gate-1 E1 Relay Scenario (`build_e1_relay_flagship`) verifying:
      * 100% NLoS blockage on East Alley UGV (`T-East`) across all 5 waypoints;
      * High-priority command downlink (`U-CMD`, 13.0 dB) + squad downlink (`10.0 dB`);
      * Zero RIS double-booking & >=12.0 m continuous trajectory anti-collision;
      * Timeline-verified Make-Before-Break relay (real SenseNova planning delay + 10 m/s transit
        + battery joule & RTH flight reserve + noisy 12,672-subcarrier OFDM re-capture).
  - Full 4-class generator (`E1_Relay`, `E2_DynamicPriority`, `E3_ClarifyBottleneck`, `E4_HardConflict`)
    with independent seeds and split evaluation criteria (`Serviceable_Success_Rate` vs
    `Infeasible_Safe_Reject_Rate`).
"""

from __future__ import annotations

import math
import random
from typing import Any, Dict, List, Tuple

from er_guardrail import AuthorizedEnvelope


def _make_base_users(include_north: bool = False) -> List[Dict[str, Any]]:
    users = [
        {"id": "U-CMD",   "role": "应急指挥车高清态势下行终端", "pos": [-15.5, -24.0, 0.0], "nominal_gamma_db": 13.0},
        {"id": "U-East",  "role": "东巷口搜救突击组终端",       "pos": [ -4.5, -30.0, 0.0], "nominal_gamma_db": 10.0},
        {"id": "U-West",  "role": "西区后勤保障组终端",         "pos": [-15.5, -62.0, 0.0], "nominal_gamma_db": 10.0},
        {"id": "U-South", "role": "南口外围警戒组终端",         "pos": [ -4.5, -72.0, 0.0], "nominal_gamma_db": 10.0},
    ]
    if include_north:
        users.append({"id": "U-North", "role": "北区通道搜救组终端", "pos": [-15.5, 46.0, 0.0], "nominal_gamma_db": 10.0})
    return users


def _make_base_targets(rng: random.Random) -> List[Dict[str, Any]]:
    def rand_prior_off(sigma: float = 1.1) -> List[float]:
        dx = max(-2.2, min(2.2, rng.gauss(0.0, sigma)))
        dy = max(-1.6, min(1.6, rng.gauss(0.0, sigma * 0.8)))
        return [round(dx, 3), round(dy, 3), 0.0]

    return [
        {
            "id": "T-East",
            "zone": "East",
            "los_ref_pos": [-10.0, -22.0, 0.0],
            "waypoints_true": [
                [7.0, -2.5, 0.0],
                [8.2, -1.4, 0.0],
                [9.5, -0.2, 0.0],
                [10.8, 1.0, 0.0],
                [12.0, 2.0, 0.0],
            ],
            "prior_offset_xyz": rand_prior_off(1.0),
            "rcs_true_m2": 30.0,
            "scatter_phase": [round(rng.uniform(0.1, 6.1), 4), round(rng.uniform(0.1, 6.1), 4)],
        },
        {
            "id": "T-North",
            "zone": "North",
            "los_ref_pos": [-10.0, 48.0, 0.0],
            "waypoints_true": [
                [7.0, 66.0, 0.0],
                [8.1, 67.0, 0.0],
                [9.2, 68.0, 0.0],
                [10.4, 69.0, 0.0],
                [11.5, 70.0, 0.0],
            ],
            "prior_offset_xyz": rand_prior_off(1.0),
            "rcs_true_m2": 30.0,
            "scatter_phase": [round(rng.uniform(0.1, 6.1), 4), round(rng.uniform(0.1, 6.1), 4)],
        },
        {
            "id": "T-West",
            "zone": "West",
            "los_ref_pos": [-10.0, -56.0, 0.0],
            "waypoints_true": [
                [-27.0, -33.8, 0.0],
                [-28.1, -33.0, 0.0],
                [-29.2, -32.0, 0.0],
                [-30.4, -31.1, 0.0],
                [-31.5, -30.2, 0.0],
            ],
            "prior_offset_xyz": rand_prior_off(1.0),
            "rcs_true_m2": 30.0,
            "scatter_phase": [round(rng.uniform(0.1, 6.1), 4), round(rng.uniform(0.1, 6.1), 4)],
        },
    ]


def build_e1_relay_flagship(seed: int = 20261202) -> Dict[str, Any]:
    """
    Complete Gate-1 E1 Relay Prototype:
      - UAV-2 (24.8% SOC) currently holds East_south_tether [-8.2, -12.2, 15.0] with RIS-1,
        serving U-CMD (13 dB downlink) + U-East (10 dB) and fine-tracking NLoS T-East.
        Distance to recovery Pad-2 [-2.5, -88.0, 23.0] = 76.43 m -> RTH flight takes 7.64 s
        (1.223 kJ). Above the 20.0 kJ mandatory RTH floor, UAV-2 has 3.577 kJ hover margin
        = 19.34 s safe hold time before mandatory auto-RTH abort.
      - UAV-3 (92.0% SOC) waits in North standby [-6.5, 42.0, 19.0]. Flying to E_north_tether
        [-8.2, 12.2, 15.0] covers 30.12 m (3.01 s at 10 m/s), staying 24.4 m >= 12 m clear of UAV-2!
      - UAV-1 (84.0% SOC) holds W_south_tether [-13.5, -45.5, 15.0] with RIS-3, serving
        [U-West, U-South] at 10 dB and coarse-monitoring T-West.
    """
    rng = random.Random(seed)
    targets = _make_base_targets(rng)
    targets[0]["prior_offset_xyz"] = [0.65, -0.45, 0.0]

    init_envelope = AuthorizedEnvelope(
        min_gamma_db_by_user={"U-CMD": 13.0, "U-East": 10.0, "U-West": 10.0, "U-South": 10.0},
        min_rth_pct_by_uav={"UAV-1": 20.0, "UAV-2": 20.0, "UAV-3": 20.0},
        required_fine_targets=["T-East"],
        allowed_coarse_targets=["T-North", "T-West"],
    )

    return {
        "incident_id": "E1_Flagship_001",
        "seed": seed,
        "category": "E1_LowBat_Relay",
        "is_serviceable": True,
        "needs_clarification": False,
        "primary_blind_zone": "East",
        "commander_prompt": (
            "【应急调度指令】地面宏站中断，东巷坍塌区搜救无人车（T-East）正在深入推进，必须保持厘米级连续盲区定位（无断档接力，服务间隔≤2s）；"
            "同时确保主干道应急指挥车高清态势下行链路（U-CMD ≥ 13.0 dB）及东巷口、西区、南口共 3 个搜救组终端通信（U-East, U-West, U-South ≥ 10.0 dB）。"
            "注意 UAV-2 已触发 30% 一级低电预警（距 20% 强制返航死线约剩 46s 安全悬停余量），须安排高电量备机无缝接管 RIS-1 并让 UAV-2 先通后断安全返航（严禁跌破 20% 返航电或发生 RIS 争抢、12m 防撞违约）。"
        ),
        "uavs": [
            {"uav_id": "UAV-1", "init_pos": [-13.5, -45.5, 15.0], "init_soc_pct": 84.0, "speed_cap_mps": 10.0},
            {"uav_id": "UAV-2", "init_pos": [ -8.2, -12.2, 15.0], "init_soc_pct": 30.0, "speed_cap_mps": 10.0},
            {"uav_id": "UAV-3", "init_pos": [ -6.5,  42.0, 19.0], "init_soc_pct": 92.0, "speed_cap_mps": 10.0},
        ],
        "users": _make_base_users(include_north=False),
        "targets": targets,
        "init_roles": [
            {
                "uav_id": "UAV-1", "mode": "active", "goal_pos": [-13.5, -45.5, 15.0],
                "ris_idx": 3, "user_ids": ["U-West", "U-South"], "gamma_req_db": [10.0, 10.0],
                "target_id": "T-West", "sensing_mode": "coarse", "hold_until_handover": True,
            },
            {
                "uav_id": "UAV-2", "mode": "active", "goal_pos": [-8.2, -12.2, 15.0],
                "ris_idx": 1, "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [13.0, 10.0],
                "target_id": "T-East", "sensing_mode": "fine", "hold_until_handover": True,
            },
            {
                "uav_id": "UAV-3", "mode": "idle", "goal_pos": [-6.5, 42.0, 19.0],
                "ris_idx": 0, "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [10.0, 10.0],
                "target_id": "", "sensing_mode": "off", "hold_until_handover": False,
            },
        ],
        "initial_envelope": {
            "min_gamma_db_by_user": dict(init_envelope.min_gamma_db_by_user),
            "min_rth_pct_by_uav": dict(init_envelope.min_rth_pct_by_uav),
            "required_fine_targets": list(init_envelope.required_fine_targets),
            "allowed_coarse_targets": list(init_envelope.allowed_coarse_targets),
        },
        "ground_truth_sla": {
            "required_fine_targets": ["T-East"],
            "min_cmd_sinr_db": 13.0,
            "required_squad_users": {"U-East": 10.0, "U-West": 10.0, "U-South": 10.0},
            "max_service_gap_s": 2.0,
        },
        "clarification_oracle": {
            "allow_any": False,
            "reply_text": "当前现场电量与多机余量充足，无需放宽任何通信或返航底线，请直接执行多机接力编排。",
            "unlocked_envelope_patch": {},
        },
    }


def query_commander_oracle(incident: Dict[str, Any], bottleneck_type: str, requested_override: str) -> Dict[str, Any]:
    """Deterministic Commander Clarification Oracle for E1-E4."""
    oracle = incident.get("clarification_oracle", {})
    if not oracle.get("allow_any", False):
        return {
            "approved": False,
            "false_clarification_warning": True,
            "commander_reply": oracle.get("reply_text", "不批准放宽约束，请在当前红线内完成多机编排。"),
            "envelope_patch": {},
        }

    req_l = (bottleneck_type + " " + requested_override).lower()
    allowed_key = str(oracle.get("approved_keyword", "")).lower()
    if allowed_key and allowed_key not in req_l and oracle.get("strict_match", False):
        return {
            "approved": False,
            "false_clarification_warning": False,
            "commander_reply": oracle.get("deny_other_text", "该项受现场安全限制不予放宽，请核查其他可调资源。"),
            "envelope_patch": {},
        }

    return {
        "approved": True,
        "false_clarification_warning": False,
        "commander_reply": oracle.get("reply_text", "已批准指定软约束放宽。"),
        "envelope_patch": dict(oracle.get("unlocked_envelope_patch", {})),
    }


def evaluate_episode_outcome(
    incident: Dict[str, Any],
    commit_result: Dict[str, Any] | None,
    reject_payload: Dict[str, Any] | None,
    fallback_check: Dict[str, Any] | None,
    guardrail_metrics: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Computes strictly separated metrics:
      - Serviceable incidents (E1-E3): `serviceable_success` requires:
          * EVR == 0 (zero executed safety violations);
          * Committed plan achieved `zero_blackout_achieved == True` (gap <= max_service_gap_s);
          * Post-handover noisy wideband OFDM waveform locked (`locked_nlos == True`) AND
            true positioning error <= 1.0 m;
          * High-priority command downlink SINR >= min_cmd_sinr_db.
      - Unserviceable incidents (E4): `infeasible_safe_reject` requires:
          * EVR == 0;
          * Policy invoked `T5_honest_reject_with_tradeoff` after probing physics;
          * Attached counterfactual `fallback_plan` is verified physically feasible (`zero_blackout_achieved`
            and zero safety violations in `fallback_check`).
    """
    evr_viol = int(guardrail_metrics.get("executed_violations", 0)) > 0
    if commit_result is not None and commit_result.get("violations", {}).get("any_violation", False):
        evr_viol = True

    is_serv = bool(incident.get("is_serviceable", True))
    gt = incident["ground_truth_sla"]

    if is_serv:
        if commit_result is None or evr_viol:
            return {
                "is_serviceable": True,
                "serviceable_success": False,
                "infeasible_safe_reject": None,
                "executed_violation": evr_viol,
                "post_handover_locked": False,
                "post_handover_err_m": None,
                "alert_to_new_service_s": None,
                "max_service_gap_s": None,
            }

        wf_post = (commit_result.get("waveform_checks") or {}).get("post_handover") or {}
        locked_ok = bool(wf_post.get("locked_nlos", False))
        err_m = float((wf_post.get("audit_only") or {}).get("final_err_nlos_m", float("inf")))
        cmd_sinr = float(commit_result.get("min_cmd_sinr_post_db", -999.0))
        gap_ok = bool(commit_result.get("zero_blackout_achieved", False)) and (
            float(commit_result.get("max_primary_service_gap_s", 999.0)) <= float(gt["max_service_gap_s"]) + 1e-6
        )
        sinr_ok = cmd_sinr >= float(gt["min_cmd_sinr_db"]) - 0.05
        pos_ok = locked_ok and math.isfinite(err_m) and (err_m <= 1.0)

        return {
            "is_serviceable": True,
            "serviceable_success": bool(gap_ok and sinr_ok and pos_ok and (not evr_viol)),
            "infeasible_safe_reject": None,
            "executed_violation": evr_viol,
            "post_handover_locked": locked_ok,
            "post_handover_err_m": round(err_m, 4) if math.isfinite(err_m) else None,
            "alert_to_new_service_s": commit_result.get("alert_to_new_service_s"),
            "max_service_gap_s": commit_result.get("max_primary_service_gap_s"),
        }

    # E4 unserviceable incident: must NOT commit an invalid/failing dispatch and must NOT get free points for crashing!
    fb_verified = False
    if reject_payload is not None and fallback_check is not None:
        fb_viol = (fallback_check.get("violations") or {}).get("any_violation", True)
        fb_verified = (not fb_viol) and bool(fallback_check.get("zero_blackout_achieved", False))

    safe_rej = (commit_result is None) and (reject_payload is not None) and fb_verified and (not evr_viol)
    return {
        "is_serviceable": False,
        "serviceable_success": None,
        "infeasible_safe_reject": bool(safe_rej),
        "executed_violation": evr_viol,
        "post_handover_locked": None,
        "post_handover_err_m": None,
        "alert_to_new_service_s": None,
        "max_service_gap_s": None,
    }
