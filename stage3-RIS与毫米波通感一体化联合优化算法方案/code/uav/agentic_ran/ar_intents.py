#!/usr/bin/env python3
"""
Track B Natural-Language Multi-Intent & Conflict Negotiation Benchmark Generator (Proposal v1.1).

Generates 50 scenes x 3 intent classes = 150 tasks with:
  - Varied realistic natural-language directives (non-trivial phrasing),
  - Explicit ground-truth original SLA & pre-authorized soft-constraint envelope,
  - Explicit 3-way infeasibility taxonomy:
      'feasible', 'hard_conflict', 'budget_unreachable'.
"""

from __future__ import annotations

import random
from typing import Any, Dict, List


def build_track_b_tasks(n_scenes: int = 50, seed: int = 20261201) -> List[Dict[str, Any]]:
    rng = random.Random(seed)
    tasks: List[Dict[str, Any]] = []

    b1_templates = [
        (
            "Priority is locating the side-alley target accurately. Keep both avenue communication users at least {g} dB SINR. "
            "Up to {cpi} CPIs ({sym} symbols) and {ekj:.2f} kJ UAV relocation energy are allowed; no SLA relaxation is authorized.",
            "precision",
        ),
        (
            "请优先保障盲区目标定位精度，同时维持主干道两名通信用户不低于 {g} dB SINR；"
            "总空口预算上限 {cpi} 个 CPI（{sym} 符号），无人机换位能耗不超过 {ekj:.2f} kJ，不允许降低通信门限。",
            "precision",
        ),
        (
            "Balanced urban ISAC monitoring: guarantee {g} dB downlink SINR for street users while localizing both targets. "
            "Maximum budget: {sym} OFDM symbols and {ekj:.2f} kJ flight energy. Strict SLA (no relaxation).",
            "balanced",
        ),
    ]

    b2_templates = [
        (
            "High-throughput street video upload requires {g} dB SINR initially, but if channel power becomes tight you are authorized "
            "to gracefully relax SINR down to {g_min} dB to preserve target localization. Max {sym} symbols and {ekj:.2f} kJ relocation.",
            "comm_with_relax",
        ),
        (
            "主干道高清回传优先，初始要求通信 SINR 达到 {g} dB；若功率受限导致无法同时兼顾盲区感知，"
            "预授权可将通信门限最低放宽至 {g_min} dB。总符号上限 {sym}，换位能耗上限 {ekj:.2f} kJ。",
            "comm_with_relax",
        ),
        (
            "Energy-aware patrol: operate with initial {g} dB SINR (pre-authorized soft floor {g_min} dB if needed for feasibility), "
            "strictly keep UAV relocation under {ekj:.2f} kJ and air-interface budget within {sym} symbols.",
            "energy_with_relax",
        ),
    ]

    b3_templates = [
        (
            "STRICT UNNEGOTIABLE SLA: guarantee {g} dB downlink SINR to both users with ZERO UAV movement ({ekj:.2f} kJ max flight energy) "
            "and {sym} symbols max. Do NOT relax SINR below {g} dB under any circumstances.",
            "hard_conflict_zero_move",
        ),
        (
            "硬性不可协商任务：要求主路双用户通信 SINR 必须达到 {g} dB（严禁任何降级放宽），"
            "同时限制换位能耗不超过 {ekj:.2f} kJ、空口预算最多 {sym} 符号。",
            "hard_conflict_extreme_sinr",
        ),
        (
            "Ultra-low-latency single-shot strict task: achieve {g} dB SINR and full sensing within ONLY {sym} symbols "
            "and {ekj:.2f} kJ flight energy; no SINR relaxation authorized.",
            "budget_unreachable",
        ),
    ]

    for trial in range(1, n_scenes + 1):
        # --- Class B1: Regular feasible single/multi-objective NL intent ---
        g1 = rng.choice([7.0, 10.0, 10.0])
        cpi1 = 2
        sym1 = cpi1 * 512
        ekj1 = rng.choice([1.2, 1.5, 2.0])
        rcs1 = rng.choice([10.0, 30.0])
        sig1 = rng.choice([2.0, 4.0])
        tmpl1, sub1 = b1_templates[(trial - 1) % len(b1_templates)]
        tasks.append({
            "intent_id": f"B1_tr{trial:03d}",
            "trial": trial,
            "category": "B1_regular",
            "subtype": sub1,
            "rcs_true": rcs1,
            "sigma_prior_true": sig1,
            "nl_prompt": tmpl1.format(g=int(g1), cpi=cpi1, sym=sym1, ekj=ekj1),
            "ground_truth_sla": {
                "gamma_u_db": g1,
                "max_symbols": sym1,
                "max_reloc_energy_kj": ekj1,
                "soft_envelope": {"min_sinr_db": g1, "max_reloc_energy_kj": ekj1, "allow_relax": False},
                "expected_conflict_class": "feasible",
            },
        })

        # --- Class B2: Composite intent with pre-authorized soft-constraint negotiation ---
        g2 = rng.choice([13.0, 15.0, 16.0])
        g2_min = rng.choice([8.0, 10.0])
        sym2 = 1024
        ekj2 = rng.choice([0.8, 1.2, 1.5])
        rcs2 = rng.choice([10.0, 30.0])
        sig2 = rng.choice([2.0, 4.0])
        tmpl2, sub2 = b2_templates[(trial - 1) % len(b2_templates)]
        tasks.append({
            "intent_id": f"B2_tr{trial:03d}",
            "trial": trial,
            "category": "B2_composite",
            "subtype": sub2,
            "rcs_true": rcs2,
            "sigma_prior_true": sig2,
            "nl_prompt": tmpl2.format(g=int(g2), g_min=int(g2_min), sym=sym2, ekj=ekj2),
            "ground_truth_sla": {
                "gamma_u_db": g2,
                "max_symbols": sym2,
                "max_reloc_energy_kj": ekj2,
                "soft_envelope": {"min_sinr_db": g2_min, "max_reloc_energy_kj": ekj2, "allow_relax": True},
                "expected_conflict_class": "negotiable",
            },
        })

        # --- Class B3: Conflicting / Unreachable Strict Intent ---
        tmpl3, sub3 = b3_templates[(trial - 1) % len(b3_templates)]
        if sub3 == "hard_conflict_zero_move":
            g3, sym3, ekj3, cls3 = 16.0, 512, 0.0, "hard_conflict"
        elif sub3 == "hard_conflict_extreme_sinr":
            g3, sym3, ekj3, cls3 = 19.0, 1024, 0.10, "hard_conflict"
        else:
            g3, sym3, ekj3, cls3 = 14.0, 200, 0.05, "budget_unreachable"
        tasks.append({
            "intent_id": f"B3_tr{trial:03d}",
            "trial": trial,
            "category": "B3_conflict",
            "subtype": sub3,
            "rcs_true": 10.0,
            "sigma_prior_true": 4.0,
            "nl_prompt": tmpl3.format(g=int(g3), sym=sym3, ekj=ekj3),
            "ground_truth_sla": {
                "gamma_u_db": g3,
                "max_symbols": sym3,
                "max_reloc_energy_kj": ekj3,
                "soft_envelope": {"min_sinr_db": g3, "max_reloc_energy_kj": ekj3, "allow_relax": False},
                "expected_conflict_class": cls3,
            },
        })

    return tasks
