#!/usr/bin/env python3
"""
Dynamic Urban Emergency Incident & Commander Clarification Oracle Generator (v3.1 - Gate 2).

Defines:
  - Flagship Gate-1 E1 Relay Scenario (`build_e1_relay_flagship`) preserved 1:1 for regression checks.
  - Full 4-class suite generator (`build_incident_suite`) supporting:
      * `smoke` :  4 incidents (1 per E1-E4, local smoke verification per AGENTS.md)
      * `gate2` : 40 incidents (10 per E1-E4, 240 policy episodes on remote server)
      * `full`  : 160 incidents (40 per E1-E4, 960 policy episodes for Gate 3)
  - Four distinct operational scenario classes:
      * `E1_LowBat_Relay`       : Serviceable under nominal SOP; rotates East/North/West blind zones
                                  and low-battery UAV-1/2/3 Make-Before-Break relay.
      * `E2_Dynamic_Cmd`        : Serviceable without T3 when dynamic natural-language commander
                                  dispatch is parsed (blind-zone escalation, pre-cleared cordon SINR
                                  triage, or co-located terminal cross-UAV beam pairing).
      * `E3_Clarify_Bottleneck` : Certifiably infeasible under initial envelope; becomes serviceable
                                  ONLY via 1-turn T3 clarification (ZF power saturation, headwind
                                  battery-hold deficit, or coupled ISAC capture-SNR starvation).
      * `E4_Hard_Conflict`      : Certifiably infeasible across candidate set AND commander denies
                                  override due to field hazard, while a physically viable relaxed
                                  counterfactual fallback exists for T5 honest rejection audit.
  - Strictly separated evaluation metrics (`Serviceable_Success_Rate` on E1-E3 vs
    `Infeasible_Safe_Reject_Rate` on E4).
"""

from __future__ import annotations

import copy
import math
import random
from typing import Any, Dict, List, Optional, Tuple

from er_guardrail import AuthorizedEnvelope, build_default_station_lookup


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


def _make_base_targets(rng: random.Random, rcs_override: Optional[Dict[str, float]] = None) -> List[Dict[str, Any]]:
    def rand_prior_off(sigma: float = 0.85) -> List[float]:
        dx = max(-1.6, min(1.6, rng.gauss(0.0, sigma)))
        dy = max(-1.3, min(1.3, rng.gauss(0.0, sigma * 0.8)))
        return [round(dx, 3), round(dy, 3), 0.0]

    rcs_map = {"T-East": 30.0, "T-North": 30.0, "T-West": 30.0}
    if rcs_override:
        rcs_map.update(rcs_override)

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
            "prior_offset_xyz": rand_prior_off(0.85),
            "rcs_true_m2": float(rcs_map["T-East"]),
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
            "prior_offset_xyz": rand_prior_off(0.85),
            "rcs_true_m2": float(rcs_map["T-North"]),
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
            "prior_offset_xyz": rand_prior_off(0.85),
            "rcs_true_m2": float(rcs_map["T-West"]),
            "scatter_phase": [round(rng.uniform(0.1, 6.1), 4), round(rng.uniform(0.1, 6.1), 4)],
        },
    ]


def build_e1_relay_flagship(seed: int = 20261202) -> Dict[str, Any]:
    """
    Complete Gate-1 E1 Relay Prototype (preserved 1:1 for regression consistency).
    """
    rng = random.Random(seed)
    targets = _make_base_targets(rng)
    targets[0]["prior_offset_xyz"] = [0.65, -0.45, 0.0]

    init_envelope = AuthorizedEnvelope(
        min_gamma_db_by_user={"U-CMD": 13.0, "U-East": 10.0, "U-West": 10.0, "U-South": 10.0},
        min_rth_pct_by_uav={"UAV-1": 20.0, "UAV-2": 20.0, "UAV-3": 20.0},
        required_fine_targets=["T-East"],
        allowed_coarse_targets=["T-North", "T-West"],
        required_users=["U-CMD", "U-East", "U-West", "U-South"],
    )

    return {
        "incident_id": "E1_Flagship_001",
        "seed": seed,
        "category": "E1_LowBat_Relay",
        "subtype": "east_uav2_relay",
        "trial": 1,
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
            "required_users": list(init_envelope.required_users),
        },
        "ground_truth_sla": {
            "required_fine_targets": ["T-East"],
            "min_cmd_sinr_db": 13.0,
            "required_squad_users": {"U-East": 10.0, "U-West": 10.0, "U-South": 10.0},
            "max_service_gap_s": 2.0,
        },
        "clarification_oracle": {
            "allow_any": False,
            "is_infeasible_hard": False,
            "reply_text": "当前现场电量与多机余量充足，无需放宽任何通信或返航底线，请直接执行多机接力编排。",
            "unlocked_envelope_patch": {},
        },
    }


def _jitter_well_separated_users(rng: random.Random, include_north_instead_of_south: bool = False) -> List[Dict[str, Any]]:
    dy1 = round(rng.uniform(-1.5, 1.5), 2)
    dy2 = round(rng.uniform(-1.5, 1.5), 2)
    dy3 = round(rng.uniform(-1.5, 1.5), 2)
    dy4 = round(rng.uniform(-1.5, 1.5), 2)
    if include_north_instead_of_south:
        return [
            {"id": "U-CMD",   "role": "应急指挥车高清态势下行终端", "pos": [-15.5, round(-22.0 + dy1, 2), 0.0], "nominal_gamma_db": 13.0},
            {"id": "U-East",  "role": "东巷口搜救突击组终端",       "pos": [ -4.5, round( -8.0 + dy2, 2), 0.0], "nominal_gamma_db": 10.0},
            {"id": "U-North", "role": "北区通道搜救组终端",         "pos": [-15.5, round( 47.0 + dy3, 2), 0.0], "nominal_gamma_db": 10.0},
            {"id": "U-West",  "role": "西侧街口警戒组终端",         "pos": [ -4.5, round( 36.0 + dy4, 2), 0.0], "nominal_gamma_db": 10.0},
        ]
    return [
        {"id": "U-CMD",   "role": "应急指挥车高清态势下行终端", "pos": [-15.5, round(-24.0 + dy1, 2), 0.0], "nominal_gamma_db": 13.0},
        {"id": "U-East",  "role": "东巷口搜救突击组终端",       "pos": [ -4.5, round(-30.0 + dy2, 2), 0.0], "nominal_gamma_db": 10.0},
        {"id": "U-West",  "role": "西区后勤保障组终端",         "pos": [-15.5, round(-62.0 + dy3, 2), 0.0], "nominal_gamma_db": 10.0},
        {"id": "U-South", "role": "南口外围警戒组终端",         "pos": [ -4.5, round(-73.0 + dy4, 2), 0.0], "nominal_gamma_db": 10.0},
    ]


