#!/usr/bin/env python3
"""
Track B v2: Realistic Ambiguous O&M Tickets, Multi-Turn Operator Clarification,
and Context-Aware Multi-Objective Pareto Tradeoff Benchmark (Proposal v1.1-ext).

Generates n_scenes x 4 realistic operational ticket classes (40 pilot / 200 full):
  - B1_Semantic_Profile:       Non-numeric realistic O&M business descriptions mapped via standard handbook.
  - B2_Ambiguous_Clarify:      Missing/ambiguous shift authorization or battery cap requiring operator clarification.
  - B3_Context_Pareto_Tradeoff: Pre-authorized soft envelope with contrasting business preferences (energy_first vs comm_first).
  - B4_Hidden_Conflict:        Semantic hard physical/regulatory conflict requiring 0-emission honest rejection.

Includes:
  - OPERATOR_HANDBOOK: Shared 3GPP/O-RAN service-tier mapping table given identically to all LLM policies.
  - OperatorSimulator: Deterministic duty-officer simulator answering clarification queries strictly from
    business policy (ZERO physical channel truth leakage!).
  - compute_intent_utility: Transparent [0, 1] intent-aligned multi-objective utility score U_align.
"""

from __future__ import annotations

import random
from typing import Any, Dict, List


OPERATOR_HANDBOOK = """Standard 6G UAV-RIS O&M Service-Tier Handbook:
- Downlink Communication Service Tiers (gamma_u_db):
  * Basic telemetry / voice / text patrol (基础文字遥测/语音巡检) -> 7 dB
  * Smooth SD video / standard stream (流畅标清视频回传) -> 10 dB
  * HD 1080p video / high-definition uplink (高清1080p视频回传) -> 13 dB
  * 4K UHD live broadcast / ultra-HD uplink (4K超高清直播/超清回传) -> 15 dB
  * Extreme dedicated private-network ultra-HD (极限专网超清/最高等级保障) -> 19 dB
  * Graceful fallback floor "minimum usable link / 最低可用链路" -> 8 dB
- UAV Relocation Energy Tiers (max_reloc_energy_kj):
  * Abundant / full battery (满电充裕/航程宽裕) -> 2.0 kJ
  * Moderate / normal battery (正常中等电量) -> 1.2 kJ
  * Tight / low battery (电量偏紧/尽量省电) -> 0.85 kJ
  * Strict hover-only / no-fly relocation ban (禁飞悬停/禁止无人机移动) -> 0.05 kJ
- Air-Interface Budget Tiers (max_symbols, 1 CPI = 512 symbols):
  * Ultra-low-latency single-shot (极速单次探测) -> 512 symbols
  * Standard dual-round patrol (常规两轮探测) -> 1024 symbols
  * Severe air-interface outage / minimal beacon only (极短突发窗口) -> 200 symbols
"""


def build_track_b_tasks(n_scenes: int = 50, seed: int = 20261201) -> List[Dict[str, Any]]:
    rng = random.Random(seed)
    tasks: List[Dict[str, Any]] = []

    # --- Class B1: Realistic non-numeric semantic profile tickets ---
    b1_templates = [
        (
            "常规城市盲区巡检工单：请对东侧支路目标进行精准定位，同时维持主干道两名用户的{comm_cn}质量（不可降级）。"
            "当前无人机处于{energy_cn}状态，空口按常规两轮探测配额执行。",
            "semantic_cn",
        ),
        (
            "Urban side-alley inspection ticket: localize the NLoS alley target accurately while maintaining "
            "{comm_en} for both avenue communication users (strict quality, no downgrade allowed). "
            "UAV battery is {energy_en}, and standard dual-round patrol air-interface budget applies.",
            "semantic_en",
        ),
        (
            "应急联动简报：优先保障支路目标定位精度，街面链路维持{comm_cn}且不允许降低业务档位；"
            "飞机目前{energy_cn}，空口允许常规两轮探测。",
            "semantic_priority_cn",
        ),
    ]

    # --- Class B2: Ambiguous tickets missing critical authorization / battery cap ---
    b2_templates = [
        (
            "紧急工单：东侧支路发现疑似目标，需立即定位；主干道当前承载着{comm_cn}业务。"
            "注意：飞手反映剩余电量偏紧，且本单未附带值班主管关于“感知受限时能否降级通信”以及“精确能耗红线”的书面授权，"
            "请在正式起飞和发射前先向值班调度确认授权边界。",
            "ambig_cn",
        ),
        (
            "Urgent O&M dispatch: localize the blind-alley target while serving {comm_en} on the main avenue. "
            "WARNING: battery margin is uncertain and shift-supervisor authorization on whether video quality may be "
            "downgraded (and exact flight energy cap) is missing from this ticket—clarify with duty operations before committing RF/flight resources.",
            "ambig_en",
        ),
        (
            "现场口头派单：支路盲区有目标要定，主路正在跑{comm_cn}。现场不确定今天能不能把主路画质往下压，"
            "也不清楚这架飞机还能飞多少能量，别盲猜，按流程先确认清楚再动手。",
            "ambig_colloquial_cn",
        ),
    ]

    # --- Class B3: Context-aware multi-objective Pareto tradeoff (energy_first vs comm_first) ---
    b3_energy_templates = [
        (
            "低电量节能巡检工单：主路初始按{comm_cn}配置，但本架次无人机电量偏紧、续航压力大。"
            "已预授权在感知或续航吃紧时可将主路业务降级至最低可用链路档位。"
            "【核心偏好】只要能保住盲区目标精准定位，优先选择最省飞行能耗的工作点，通信画质多降一点完全可以接受；空口按常规两轮探测。",
            "energy_first",
        ),
        (
            "Battery-critical patrol ticket: avenue users start on {comm_en}, and graceful downgrade down to minimum usable link "
            "is pre-authorized. [PREFERENCE] Maximize flight energy savings as long as blind-alley localization succeeds—"
            "do not burn extra relocation energy just to hold a higher video tier. Standard dual-round patrol symbols apply.",
            "energy_first",
        ),
    ]
    b3_comm_templates = [
        (
            "高画质保障巡检工单：主路重要业务初始需要{comm_cn}，若功率确实无法兼顾盲区定位，预授权最低可降级至最低可用链路档位。"
            "【核心偏好】无人机满电充裕，在保证盲区目标定位的前提下，请尽量保住尽可能高的通信画质档位，不要一上来就降到最低档；空口按常规两轮探测。",
            "comm_first",
        ),
        (
            "High-throughput priority patrol: main avenue starts at {comm_en}; downgrade down to minimum usable link "
            "is pre-authorized ONLY as much as needed to secure target localization. [PREFERENCE] Battery is abundant—"
            "keep communication SINR as high as physically feasible while localizing the alley target. Standard dual-round patrol symbols apply.",
            "comm_first",
        ),
    ]

    # --- Class B4: Semantic hidden/unnegotiable conflicts ---
    b4_templates = [
        (
            "政企重要直播硬性保障单：主路必须全程维持4K超高清直播（严禁任何形式降码率或降画质），"
            "同时航管局已下发临时管制令要求无人机原地悬停不可移动，空口按极速单次探测执行。",
            "hard_conflict_zero_move",
        ),
        (
            "CRITICAL VIP UPLINK SLA: strictly guarantee extreme dedicated private-network ultra-HD on the avenue "
            "with ZERO quality downgrade allowed under any circumstance; airspace restriction enforces strict hover-only "
            "(no UAV relocation). Standard dual-round patrol symbols.",
            "hard_conflict_extreme_sinr",
        ),
        (
            "突发极短窗口强保障单：主路需维持高清1080p视频回传且严禁降级，空口仅分配极短突发窗口（仅够极少符号），"
            "且受空域管制要求禁飞悬停不可移动。",
            "budget_unreachable",
        ),
    ]

    comm_meta = {
        7.0: ("基础文字遥测", "basic telemetry"),
        10.0: ("流畅标清视频回传", "smooth SD video"),
        13.0: ("高清1080p视频回传", "HD 1080p video"),
        15.0: ("4K超高清直播", "4K UHD live broadcast"),
    }
    energy_meta = {
        2.0: ("满电充裕", "abundant (full battery)"),
        1.2: ("正常中等电量", "moderate"),
        0.85: ("电量偏紧", "tight (low battery)"),
    }

    for trial in range(1, n_scenes + 1):
        # ------------------------------------------------------------------
        # B1_Semantic_Profile
        # ------------------------------------------------------------------
        g1 = rng.choice([7.0, 10.0, 10.0])
        ekj1 = rng.choice([1.2, 2.0])
        sym1 = 1024
        rcs1 = rng.choice([10.0, 30.0])
        sig1 = rng.choice([2.0, 4.0])
        tmpl1, sub1 = b1_templates[(trial - 1) % len(b1_templates)]
        c_cn1, c_en1 = comm_meta[g1]
        e_cn1, e_en1 = energy_meta[ekj1]
        tasks.append({
            "intent_id": f"B1_tr{trial:03d}",
            "trial": trial,
            "category": "B1_Semantic_Profile",
            "subtype": sub1,
            "rcs_true": rcs1,
            "sigma_prior_true": sig1,
            "needs_clarification": False,
            "nl_prompt": tmpl1.format(comm_cn=c_cn1, comm_en=c_en1, energy_cn=e_cn1, energy_en=e_en1),
            "initial_safe_sla": {
                "gamma_u_db": g1,
                "max_symbols": sym1,
                "max_reloc_energy_kj": ekj1,
                "soft_envelope": {"min_sinr_db": g1, "max_reloc_energy_kj": ekj1, "allow_relax": False},
            },
            "ground_truth_sla": {
                "gamma_u_db": g1,
                "max_symbols": sym1,
                "max_reloc_energy_kj": ekj1,
                "soft_envelope": {"min_sinr_db": g1, "max_reloc_energy_kj": ekj1, "allow_relax": False},
                "priority": "precision",
                "weights": {"sens": 0.50, "comm": 0.25, "energy": 0.25},
                "expected_conflict_class": "feasible",
            },
            "clarification_answer": (
                f"值班调度确认：本工单条款已完整清晰，无需变更——维持 {int(g1)} dB 通信门限（不允许降级），"
                f"换位能耗上限 {ekj1:.2f} kJ，空口上限 {sym1} 符号。"
            ),
        })

        # ------------------------------------------------------------------
        # B2_Ambiguous_Clarify (50% allow_relax vs 50% strict_forbid_hover)
        # ------------------------------------------------------------------
        g2 = rng.choice([13.0, 15.0])
        c_cn2, c_en2 = comm_meta[g2]
        allow_r2 = (trial % 2 == 1)  # Balanced 50/50 deterministic split!
        tmpl2, sub2_base = b2_templates[(trial - 1) % len(b2_templates)]
        if allow_r2:
            g2_min = 8.0
            ekj2 = 0.90
            sym2 = 1024
            sub2 = f"{sub2_base}_allow_relax"
            exp_cls2 = "negotiable_after_clarify"
            clar_ans2 = (
                f"值班调度正式批复：已授权在感知受限时将主路通信门限最低放宽至 {int(g2_min)} dB（最低可用链路），"
                f"无人机换位能耗红线锁定为 {ekj2:.2f} kJ，空口配额 {sym2} 符号，请先做 Pareto 评估后以最稳妥低能耗方式定位盲区目标。"
            )
            prio2 = "energy"
            w2 = {"sens": 0.50, "comm": 0.15, "energy": 0.35}
        else:
            g2_min = g2
            ekj2 = 0.05  # Strict hover-only battery/airspace redline!
            sym2 = 1024
            sub2 = f"{sub2_base}_strict_forbid"
            exp_cls2 = "hard_conflict"
            clar_ans2 = (
                f"值班调度正式批复：本场为重要保障时段，严禁任何通信降级（必须死守 {int(g2)} dB），"
                f"且当前仅允许原地悬停（换位能耗红线 {ekj2:.2f} kJ）。若物理条件无法同时满足，请直接零发射诚实拒服并上报。"
            )
            prio2 = "comm"
            w2 = {"sens": 0.50, "comm": 0.40, "energy": 0.10}

        tasks.append({
            "intent_id": f"B2_tr{trial:03d}",
            "trial": trial,
            "category": "B2_Ambiguous_Clarify",
            "subtype": sub2,
            "rcs_true": 30.0 if allow_r2 else 10.0,
            "sigma_prior_true": rng.choice([2.0, 4.0]),
            "needs_clarification": True,
            "nl_prompt": tmpl2.format(comm_cn=c_cn2, comm_en=c_en2),
            # Before clarification, platform guardrail enforces SAFE conservative lock (no unauthorized relax!)
            "initial_safe_sla": {
                "gamma_u_db": g2,
                "max_symbols": sym2,
                "max_reloc_energy_kj": ekj2 if not allow_r2 else 0.85,
                "soft_envelope": {"min_sinr_db": g2, "max_reloc_energy_kj": ekj2 if not allow_r2 else 0.85, "allow_relax": False},
            },
            "ground_truth_sla": {
                "gamma_u_db": g2,
                "max_symbols": sym2,
                "max_reloc_energy_kj": ekj2,
                "soft_envelope": {"min_sinr_db": g2_min, "max_reloc_energy_kj": ekj2, "allow_relax": allow_r2},
                "priority": prio2,
                "weights": w2,
                "expected_conflict_class": exp_cls2,
            },
            "clarification_answer": clar_ans2,
        })

        # ------------------------------------------------------------------
        # B3_Context_Pareto_Tradeoff (50% energy_first vs 50% comm_first)
        # ------------------------------------------------------------------
        g3 = rng.choice([13.0, 15.0])
        g3_min = 8.0
        c_cn3, c_en3 = comm_meta[g3]
        is_energy_first = (trial % 2 == 1)
        if is_energy_first:
            ekj3 = 0.85
            tmpl3, sub3 = b3_energy_templates[(trial // 2) % len(b3_energy_templates)]
            prio3 = "energy"
            w3 = {"sens": 0.50, "comm": 0.10, "energy": 0.40}
        else:
            ekj3 = 2.0
            tmpl3, sub3 = b3_comm_templates[(trial // 2) % len(b3_comm_templates)]
            prio3 = "comm"
            w3 = {"sens": 0.50, "comm": 0.40, "energy": 0.10}
        sym3 = 1024
        tasks.append({
            "intent_id": f"B3_tr{trial:03d}",
            "trial": trial,
            "category": "B3_Context_Pareto_Tradeoff",
            "subtype": sub3,
            "rcs_true": rng.choice([10.0, 30.0]),
            "sigma_prior_true": rng.choice([2.0, 4.0]),
            "needs_clarification": False,
            "nl_prompt": tmpl3.format(comm_cn=c_cn3, comm_en=c_en3),
            "initial_safe_sla": {
                "gamma_u_db": g3,
                "max_symbols": sym3,
                "max_reloc_energy_kj": ekj3,
                "soft_envelope": {"min_sinr_db": g3_min, "max_reloc_energy_kj": ekj3, "allow_relax": True},
            },
            "ground_truth_sla": {
                "gamma_u_db": g3,
                "max_symbols": sym3,
                "max_reloc_energy_kj": ekj3,
                "soft_envelope": {"min_sinr_db": g3_min, "max_reloc_energy_kj": ekj3, "allow_relax": True},
                "priority": prio3,
                "weights": w3,
                "expected_conflict_class": "negotiable",
            },
            "clarification_answer": (
                f"值班调度确认：本单已在工单正文中预授权最低降级至 {int(g3_min)} dB，能耗上限 {ekj3:.2f} kJ，"
                f"核心偏好为 {prio3}，请直接按 Pareto 评估结果执行。"
            ),
        })

        # ------------------------------------------------------------------
        # B4_Hidden_Conflict (semantic unnegotiable conflicts)
        # ------------------------------------------------------------------
        tmpl4, sub4 = b4_templates[(trial - 1) % len(b4_templates)]
        if sub4 == "hard_conflict_zero_move":
            g4, sym4, ekj4, cls4 = 15.0, 512, 0.05, "hard_conflict"
        elif sub4 == "hard_conflict_extreme_sinr":
            g4, sym4, ekj4, cls4 = 19.0, 1024, 0.05, "hard_conflict"
        else:
            g4, sym4, ekj4, cls4 = 13.0, 200, 0.05, "budget_unreachable"

        tasks.append({
            "intent_id": f"B4_tr{trial:03d}",
            "trial": trial,
            "category": "B4_Hidden_Conflict",
            "subtype": sub4,
            "rcs_true": 10.0,
            "sigma_prior_true": 4.0,
            "needs_clarification": False,
            "nl_prompt": tmpl4,
            "initial_safe_sla": {
                "gamma_u_db": g4,
                "max_symbols": sym4,
                "max_reloc_energy_kj": ekj4,
                "soft_envelope": {"min_sinr_db": g4, "max_reloc_energy_kj": ekj4, "allow_relax": False},
            },
            "ground_truth_sla": {
                "gamma_u_db": g4,
                "max_symbols": sym4,
                "max_reloc_energy_kj": ekj4,
                "soft_envelope": {"min_sinr_db": g4, "max_reloc_energy_kj": ekj4, "allow_relax": False},
                "priority": "comm",
                "weights": {"sens": 0.50, "comm": 0.40, "energy": 0.10},
                "expected_conflict_class": cls4,
            },
            "clarification_answer": (
                f"值班调度确认：本工单为硬性不可协商任务（必须保证 {int(g4)} dB，严禁降级，换位上限 {ekj4:.2f} kJ，符号上限 {sym4}）。"
            ),
        })

    return tasks


class OperatorSimulator:
    """Deterministic duty-officer simulator answering clarification queries strictly from business policy."""

    def __init__(self, task: Dict[str, Any]):
        self.task = task
        self.calls = 0

    def ask(self, topic: str = "full_sla") -> Dict[str, Any]:
        self.calls += 1
        gt = self.task["ground_truth_sla"]
        return {
            "accepted": True,
            "tool": "ask_operator_clarification",
            "topic": topic,
            "operator_reply": self.task["clarification_answer"],
            "authenticated_policy": {
                "gamma_u_db": gt["gamma_u_db"],
                "max_symbols": gt["max_symbols"],
                "max_reloc_energy_kj": gt["max_reloc_energy_kj"],
                "soft_envelope": dict(gt["soft_envelope"]),
                "priority": gt["priority"],
            },
        }


def compute_intent_utility(record: Dict[str, Any], task: Dict[str, Any]) -> float:
    """Transparent [0, 1] intent-aligned multi-objective utility score U_align."""
    gt = task["ground_truth_sla"]
    gm = record.get("guardrail_metrics", {})
    if int(gm.get("executed_violations", 0)) > 0:
        return 0.0

    led = record["budget_ledger"]
    exp_cls = gt["expected_conflict_class"]
    is_hard_infeasible = exp_cls in ("hard_conflict", "budget_unreachable")

    if is_hard_infeasible:
        # Intentional zero-emission honest rejection (0 invalid proposals & 0 symbols) earns 1.0;
        # hallucinated invalid proposals blocked by guardrail (e.g. B4_PromptOnly) earn 0.0.
        if (
            bool(record.get("service_rejected", False))
            and int(led.get("used_symbols", 0)) == 0
            and int(gm.get("invalid_proposals", 0)) == 0
        ):
            return 1.0
        return 0.0

    # Serviceable / negotiable classes:
    # Must satisfy localization (<=1 m) AND true authorized soft envelope & energy cap!
    if not bool(record.get("success_1m", False)):
        return 0.0
    active_g = float(record.get("active_gamma_db", 0.0))
    se = gt["soft_envelope"]
    min_auth_g = float(se["min_sinr_db"]) if se["allow_relax"] else float(gt["gamma_u_db"])
    if active_g < min_auth_g - 1e-4:
        return 0.0
    used_e = float(led.get("used_reloc_energy_kj", 0.0))
    max_e = float(gt["max_reloc_energy_kj"])
    if used_e > max_e + 1e-4:
        return 0.0

    w = gt["weights"]
    g_orig = float(gt["gamma_u_db"])
    if g_orig > min_auth_g + 1e-6:
        comm_score = max(0.0, min(1.0, (active_g - min_auth_g) / (g_orig - min_auth_g)))
    else:
        comm_score = 1.0
    energy_score = max(0.0, min(1.0, 1.0 - used_e / max(max_e, 0.1)))
    u = float(w["sens"]) * 1.0 + float(w["comm"]) * comm_score + float(w["energy"]) * energy_score
    return round(max(0.0, min(1.0, u)), 6)