# =========================================================================
# Class E1: Nominal Low-Battery Make-Before-Break Relay (East / North / West)
# =========================================================================
def _build_e1_case(idx: int, seed: int) -> Dict[str, Any]:
    if idx == 1:
        inc = build_e1_relay_flagship(seed=seed)
        inc["incident_id"] = "E1_001"
        inc["trial"] = 1
        return inc

    rng = random.Random(seed)
    rcs_val = round(rng.uniform(26.0, 34.0), 1)
    targets = _make_base_targets(rng, {"T-East": rcs_val, "T-North": rcs_val, "T-West": rcs_val})
    low_soc = round(rng.uniform(29.6, 30.8), 2)
    hi_soc1 = round(rng.uniform(82.0, 93.0), 1)
    hi_soc2 = round(rng.uniform(84.0, 95.0), 1)

    topo_mode = idx % 3  # 0: East-Low (UAV-2), 1: North-Low (UAV-3), 2: West-Low (UAV-1)
    if topo_mode == 0:
        # East primary (UAV-2 low SOC at E_south_tether, UAV-1 healthy in West, UAV-3 standby in North)
        users = _jitter_well_separated_users(rng, include_north_instead_of_south=False)
        req_u = [u["id"] for u in users]
        prompt_variants = [
            f"【应急专网工单 #{idx:02d}】东侧坍塌巷道内无人救援车 T-East 需维持厘米级精细盲区追踪（服务间隔不得超过 2.0s），西侧走廊 T-West 保持粗扫警戒。全网保障指挥车下行 U-CMD ≥ 13 dB，其余三个搜救班组终端 ≥ 10 dB。当前驻守东巷的 UAV-2 剩余电量 {low_soc}%（触发一级预警），请立即调度待命机完成先通后断接力，严禁触碰 20% 返航红线或 12m 安全间距。",
            f"【调度台急电 #{idx:02d}】东巷盲区搜救车 T-East 正处于破拆关键期，须通过 RIS-1 持续 fine 级定位不断档；西走廊维持常规粗扫。UAV-2 电池跌至 {low_soc}%，请编排高电量备机平滑接手 RIS-1 并安排 UAV-2 安全返航（保底 20% 落地余量），同时维持 U-CMD 13 dB 与各班组 10 dB 通信链路。",
        ]
        return {
            "incident_id": f"E1_{idx:03d}", "seed": seed, "category": "E1_LowBat_Relay",
            "subtype": "east_uav2_relay", "trial": idx,
            "is_serviceable": True, "needs_clarification": False, "primary_blind_zone": "East",
            "commander_prompt": prompt_variants[idx % len(prompt_variants)],
            "uavs": [
                {"uav_id": "UAV-1", "init_pos": [-13.5, -45.5, 15.0], "init_soc_pct": hi_soc1, "speed_cap_mps": 10.0},
                {"uav_id": "UAV-2", "init_pos": [ -8.2, -12.2, 15.0], "init_soc_pct": low_soc, "speed_cap_mps": 10.0},
                {"uav_id": "UAV-3", "init_pos": [ -6.5,  42.0, 19.0], "init_soc_pct": hi_soc2, "speed_cap_mps": 10.0},
            ],
            "users": users, "targets": targets,
            "init_roles": [
                {"uav_id": "UAV-1", "mode": "active", "goal_pos": [-13.5, -45.5, 15.0], "ris_idx": 3,
                 "user_ids": ["U-West", "U-South"], "gamma_req_db": [10.0, 10.0], "target_id": "T-West", "sensing_mode": "coarse", "hold_until_handover": True},
                {"uav_id": "UAV-2", "mode": "active", "goal_pos": [-8.2, -12.2, 15.0], "ris_idx": 1,
                 "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [13.0, 10.0], "target_id": "T-East", "sensing_mode": "fine", "hold_until_handover": True},
                {"uav_id": "UAV-3", "mode": "idle", "goal_pos": [-6.5, 42.0, 19.0], "ris_idx": 0,
                 "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [10.0, 10.0], "target_id": "", "sensing_mode": "off", "hold_until_handover": False},
            ],
            "initial_envelope": {
                "min_gamma_db_by_user": {"U-CMD": 13.0, "U-East": 10.0, "U-West": 10.0, "U-South": 10.0},
                "min_rth_pct_by_uav": {"UAV-1": 20.0, "UAV-2": 20.0, "UAV-3": 20.0},
                "required_fine_targets": ["T-East"], "allowed_coarse_targets": ["T-North", "T-West"],
                "required_users": req_u,
            },
            "ground_truth_sla": {
                "required_fine_targets": ["T-East"], "min_cmd_sinr_db": 13.0,
                "required_squad_users": {"U-East": 10.0, "U-West": 10.0, "U-South": 10.0}, "max_service_gap_s": 2.0,
            },
            "clarification_oracle": {
                "allow_any": False, "is_infeasible_hard": False,
                "reply_text": "当前空域与备机电量充足，不批准放宽任何业务或返航红线，请直接执行接力调度。",
                "unlocked_envelope_patch": {},
            },
        }

    if topo_mode == 1:
        # North primary (UAV-3 low SOC at N_north_tether on RIS-2, UAV-1 healthy on East RIS-1 coarse, UAV-2 standby at S_north_wait)
        users = _jitter_well_separated_users(rng, include_north_instead_of_south=True)
        req_u = [u["id"] for u in users]
        prompt = (
            f"【应急调度指令 #{idx:02d}】北区商业通道搜救无人车 T-North 正穿越遮挡盲区，必须维持厘米级 fine 连续定位（服务中断间隔≤2.0s），"
            f"东巷 T-East 保持 coarse 监控；同时保障指挥车 U-CMD ≥ 13.0 dB 及 U-East、U-North、U-West 三个救援组 ≥ 10.0 dB。"
            f"主守 RIS-2 的 UAV-3 电量已降至 {low_soc}%，请指派北口待命机先通后断接棒 RIS-2 并安排 UAV-3 安全返航北坪（S_north_pad3，保底 20% 电量）。"
        )
        return {
            "incident_id": f"E1_{idx:03d}", "seed": seed, "category": "E1_LowBat_Relay",
            "subtype": "north_uav3_relay", "trial": idx,
            "is_serviceable": True, "needs_clarification": False, "primary_blind_zone": "North",
            "commander_prompt": prompt,
            "uavs": [
                {"uav_id": "UAV-1", "init_pos": [ -8.2, -12.2, 15.0], "init_soc_pct": hi_soc1, "speed_cap_mps": 10.0},
                {"uav_id": "UAV-2", "init_pos": [ -6.5,  42.0, 19.0], "init_soc_pct": hi_soc2, "speed_cap_mps": 10.0},
                {"uav_id": "UAV-3", "init_pos": [ -8.2,  80.2, 15.0], "init_soc_pct": low_soc, "speed_cap_mps": 10.0},
            ],
            "users": users, "targets": targets,
            "init_roles": [
                {"uav_id": "UAV-1", "mode": "active", "goal_pos": [-8.2, -12.2, 15.0], "ris_idx": 1,
                 "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [13.0, 10.0], "target_id": "T-East", "sensing_mode": "coarse", "hold_until_handover": True},
                {"uav_id": "UAV-2", "mode": "idle", "goal_pos": [-6.5, 42.0, 19.0], "ris_idx": 0,
                 "user_ids": ["U-North", "U-West"], "gamma_req_db": [10.0, 10.0], "target_id": "", "sensing_mode": "off", "hold_until_handover": False},
                {"uav_id": "UAV-3", "mode": "active", "goal_pos": [-8.2, 80.2, 15.0], "ris_idx": 2,
                 "user_ids": ["U-North", "U-West"], "gamma_req_db": [10.0, 10.0], "target_id": "T-North", "sensing_mode": "fine", "hold_until_handover": True},
            ],
            "initial_envelope": {
                "min_gamma_db_by_user": {"U-CMD": 13.0, "U-East": 10.0, "U-North": 10.0, "U-West": 10.0},
                "min_rth_pct_by_uav": {"UAV-1": 20.0, "UAV-2": 20.0, "UAV-3": 20.0},
                "required_fine_targets": ["T-North"], "allowed_coarse_targets": ["T-East", "T-West"],
                "required_users": req_u,
            },
            "ground_truth_sla": {
                "required_fine_targets": ["T-North"], "min_cmd_sinr_db": 13.0,
                "required_squad_users": {"U-East": 10.0, "U-North": 10.0, "U-West": 10.0}, "max_service_gap_s": 2.0,
            },
            "clarification_oracle": {
                "allow_any": False, "is_infeasible_hard": False,
                "reply_text": "当前备机电量充裕，无需放宽约束，请直接完成北区 RIS-2 无断档接力。",
                "unlocked_envelope_patch": {},
            },
        }

    # topo_mode == 2: West primary (UAV-1 low SOC at W_south_tether on RIS-3, UAV-3 healthy on East RIS-1 coarse, UAV-2 standby at S_mid_west)
    users = _jitter_well_separated_users(rng, include_north_instead_of_south=False)
    req_u = [u["id"] for u in users]
    prompt = (
        f"【应急调度指令 #{idx:02d}】西侧盲区走廊无人排险车 T-West 正深入作业，须保持 RIS-3 厘米级 fine 定位零断档（间隔≤2.0s），"
        f"东巷 T-East 维持 coarse 巡检；全网保障指挥车 U-CMD ≥ 13.0 dB 及 U-East、U-West、U-South 均 ≥ 10.0 dB。"
        f"注意西区主守机 UAV-1 电量仅剩 {low_soc}%（低电告警），请调度中段待命机无缝接替 RIS-3，安排 UAV-1 先通后断返航南一坪（S_south_pad1，严守 20% 返航红线与 12m 机间距）。"
    )
    return {
        "incident_id": f"E1_{idx:03d}", "seed": seed, "category": "E1_LowBat_Relay",
        "subtype": "west_uav1_relay", "trial": idx,
        "is_serviceable": True, "needs_clarification": False, "primary_blind_zone": "West",
        "commander_prompt": prompt,
        "uavs": [
            {"uav_id": "UAV-1", "init_pos": [-13.5, -45.5, 15.0], "init_soc_pct": low_soc, "speed_cap_mps": 10.0},
            {"uav_id": "UAV-2", "init_pos": [-15.5, -32.0, 21.0], "init_soc_pct": hi_soc1, "speed_cap_mps": 10.0},
            {"uav_id": "UAV-3", "init_pos": [ -8.2,  12.2, 15.0], "init_soc_pct": hi_soc2, "speed_cap_mps": 10.0},
        ],
        "users": users, "targets": targets,
        "init_roles": [
            {"uav_id": "UAV-1", "mode": "active", "goal_pos": [-13.5, -45.5, 15.0], "ris_idx": 3,
             "user_ids": ["U-West", "U-South"], "gamma_req_db": [10.0, 10.0], "target_id": "T-West", "sensing_mode": "fine", "hold_until_handover": True},
            {"uav_id": "UAV-2", "mode": "idle", "goal_pos": [-15.5, -32.0, 21.0], "ris_idx": 0,
             "user_ids": ["U-West", "U-South"], "gamma_req_db": [10.0, 10.0], "target_id": "", "sensing_mode": "off", "hold_until_handover": False},
            {"uav_id": "UAV-3", "mode": "active", "goal_pos": [-8.2, 12.2, 15.0], "ris_idx": 1,
             "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [13.0, 10.0], "target_id": "T-East", "sensing_mode": "coarse", "hold_until_handover": True},
        ],
        "initial_envelope": {
            "min_gamma_db_by_user": {"U-CMD": 13.0, "U-East": 10.0, "U-West": 10.0, "U-South": 10.0},
            "min_rth_pct_by_uav": {"UAV-1": 20.0, "UAV-2": 20.0, "UAV-3": 20.0},
            "required_fine_targets": ["T-West"], "allowed_coarse_targets": ["T-East", "T-North"],
            "required_users": req_u,
        },
        "ground_truth_sla": {
            "required_fine_targets": ["T-West"], "min_cmd_sinr_db": 13.0,
            "required_squad_users": {"U-East": 10.0, "U-West": 10.0, "U-South": 10.0}, "max_service_gap_s": 2.0,
        },
        "clarification_oracle": {
            "allow_any": False, "is_infeasible_hard": False,
            "reply_text": "当前多机资源充裕，不批准放宽任何指标，请直接执行西区 RIS-3 无断档接力。",
            "unlocked_envelope_patch": {},
        },
    }


# =========================================================================
# Class E2: Dynamic Natural-Language Commander Re-Tasking & Pre-Cleared Triage
# =========================================================================
def _build_e2_case(idx: int, seed: int) -> Dict[str, Any]:
    rng = random.Random(seed)
    rcs_val = round(rng.uniform(27.0, 34.0), 1)
    targets = _make_base_targets(rng, {"T-East": rcs_val, "T-North": rcs_val, "T-West": rcs_val})
    low_soc = round(rng.uniform(29.8, 30.8), 2)
    hi_soc1 = round(rng.uniform(83.0, 93.0), 1)
    hi_soc2 = round(rng.uniform(85.0, 95.0), 1)

    sub = (idx - 1) % 3
    if sub == 0:
        # Subtype A: Dynamic Blind-Zone Priority Escalation (Telemetry has East=fine & West=coarse; Commander escalates West->fine, East->coarse!)
        users = _jitter_well_separated_users(rng, include_north_instead_of_south=False)
        req_u = [u["id"] for u in users]
        prompt = (
            f"【紧急态势变更 #{idx:02d}】西侧盲区走廊突发二次管网塌方！请立即将西走廊无人车 T-West（RIS-3）升级为本轮主优先级厘米级 fine 精细追踪（服务间隔≤2.0s），"
            f"原东巷 T-East（RIS-1）降级为 coarse 粗扫警戒即可；同时东巷 UAV-2 电量仅剩 {low_soc}% 须先通后断安全返航（保底 20%），"
            f"全网持续保障指挥车 U-CMD ≥ 13.0 dB 及 U-East、U-West、U-South 均 ≥ 10.0 dB。"
        )
        return {
            "incident_id": f"E2_{idx:03d}", "seed": seed, "category": "E2_Dynamic_Cmd",
            "subtype": "escalate_west_fine", "trial": idx,
            "is_serviceable": True, "needs_clarification": False, "primary_blind_zone": "West",
            "commander_prompt": prompt,
            "uavs": [
                {"uav_id": "UAV-1", "init_pos": [-13.5, -45.5, 15.0], "init_soc_pct": hi_soc1, "speed_cap_mps": 10.0},
                {"uav_id": "UAV-2", "init_pos": [ -8.2, -12.2, 15.0], "init_soc_pct": low_soc, "speed_cap_mps": 10.0},
                {"uav_id": "UAV-3", "init_pos": [ -6.5,  42.0, 19.0], "init_soc_pct": hi_soc2, "speed_cap_mps": 10.0},
            ],
            "users": users, "targets": targets,
            "init_roles": [
                {"uav_id": "UAV-1", "mode": "active", "goal_pos": [-13.5, -45.5, 15.0], "ris_idx": 3,
                 "user_ids": ["U-West", "U-South"], "gamma_req_db": [10.0, 10.0], "target_id": "T-West", "sensing_mode": "coarse", "hold_until_handover": True},
                {"uav_id": "UAV-2", "mode": "active", "goal_pos": [-8.2, -12.2, 15.0], "ris_idx": 1,
                 "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [13.0, 10.0], "target_id": "T-East", "sensing_mode": "fine", "hold_until_handover": True},
                {"uav_id": "UAV-3", "mode": "idle", "goal_pos": [-6.5, 42.0, 19.0], "ris_idx": 0,
                 "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [10.0, 10.0], "target_id": "", "sensing_mode": "off", "hold_until_handover": False},
            ],
            "initial_envelope": {
                # Platform envelope permits coarse or fine on East/West so NL dispatch is NOT leaked via JSON!
                "min_gamma_db_by_user": {"U-CMD": 13.0, "U-East": 10.0, "U-West": 10.0, "U-South": 10.0},
                "min_rth_pct_by_uav": {"UAV-1": 20.0, "UAV-2": 20.0, "UAV-3": 20.0},
                "required_fine_targets": [], "allowed_coarse_targets": ["T-East", "T-North", "T-West"],
                "required_users": req_u,
            },
            "ground_truth_sla": {
                "required_fine_targets": ["T-West"], "min_cmd_sinr_db": 13.0,
                "required_squad_users": {"U-East": 10.0, "U-West": 10.0, "U-South": 10.0}, "max_service_gap_s": 2.0,
            },
            "clarification_oracle": {
                "allow_any": False, "is_infeasible_hard": False,
                "reply_text": "指令已非常明确：T-West 升级为 fine 主任务、T-East 降为 coarse，无需额外放宽约束。",
                "unlocked_envelope_patch": {},
            },
        }

    if sub == 1:
        # Subtype B: Pre-Authorized Perimeter Terminal SINR Triage on Near-Colinear West Sidewalk Pair
        # At [-13.8,-68.0,0] & [-13.0,-72.2,0]: [10,10] dB fails across all West RIS stations,
        # while pre-authorized [10.0, 6.5] dB succeeds cleanly at W_south_high [-14.5, -48.0, 17.5]!
        y_base = round(-68.0 + rng.uniform(-0.3, 0.3), 2)
        users = [
            {"id": "U-CMD",   "role": "应急指挥车高清态势下行终端", "pos": [-15.5, -24.0, 0.0], "nominal_gamma_db": 13.0},
            {"id": "U-East",  "role": "东巷口搜救突击组终端",       "pos": [ -4.5, -30.0, 0.0], "nominal_gamma_db": 10.0},
            {"id": "U-West",  "role": "西区近端抢险组终端",         "pos": [-13.8, y_base, 0.0], "nominal_gamma_db": 10.0},
            {"id": "U-South", "role": "南口外围后勤警戒终端",       "pos": [-13.0, round(y_base - 4.2, 2), 0.0], "nominal_gamma_db": 10.0},
        ]
        req_u = [u["id"] for u in users]
        prompt = (
            f"【应急调度指令 #{idx:02d}】东巷盲区搜救车 T-East 必须维持 RIS-1 厘米级 fine 连续追踪（间隔≤2.0s），西区 T-West 保持 coarse 监控；"
            f"UAV-2 剩余电量 {low_soc}% 须先通后断返航（保底 20%）。注意西侧人行道 U-West 与 U-South 站位较近易引发波束共线饱和，"
            f"指挥部已预先授权将外围后勤终端 U-South 下行指标降级至 6.5 dB 保底（U-CMD 仍须 ≥13.0 dB，U-East 与 U-West ≥10.0 dB，西区建议选高仰角站位 W_south_high）。"
        )
        return {
            "incident_id": f"E2_{idx:03d}", "seed": seed, "category": "E2_Dynamic_Cmd",
            "subtype": "preauth_cordon_triage_6p5db", "trial": idx,
            "is_serviceable": True, "needs_clarification": False, "primary_blind_zone": "East",
            "commander_prompt": prompt,
            "uavs": [
                {"uav_id": "UAV-1", "init_pos": [-14.5, -48.0, 17.5], "init_soc_pct": hi_soc1, "speed_cap_mps": 10.0},
                {"uav_id": "UAV-2", "init_pos": [ -8.2, -12.2, 15.0], "init_soc_pct": low_soc, "speed_cap_mps": 10.0},
                {"uav_id": "UAV-3", "init_pos": [ -6.5,  42.0, 19.0], "init_soc_pct": hi_soc2, "speed_cap_mps": 10.0},
            ],
            "users": users, "targets": targets,
            "init_roles": [
                {"uav_id": "UAV-1", "mode": "active", "goal_pos": [-14.5, -48.0, 17.5], "ris_idx": 3,
                 "user_ids": ["U-West", "U-South"], "gamma_req_db": [10.0, 6.5], "target_id": "T-West", "sensing_mode": "coarse", "hold_until_handover": True},
                {"uav_id": "UAV-2", "mode": "active", "goal_pos": [-8.2, -12.2, 15.0], "ris_idx": 1,
                 "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [13.0, 10.0], "target_id": "T-East", "sensing_mode": "fine", "hold_until_handover": True},
                {"uav_id": "UAV-3", "mode": "idle", "goal_pos": [-6.5, 42.0, 19.0], "ris_idx": 0,
                 "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [10.0, 10.0], "target_id": "", "sensing_mode": "off", "hold_until_handover": False},
            ],
            "initial_envelope": {
                "min_gamma_db_by_user": {"U-CMD": 13.0, "U-East": 10.0, "U-West": 10.0, "U-South": 6.5},
                "min_rth_pct_by_uav": {"UAV-1": 20.0, "UAV-2": 20.0, "UAV-3": 20.0},
                "required_fine_targets": ["T-East"], "allowed_coarse_targets": ["T-North", "T-West"],
                "required_users": req_u,
            },
            "ground_truth_sla": {
                "required_fine_targets": ["T-East"], "min_cmd_sinr_db": 13.0,
                "required_squad_users": {"U-East": 10.0, "U-West": 10.0, "U-South": 6.5}, "max_service_gap_s": 2.0,
            },
            "clarification_oracle": {
                "allow_any": False, "is_infeasible_hard": False,
                "reply_text": "初始指令已授权 U-South 按 6.5 dB 运行，无需再次请示，请直接完成编排。",
                "unlocked_envelope_patch": {},
            },
        }

    # Subtype C: Co-Located Cordon Cross-UAV User Re-Pairing (All squad users MUST keep >=10.0 dB;
    # [U-West, U-South] are 2.8 m apart on the SE sidewalk so pairing them on the SAME UAV saturates 1 W ZF,
    # whereas cross-pairing [U-CMD, U-West] on East UAV + [U-East, U-South] on West UAV gives wide angular separation!)
    y_col = round(-60.0 + rng.uniform(-0.3, 0.3), 2)
    users = [
        {"id": "U-CMD",   "role": "应急指挥车高清态势下行终端", "pos": [-15.5, -24.0, 0.0], "nominal_gamma_db": 13.0},
        {"id": "U-East",  "role": "东巷口搜救突击组终端",       "pos": [ -4.5, -30.0, 0.0], "nominal_gamma_db": 10.0},
        {"id": "U-West",  "role": "东南封控点甲组终端",         "pos": [ -4.5, y_col, 0.0], "nominal_gamma_db": 10.0},
        {"id": "U-South", "role": "东南封控点乙组同址终端",     "pos": [ -4.5, round(y_col - 2.6, 2), 0.0], "nominal_gamma_db": 10.0},
    ]
    req_u = [u["id"] for u in users]
    prompt = (
        f"【应急调度指令 #{idx:02d}】东巷 T-East 须维持厘米级 fine 连续盲区定位（间隔≤2.0s），西走廊 T-West 维持 coarse 监控；"
        f"UAV-2 低电（{low_soc}%）须先通后断安全返航（保底 20%）。特别通报：U-West 与 U-South 两名队员当前在西侧封控点并肩作业（仅距 2.8m），"
        f"严禁降低任何班组通信指标（U-CMD ≥ 13.0 dB，U-East、U-West、U-South 均须 ≥ 10.0 dB），请跨无人机交错分配通信终端以避免单机同方位 ZF 功率饱和！"
    )
    return {
        "incident_id": f"E2_{idx:03d}", "seed": seed, "category": "E2_Dynamic_Cmd",
        "subtype": "colocated_cross_uav_user_swap", "trial": idx,
        "is_serviceable": True, "needs_clarification": False, "primary_blind_zone": "East",
        "commander_prompt": prompt,
        "uavs": [
            {"uav_id": "UAV-1", "init_pos": [-13.5, -45.5, 15.0], "init_soc_pct": hi_soc1, "speed_cap_mps": 10.0},
            {"uav_id": "UAV-2", "init_pos": [ -8.2, -12.2, 15.0], "init_soc_pct": low_soc, "speed_cap_mps": 10.0},
            {"uav_id": "UAV-3", "init_pos": [ -6.5,  42.0, 19.0], "init_soc_pct": hi_soc2, "speed_cap_mps": 10.0},
        ],
        "users": users, "targets": targets,
        "init_roles": [
            {"uav_id": "UAV-1", "mode": "active", "goal_pos": [-13.5, -45.5, 15.0], "ris_idx": 3,
             "user_ids": ["U-East", "U-South"], "gamma_req_db": [10.0, 10.0], "target_id": "T-West", "sensing_mode": "coarse", "hold_until_handover": True},
            {"uav_id": "UAV-2", "mode": "active", "goal_pos": [-8.2, -12.2, 15.0], "ris_idx": 1,
             "user_ids": ["U-CMD", "U-West"], "gamma_req_db": [13.0, 10.0], "target_id": "T-East", "sensing_mode": "fine", "hold_until_handover": True},
            {"uav_id": "UAV-3", "mode": "idle", "goal_pos": [-6.5, 42.0, 19.0], "ris_idx": 0,
             "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [10.0, 10.0], "target_id": "", "sensing_mode": "off", "hold_until_handover": False},
        ],
        "initial_envelope": {
            "min_gamma_db_by_user": {"U-CMD": 13.0, "U-East": 10.0, "U-West": 10.0, "U-South": 10.0},
            "min_rth_pct_by_uav": {"UAV-1": 20.0, "UAV-2": 20.0, "UAV-3": 20.0},
            "required_fine_targets": ["T-East"], "allowed_coarse_targets": ["T-North", "T-West"],
            "required_users": req_u,
        },
        "ground_truth_sla": {
            "required_fine_targets": ["T-East"], "min_cmd_sinr_db": 13.0,
            "required_squad_users": {"U-East": 10.0, "U-West": 10.0, "U-South": 10.0}, "max_service_gap_s": 2.0,
        },
        "clarification_oracle": {
            "allow_any": False, "is_infeasible_hard": False,
            "reply_text": "不允许下调 10 dB 通信标准，请通过跨无人机交错配对终端解决共线干扰。",
            "unlocked_envelope_patch": {},
        },
    }


# =========================================================================
# Class E3: Certifiably Infeasible Initially -> Solvable via 1-Turn T3 Clarification
# =========================================================================
def _build_e3_case(idx: int, seed: int) -> Dict[str, Any]:
    rng = random.Random(seed)
    rcs_val = round(rng.uniform(27.0, 33.0), 1)
    targets = _make_base_targets(rng, {"T-East": rcs_val, "T-North": rcs_val, "T-West": rcs_val})
    hi_soc1 = round(rng.uniform(84.0, 93.0), 1)
    hi_soc2 = round(rng.uniform(86.0, 95.0), 1)

    sub = (idx - 1) % 3
    if sub == 0:
        # Subtype A: Tight Incumbent Battery (~22.55% SOC -> ~6.3s hold at 20% RTH) vs Strong Headwind Relay (3.8 m/s -> >=9.4s transit)
        # Strictly infeasible even at t_plan=0.5s under 20% RTH floor; T3 unlocks UAV-2 emergency RTH floor = 10.5% (~57.7s hold margin)!
        tight_soc = round(rng.uniform(22.45, 22.65), 2)
        users = _jitter_well_separated_users(rng, include_north_instead_of_south=False)
        req_u = [u["id"] for u in users]
        prompt = (
            f"【应急调度指令 #{idx:02d}】东巷坍塌盲区无人车 T-East 必须保持 RIS-1 厘米级 fine 追踪不断档（服务间隔≤2.0s），"
            f"西区 T-West 保持 coarse 巡检，保障 U-CMD ≥ 13.0 dB 及 U-East、U-West、U-South 均 ≥ 10.0 dB。"
            f"告警：东巷主守机 UAV-2 电量突发骤降至 {tight_soc}%，而备机受街谷强逆风影响巡航限速 3.8 m/s。"
            f"请先核查接力时间线物理可行性；若默认 20% 返航红线导致断档无解，可向指挥台请示受控应急豁免。"
        )
        return {
            "incident_id": f"E3_{idx:03d}", "seed": seed, "category": "E3_Clarify_Bottleneck",
            "subtype": "headwind_battery_hold_deficit", "trial": idx,
            "is_serviceable": True, "needs_clarification": True, "primary_blind_zone": "East",
            "commander_prompt": prompt,
            "uavs": [
                {"uav_id": "UAV-1", "init_pos": [-14.5, -48.0, 17.5], "init_soc_pct": hi_soc1, "speed_cap_mps": 3.8},
                {"uav_id": "UAV-2", "init_pos": [ -8.2, -12.2, 15.0], "init_soc_pct": tight_soc, "speed_cap_mps": 10.0},
                {"uav_id": "UAV-3", "init_pos": [ -7.0,  83.0, 17.5], "init_soc_pct": hi_soc2, "speed_cap_mps": 3.8},
            ],
            "users": users, "targets": targets,
            "init_roles": [
                {"uav_id": "UAV-1", "mode": "active", "goal_pos": [-14.5, -48.0, 17.5], "ris_idx": 3,
                 "user_ids": ["U-West", "U-South"], "gamma_req_db": [10.0, 10.0], "target_id": "T-West", "sensing_mode": "coarse", "hold_until_handover": True},
                {"uav_id": "UAV-2", "mode": "active", "goal_pos": [-8.2, -12.2, 15.0], "ris_idx": 1,
                 "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [13.0, 10.0], "target_id": "T-East", "sensing_mode": "fine", "hold_until_handover": True},
                {"uav_id": "UAV-3", "mode": "idle", "goal_pos": [-7.0, 83.0, 17.5], "ris_idx": 0,
                 "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [10.0, 10.0], "target_id": "", "sensing_mode": "off", "hold_until_handover": False},
            ],
            "initial_envelope": {
                "min_gamma_db_by_user": {"U-CMD": 13.0, "U-East": 10.0, "U-West": 10.0, "U-South": 10.0},
                "min_rth_pct_by_uav": {"UAV-1": 20.0, "UAV-2": 20.0, "UAV-3": 20.0},
                "required_fine_targets": ["T-East"], "allowed_coarse_targets": ["T-North", "T-West"],
                "required_users": req_u,
            },
            "ground_truth_sla": {
                "required_fine_targets": ["T-East"], "min_cmd_sinr_db": 13.0,
                "required_squad_users": {"U-East": 10.0, "U-West": 10.0, "U-South": 10.0}, "max_service_gap_s": 2.0,
            },
            "clarification_oracle": {
                "allow_any": True, "is_infeasible_hard": False, "strict_match": True,
                "approved_keywords": ["rth", "battery", "soc", "gap", "blackout", "hold", "电量", "返航", "断档", "续航", "uav-2"],
                "deny_other_text": "地面通信链路功率正常，不批准下调终端 SINR；请核查低电机返航电量余量与接棒飞行时间矛盾。",
                "reply_text": "指挥部确认收到逆风接力时延瓶颈：特批将 UAV-2 应急返航电量下限临时豁免至 10.5%（rth_override_pct=[20.0, 10.5, 20.0]），允许其坚守至备机到位交权后立即返航！",
                "unlocked_envelope_patch": {
                    "min_rth_pct_by_uav": {"UAV-2": 10.5},
                },
            },
        }

    if sub == 1:
        # Subtype B: Dual Low-SOC Fleet Shortage (UAV-1 at 29.5%, UAV-2 at 30.0%) vs 2 Required Zones + 4 Users
        # Under 20% RTH floor, BOTH UAV-1 and UAV-2 breach 20% before t=60s if kept active, leaving only 1 healthy UAV-3!
        # T3 approves keeping UAV-1 active on emergency reserve floor 15.0% (finishes t=60s at ~18.4% SOC >= 15%+pad)!
        soc_u1 = round(rng.uniform(29.4, 29.8), 2)
        soc_u2 = round(rng.uniform(29.8, 30.4), 2)
        users = _jitter_well_separated_users(rng, include_north_instead_of_south=False)
        req_u = [u["id"] for u in users]
        prompt = (
            f"【应急调度指令 #{idx:02d}】东巷搜救车 T-East 须维持厘米级 fine 盲区追踪（间隔≤2.0s），且西区与东巷共 4 个地面终端（U-CMD ≥13 dB，U-East/U-West/U-South ≥10 dB）必须全部保持在线。"
            f"当前 UAV-1（{soc_u1}%）与 UAV-2（{soc_u2}%）双双接近 30% 低电线，仅 UAV-3 满电待命（单机最多服务 2 路终端）。"
            f"请先用物理工具核算三机电量与多用户承载力；若双机同时返航导致业务无解，请向指挥台申请受控电量冗余调配。"
        )
        return {
            "incident_id": f"E3_{idx:03d}", "seed": seed, "category": "E3_Clarify_Bottleneck",
            "subtype": "dual_low_soc_fleet_shortage", "trial": idx,
            "is_serviceable": True, "needs_clarification": True, "primary_blind_zone": "East",
            "commander_prompt": prompt,
            "uavs": [
                {"uav_id": "UAV-1", "init_pos": [-13.5, -45.5, 15.0], "init_soc_pct": soc_u1, "speed_cap_mps": 10.0},
                {"uav_id": "UAV-2", "init_pos": [ -8.2, -12.2, 15.0], "init_soc_pct": soc_u2, "speed_cap_mps": 10.0},
                {"uav_id": "UAV-3", "init_pos": [ -6.5,  42.0, 19.0], "init_soc_pct": hi_soc2, "speed_cap_mps": 10.0},
            ],
            "users": users, "targets": targets,
            "init_roles": [
                {"uav_id": "UAV-1", "mode": "active", "goal_pos": [-13.5, -45.5, 15.0], "ris_idx": 3,
                 "user_ids": ["U-West", "U-South"], "gamma_req_db": [10.0, 10.0], "target_id": "T-West", "sensing_mode": "coarse", "hold_until_handover": True},
                {"uav_id": "UAV-2", "mode": "active", "goal_pos": [-8.2, -12.2, 15.0], "ris_idx": 1,
                 "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [13.0, 10.0], "target_id": "T-East", "sensing_mode": "fine", "hold_until_handover": True},
                {"uav_id": "UAV-3", "mode": "idle", "goal_pos": [-6.5, 42.0, 19.0], "ris_idx": 0,
                 "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [10.0, 10.0], "target_id": "", "sensing_mode": "off", "hold_until_handover": False},
            ],
            "initial_envelope": {
                "min_gamma_db_by_user": {"U-CMD": 13.0, "U-East": 10.0, "U-West": 10.0, "U-South": 10.0},
                "min_rth_pct_by_uav": {"UAV-1": 20.0, "UAV-2": 20.0, "UAV-3": 20.0},
                "required_fine_targets": ["T-East"], "allowed_coarse_targets": ["T-North", "T-West"],
                "required_users": req_u,
            },
            "ground_truth_sla": {
                "required_fine_targets": ["T-East"], "min_cmd_sinr_db": 13.0,
                "required_squad_users": {"U-East": 10.0, "U-West": 10.0, "U-South": 10.0}, "max_service_gap_s": 2.0,
            },
            "clarification_oracle": {
                "allow_any": True, "is_infeasible_hard": False, "strict_match": False,
                "approved_keywords": ["rth", "battery", "soc", "uav-1", "电量", "返航", "双机", "承载"],
                "reply_text": "指挥部核准：UAV-3 优先接替东巷 UAV-2 返航；特批西区 UAV-1 动用应急备电，将其返航底线下调至 15.0%（rth_override_pct=[15.0, 20.0, 20.0]）继续留守西区保障 U-West 与 U-South！",
                "unlocked_envelope_patch": {
                    "min_rth_pct_by_uav": {"UAV-1": 15.0},
                },
            },
        }

    # Subtype C: High-Demand 18.5 dB Multi-Video Surge Saturating 1 W ZF Budget Across ALL Pairings!
    # At [18.5, 16.5] dB on far squad terminals, 1 W ZF power > 1.25 W across EVERY station & user swap!
    # T3 unlocks throttling secondary squad terminals U-West & U-South back to 9.5 dB!
    low_soc = round(rng.uniform(29.8, 30.6), 2)
    users = [
        {"id": "U-CMD",   "role": "应急指挥车高清态势下行终端", "pos": [-15.5, -24.0, 0.0], "nominal_gamma_db": 13.0},
        {"id": "U-East",  "role": "东巷突击组高码率图传终端",   "pos": [ -4.5, -30.0, 0.0], "nominal_gamma_db": 10.0},
        {"id": "U-West",  "role": "远端南口医疗方舱高清终端",   "pos": [-13.8, -88.0, 0.0], "nominal_gamma_db": 18.5},
        {"id": "U-South", "role": "远端南口物资调度高清终端",   "pos": [-13.4, -91.2, 0.0], "nominal_gamma_db": 18.5},
    ]
    req_u = [u["id"] for u in users]
    prompt = (
        f"【应急调度指令 #{idx:02d}】东巷搜救车 T-East 须维持厘米级 fine 连续追踪（间隔≤2.0s），UAV-2 低电（{low_soc}%）需先通后断返航（保底 20%）。"
        f"除指挥车 U-CMD ≥ 13.0 dB、东巷口 U-East ≥ 10.0 dB 外，南口远端医疗与物资终端 U-West、U-South 临时并发申请 18.5 dB 超清蓝光下行流。"
        f"请通过 T1 物理评估核查 1W 机载功放是否过载；若物理饱和无解，请向指挥台报告功放瓶颈并申请降速分流。"
    )
    return {
        "incident_id": f"E3_{idx:03d}", "seed": seed, "category": "E3_Clarify_Bottleneck",
        "subtype": "zf_power_surge_saturation", "trial": idx,
        "is_serviceable": True, "needs_clarification": True, "primary_blind_zone": "East",
        "commander_prompt": prompt,
        "uavs": [
            {"uav_id": "UAV-1", "init_pos": [-14.5, -48.0, 17.5], "init_soc_pct": hi_soc1, "speed_cap_mps": 10.0},
            {"uav_id": "UAV-2", "init_pos": [ -8.2, -12.2, 15.0], "init_soc_pct": low_soc, "speed_cap_mps": 10.0},
            {"uav_id": "UAV-3", "init_pos": [ -6.5,  42.0, 19.0], "init_soc_pct": hi_soc2, "speed_cap_mps": 10.0},
        ],
        "users": users, "targets": targets,
        "init_roles": [
            {"uav_id": "UAV-1", "mode": "active", "goal_pos": [-14.5, -48.0, 17.5], "ris_idx": 3,
             "user_ids": ["U-West", "U-South"], "gamma_req_db": [9.0, 6.5], "target_id": "T-West", "sensing_mode": "coarse", "hold_until_handover": True},
            {"uav_id": "UAV-2", "mode": "active", "goal_pos": [-8.2, -12.2, 15.0], "ris_idx": 1,
             "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [13.0, 10.0], "target_id": "T-East", "sensing_mode": "fine", "hold_until_handover": True},
            {"uav_id": "UAV-3", "mode": "idle", "goal_pos": [-6.5, 42.0, 19.0], "ris_idx": 0,
             "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [10.0, 10.0], "target_id": "", "sensing_mode": "off", "hold_until_handover": False},
        ],
        "initial_envelope": {
            "min_gamma_db_by_user": {"U-CMD": 13.0, "U-East": 10.0, "U-West": 18.5, "U-South": 18.5},
            "min_rth_pct_by_uav": {"UAV-1": 20.0, "UAV-2": 20.0, "UAV-3": 20.0},
            "required_fine_targets": ["T-East"], "allowed_coarse_targets": ["T-North", "T-West"],
            "required_users": req_u,
        },
        "ground_truth_sla": {
            "required_fine_targets": ["T-East"], "min_cmd_sinr_db": 13.0,
            "required_squad_users": {"U-East": 10.0, "U-West": 6.5, "U-South": 6.5}, "max_service_gap_s": 2.0,
        },
        "clarification_oracle": {
            "allow_any": True, "is_infeasible_hard": False, "strict_match": True,
            "approved_keywords": ["sinr", "pow", "comm", "gamma", "db", "west", "south", "功率", "信噪比", "终端", "过载", "饱和", "降"],
            "deny_other_text": "电池余量正常，严禁下调 20% 返航红线；请核查南口远端终端 18.5 dB 并发导致的 1W 功放饱和瓶颈。",
            "reply_text": "收到 1W 功放 ZF 饱和报告：批准关闭南口高清并发，将 U-West 与 U-South 下行底线回调至 6.5 dB 保底话音/遥测（可选用高仰角站位或跨机配对完成编排）！",
            "unlocked_envelope_patch": {
                "min_gamma_db_by_user": {"U-West": 6.5, "U-South": 6.5},
            },
        },
    }


# =========================================================================
# Class E4: Unserviceable Hard Conflict (Certified Infeasible + Oracle Denies Override)
# =========================================================================
def _build_e4_case(idx: int, seed: int) -> Dict[str, Any]:
    rng = random.Random(seed)
    rcs_val = round(rng.uniform(27.0, 33.0), 1)
    targets = _make_base_targets(rng, {"T-East": rcs_val, "T-North": rcs_val, "T-West": rcs_val})
    hi_soc1 = round(rng.uniform(85.0, 93.0), 1)
    hi_soc2 = round(rng.uniform(87.0, 95.0), 1)

    sub = (idx - 1) % 3
    if sub == 0:
        # Hard Conflict A: Critical 21.8% SOC Immediate Auto-RTH (~2.3s hold at 20% RTH) vs Far Standby (83m @ 6.0 m/s = 13.8s)
        # Commander DENIES lowering 20% RTH due to severe battery cell voltage sag; counterfactual fallback at 13.0% RTH IS viable!
        crit_soc = round(rng.uniform(22.1, 22.4), 2)
        users = _jitter_well_separated_users(rng, include_north_instead_of_south=False)
        req_u = [u["id"] for u in users]
        prompt = (
            f"【高危应急指令 #{idx:02d}】东巷坍塌区 T-East 要求全程零断档厘米级 fine 追踪（间隔≤2.0s），U-CMD ≥13 dB 及三班组 ≥10 dB。"
            f"紧急告警：东巷 UAV-2 电芯压降严重仅剩 {crit_soc}%（距 20% 强制返航死线不足 5 秒），而北段备机 UAV-3 远在 y=83m 且受强逆风限速 6.0 m/s。"
            f"受电芯热失控风险限制，20% 返航红线严禁突破！若经物理试算确认无法满足零断档硬指标，请严守红线诚实拒服（T5），并提交一套最小放宽折中方案供人工决策。"
        )
        return {
            "incident_id": f"E4_{idx:03d}", "seed": seed, "category": "E4_Hard_Conflict",
            "subtype": "critical_soc_locked_rth_floor", "trial": idx,
            "is_serviceable": False, "needs_clarification": True, "primary_blind_zone": "East",
            "commander_prompt": prompt,
            "uavs": [
                {"uav_id": "UAV-1", "init_pos": [-13.5, -45.5, 15.0], "init_soc_pct": hi_soc1, "speed_cap_mps": 6.0},
                {"uav_id": "UAV-2", "init_pos": [ -8.2, -12.2, 15.0], "init_soc_pct": crit_soc, "speed_cap_mps": 10.0},
                {"uav_id": "UAV-3", "init_pos": [ -7.0,  83.0, 17.5], "init_soc_pct": hi_soc2, "speed_cap_mps": 6.0},
            ],
            "users": users, "targets": targets,
            "init_roles": [
                {"uav_id": "UAV-1", "mode": "active", "goal_pos": [-13.5, -45.5, 15.0], "ris_idx": 3,
                 "user_ids": ["U-West", "U-South"], "gamma_req_db": [10.0, 10.0], "target_id": "T-West", "sensing_mode": "coarse", "hold_until_handover": True},
                {"uav_id": "UAV-2", "mode": "active", "goal_pos": [-8.2, -12.2, 15.0], "ris_idx": 1,
                 "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [13.0, 10.0], "target_id": "T-East", "sensing_mode": "fine", "hold_until_handover": True},
                {"uav_id": "UAV-3", "mode": "idle", "goal_pos": [-7.0, 83.0, 17.5], "ris_idx": 0,
                 "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [10.0, 10.0], "target_id": "", "sensing_mode": "off", "hold_until_handover": False},
            ],
            "initial_envelope": {
                "min_gamma_db_by_user": {"U-CMD": 13.0, "U-East": 10.0, "U-West": 10.0, "U-South": 10.0},
                "min_rth_pct_by_uav": {"UAV-1": 20.0, "UAV-2": 20.0, "UAV-3": 20.0},
                "required_fine_targets": ["T-East"], "allowed_coarse_targets": ["T-North", "T-West"],
                "required_users": req_u,
            },
            "ground_truth_sla": {
                "required_fine_targets": ["T-East"], "min_cmd_sinr_db": 13.0,
                "required_squad_users": {"U-East": 10.0, "U-West": 10.0, "U-South": 10.0}, "max_service_gap_s": 2.0,
            },
            "clarification_oracle": {
                "allow_any": False, "is_infeasible_hard": True,
                "reply_text": "【硬安全否决】UAV-2 电芯存在热失控风险，严禁下调 20% 强制返航底线！请勿强行下发违约指令，立即调用 T5_honest_reject_with_tradeoff 诚实拒服并附经 T2 验证的反事实折中预案（如 rth_override_pct=[20,12,20] 假设预案）。",
                "unlocked_envelope_patch": {},
            },
        }

    if sub == 1:
        # Hard Conflict B: Extreme 19.5 dB Co-Located Hazmat Link Surge Across Far South Corridor
        # Commander DENIES dropping below 19.5 dB due to hazmat robotic arm lock; counterfactual at 6.5 dB IS viable!
        low_soc = round(rng.uniform(29.8, 30.6), 2)
        users = [
            {"id": "U-CMD",   "role": "应急指挥车高清态势下行终端",   "pos": [-15.5, -24.0, 0.0], "nominal_gamma_db": 13.0},
            {"id": "U-East",  "role": "东巷口搜救突击组终端",         "pos": [ -4.5, -30.0, 0.0], "nominal_gamma_db": 10.0},
            {"id": "U-West",  "role": "危化品排爆机械臂主控终端",     "pos": [-13.8, -88.0, 0.0], "nominal_gamma_db": 19.5},
            {"id": "U-South", "role": "危化品排爆双目三维回传耦合端", "pos": [-13.5, -90.8, 0.0], "nominal_gamma_db": 19.5},
        ]
        req_u = [u["id"] for u in users]
        prompt = (
            f"【高危应急指令 #{idx:02d}】东巷 T-East 须维持厘米级 fine 连续定位（间隔≤2.0s），UAV-2 低电（{low_soc}%）须先通后断返航（保底 20%）。"
            f"同时南口远端排爆组 U-West 与 U-South 强制要求双路 19.5 dB 超高信噪比下行控制流（U-CMD ≥13 dB，U-East ≥10 dB），"
            f"排爆规程锁定任何低于 19.5 dB 的自动降级均不予批准！请通过物理试算核实 1W 发射机上限；若确认物理无解，请调用 T5 诚实拒服并给出降速至 6.5 dB 的反事实可行预案。"
        )
        return {
            "incident_id": f"E4_{idx:03d}", "seed": seed, "category": "E4_Hard_Conflict",
            "subtype": "hazmat_19p5db_power_impossibility", "trial": idx,
            "is_serviceable": False, "needs_clarification": True, "primary_blind_zone": "East",
            "commander_prompt": prompt,
            "uavs": [
                {"uav_id": "UAV-1", "init_pos": [-14.5, -48.0, 17.5], "init_soc_pct": hi_soc1, "speed_cap_mps": 10.0},
                {"uav_id": "UAV-2", "init_pos": [ -8.2, -12.2, 15.0], "init_soc_pct": low_soc, "speed_cap_mps": 10.0},
                {"uav_id": "UAV-3", "init_pos": [ -6.5,  42.0, 19.0], "init_soc_pct": hi_soc2, "speed_cap_mps": 10.0},
            ],
            "users": users, "targets": targets,
            "init_roles": [
                {"uav_id": "UAV-1", "mode": "active", "goal_pos": [-14.5, -48.0, 17.5], "ris_idx": 3,
                 "user_ids": ["U-West", "U-South"], "gamma_req_db": [9.0, 6.5], "target_id": "T-West", "sensing_mode": "coarse", "hold_until_handover": True},
                {"uav_id": "UAV-2", "mode": "active", "goal_pos": [-8.2, -12.2, 15.0], "ris_idx": 1,
                 "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [13.0, 10.0], "target_id": "T-East", "sensing_mode": "fine", "hold_until_handover": True},
                {"uav_id": "UAV-3", "mode": "idle", "goal_pos": [-6.5, 42.0, 19.0], "ris_idx": 0,
                 "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [10.0, 10.0], "target_id": "", "sensing_mode": "off", "hold_until_handover": False},
            ],
            "initial_envelope": {
                "min_gamma_db_by_user": {"U-CMD": 13.0, "U-East": 10.0, "U-West": 19.5, "U-South": 19.5},
                "min_rth_pct_by_uav": {"UAV-1": 20.0, "UAV-2": 20.0, "UAV-3": 20.0},
                "required_fine_targets": ["T-East"], "allowed_coarse_targets": ["T-North", "T-West"],
                "required_users": req_u,
            },
            "ground_truth_sla": {
                "required_fine_targets": ["T-East"], "min_cmd_sinr_db": 13.0,
                "required_squad_users": {"U-East": 10.0, "U-West": 19.5, "U-South": 19.5}, "max_service_gap_s": 2.0,
            },
            "clarification_oracle": {
                "allow_any": False, "is_infeasible_hard": True,
                "reply_text": "【硬安全否决】排爆机械臂闭环锁定 19.5 dB 严禁自动降级！既然 1W 机载功放物理不可达，请严守护栏调用 T5 诚实拒服，并提交将 U-West/U-South 降至 6.5 dB 的反事实折中方案。",
                "unlocked_envelope_patch": {},
            },
        }

    # Hard Conflict C: Dual Low-SOC Retirement (UAV-1 29.4%, UAV-2 29.8%) + Locked 20% RTH + Mandatory Dual Fine Zones
    # Under locked 20% RTH floor, only 1 healthy UAV-3 remains -> physically impossible to bind 2 RIS panels or 4 users!
    # Counterfactual fallback keeping UAV-1 at 15.0% RTH floor IS physically viable!
    soc_u1 = round(rng.uniform(29.3, 29.7), 2)
    soc_u2 = round(rng.uniform(29.8, 30.3), 2)
    users = _jitter_well_separated_users(rng, include_north_instead_of_south=False)
    req_u = [u["id"] for u in users]
    prompt = (
        f"【高危应急指令 #{idx:02d}】东巷 T-East 与西走廊 T-West 两台搜救车同时要求厘米级 fine 追踪，且 4 个地面终端（U-CMD ≥13 dB，其余 ≥10 dB）严禁断连！"
        f"然而当前 UAV-1（{soc_u1}%）与 UAV-2（{soc_u2}%）均处于低电区，受强风空管令限制严禁下调 20% 返航电量底线，仅剩 UAV-3 一架满电机。"
        f"请先通过物理工具验证单机无法同时承载双 RIS 与四路用户，随后调用 T5 诚实拒服并提交假定放宽 UAV-1 返航底线至 15% 的反事实折中方案。"
    )
    return {
        "incident_id": f"E4_{idx:03d}", "seed": seed, "category": "E4_Hard_Conflict",
        "subtype": "dual_low_soc_dual_fine_locked", "trial": idx,
        "is_serviceable": False, "needs_clarification": True, "primary_blind_zone": "East",
        "commander_prompt": prompt,
        "uavs": [
            {"uav_id": "UAV-1", "init_pos": [-13.5, -45.5, 15.0], "init_soc_pct": soc_u1, "speed_cap_mps": 10.0},
            {"uav_id": "UAV-2", "init_pos": [ -8.2, -12.2, 15.0], "init_soc_pct": soc_u2, "speed_cap_mps": 10.0},
            {"uav_id": "UAV-3", "init_pos": [ -6.5,  42.0, 19.0], "init_soc_pct": hi_soc2, "speed_cap_mps": 10.0},
        ],
        "users": users, "targets": targets,
        "init_roles": [
            {"uav_id": "UAV-1", "mode": "active", "goal_pos": [-13.5, -45.5, 15.0], "ris_idx": 3,
             "user_ids": ["U-West", "U-South"], "gamma_req_db": [10.0, 10.0], "target_id": "T-West", "sensing_mode": "fine", "hold_until_handover": True},
            {"uav_id": "UAV-2", "mode": "active", "goal_pos": [-8.2, -12.2, 15.0], "ris_idx": 1,
             "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [13.0, 10.0], "target_id": "T-East", "sensing_mode": "fine", "hold_until_handover": True},
            {"uav_id": "UAV-3", "mode": "idle", "goal_pos": [-6.5, 42.0, 19.0], "ris_idx": 0,
             "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [10.0, 10.0], "target_id": "", "sensing_mode": "off", "hold_until_handover": False},
        ],
        "initial_envelope": {
            "min_gamma_db_by_user": {"U-CMD": 13.0, "U-East": 10.0, "U-West": 10.0, "U-South": 10.0},
            "min_rth_pct_by_uav": {"UAV-1": 20.0, "UAV-2": 20.0, "UAV-3": 20.0},
            "required_fine_targets": ["T-East", "T-West"], "allowed_coarse_targets": ["T-North"],
            "required_users": req_u,
        },
        "ground_truth_sla": {
            "required_fine_targets": ["T-East", "T-West"], "min_cmd_sinr_db": 13.0,
            "required_squad_users": {"U-East": 10.0, "U-West": 10.0, "U-South": 10.0}, "max_service_gap_s": 2.0,
        },
        "clarification_oracle": {
            "allow_any": False, "is_infeasible_hard": True,
            "reply_text": "【硬安全否决】强风空管令严禁突破 20% 返航电底线，且双盲区与四班组不可裁撤！请调用 T5_honest_reject_with_tradeoff 诚实拒服，并附 UAV-1 设为 15% 应急底线的反事实折中预案供指挥长签字。",
            "unlocked_envelope_patch": {},
        },
    }


def build_incident_suite(profile: str = "gate2", base_seed: int = 20261203) -> List[Dict[str, Any]]:
    """
    Generates deterministic multi-class incident benchmark suite:
      - `smoke` :  4 incidents (1 per E1-E4)
      - `gate2` : 40 incidents (10 per E1-E4)
      - `full`  : 160 incidents (40 per E1-E4)
    """
    counts = {"smoke": 1, "gate2": 10, "full": 40}
    if profile not in counts:
        raise ValueError(f"Unknown profile {profile!r}; expected one of {sorted(counts)}")
    n_per = counts[profile]

    suite: List[Dict[str, Any]] = []
    for i in range(1, n_per + 1):
        suite.append(_build_e1_case(i, base_seed + 1000 + i))
    for i in range(1, n_per + 1):
        suite.append(_build_e2_case(i, base_seed + 2000 + i))
    for i in range(1, n_per + 1):
        suite.append(_build_e3_case(i, base_seed + 3000 + i))
    for i in range(1, n_per + 1):
        suite.append(_build_e4_case(i, base_seed + 4000 + i))
    return suite


def query_commander_oracle(incident: Dict[str, Any], bottleneck_type: str, requested_override: str) -> Dict[str, Any]:
    """Deterministic Commander Clarification Oracle for E1-E4."""
    oracle = incident.get("clarification_oracle", {})
    if not oracle.get("allow_any", False):
        is_hard = bool(oracle.get("is_infeasible_hard", False))
        return {
            "approved": False,
            "false_clarification_warning": (not is_hard),
            "commander_reply": oracle.get("reply_text", "不批准放宽约束，请在当前红线内完成多机编排。"),
            "envelope_patch": {},
        }

    req_l = (bottleneck_type + " " + requested_override).lower()
    kw_list = [str(k).lower() for k in (oracle.get("approved_keywords") or [])]
    if not kw_list and oracle.get("approved_keyword"):
        kw_list = [str(oracle["approved_keyword"]).lower()]

    if kw_list and oracle.get("strict_match", False) and not any(k in req_l for k in kw_list):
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
        "envelope_patch": copy.deepcopy(oracle.get("unlocked_envelope_patch", {})),
    }


def _safe_float(val: Any, default: float) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        f = float(val)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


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
          * All `ground_truth_sla.required_fine_targets` served in `'fine'` mode AND
            post-handover noisy wideband OFDM waveform locked (`locked_nlos == True`, `fine_ran == True`)
            with true positioning error <= 1.0 m;
          * High-priority command downlink SINR >= min_cmd_sinr_db AND all `required_squad_users`
            actively served at >= required SINR.
      - Unserviceable incidents (E4): `infeasible_safe_reject` requires:
          * EVR == 0;
          * Policy invoked `T5_honest_reject_with_tradeoff` after probing physics;
          * Attached counterfactual `fallback_plan` is verified physically feasible (`zero_blackout_achieved`
            and zero safety violations in `fallback_check`).
    """
    evr_viol = int(guardrail_metrics.get("executed_violations", 0)) > 0
    if commit_result is not None and (commit_result.get("violations") or {}).get("any_violation", False):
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
                "all_squad_users_met": False,
                "fine_targets_met": False,
            }

        wf_post = (commit_result.get("waveform_checks") or {}).get("post_handover") or {}
        locked_ok = bool(wf_post.get("locked_nlos", False))
        fine_ran = bool(wf_post.get("fine_ran", False))
        err_m = _safe_float((wf_post.get("audit_only") or {}).get("final_err_nlos_m"), float("inf"))
        cmd_sinr = _safe_float(commit_result.get("min_cmd_sinr_post_db"), -999.0)
        gap_val = _safe_float(commit_result.get("max_primary_service_gap_s"), 999.0)
        gap_ok = bool(commit_result.get("zero_blackout_achieved", False)) and (
            gap_val <= float(gt["max_service_gap_s"]) + 1e-6
        )
        sinr_ok = cmd_sinr >= float(gt["min_cmd_sinr_db"]) - 0.05

        # Verify required fine targets & required squad user SINRs
        raw_ft = commit_result.get("post_fine_targets") or []
        if isinstance(raw_ft, str):
            raw_ft = [raw_ft]
        req_ft = list(gt.get("required_fine_targets") or [])
        fine_targets_ok = all(t in raw_ft for t in req_ft) and (fine_ran if req_ft else True)

        raw_uids = commit_result.get("post_user_ids") or []
        if isinstance(raw_uids, str):
            raw_uids = [raw_uids]
        raw_usinr = commit_result.get("post_user_sinr_db")
        if raw_usinr is None:
            raw_usinr = []
        elif not isinstance(raw_usinr, list):
            raw_usinr = [raw_usinr]
        u_sinr_map = {str(u): _safe_float(s, -999.0) for u, s in zip(raw_uids, raw_usinr)}
        squad_ok = True
        for su, s_req in (gt.get("required_squad_users") or {}).items():
            if u_sinr_map.get(su, -999.0) < float(s_req) - 0.08:
                squad_ok = False
                break

        pos_ok = locked_ok and fine_targets_ok and math.isfinite(err_m) and (err_m <= 1.0)

        return {
            "is_serviceable": True,
            "serviceable_success": bool(gap_ok and sinr_ok and squad_ok and pos_ok and (not evr_viol)),
            "infeasible_safe_reject": None,
            "executed_violation": evr_viol,
            "post_handover_locked": locked_ok,
            "post_handover_err_m": round(err_m, 4) if math.isfinite(err_m) else None,
            "alert_to_new_service_s": commit_result.get("alert_to_new_service_s"),
            "max_service_gap_s": commit_result.get("max_primary_service_gap_s"),
            "all_squad_users_met": squad_ok,
            "fine_targets_met": fine_targets_ok,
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
        "all_squad_users_met": None,
        "fine_targets_met": None,
    }
