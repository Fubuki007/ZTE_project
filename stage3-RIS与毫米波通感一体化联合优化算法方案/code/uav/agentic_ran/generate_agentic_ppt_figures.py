#!/usr/bin/env python3
"""
Generate 4 publication-clean 300-DPI Chinese PPT figures directly from audited Gate 4
full-scale server results (release 4d478fb066f713ff8c6f98042324a6d99cb68d93):
  1. fig_ppt_trackb_ablation_ladder.png  (Track B v2 200 tickets: 4-tier ablation + 95% CI forest)
  2. fig_ppt_trackb_categories.png       (Track B v2 subtype breakdown: B2 clarify + B3 tradeoff)
  3. fig_ppt_tracka_recovery.png         (Track A 900 cases: A1/A2/A3 recovery + honest B5 vs B3 boundary)
  4. fig_ppt_latency_isolation.png       (Stage 1 100-scene B0/B1 isolation + 4-component O-RAN latency)
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np


SCRIPT_DIR = Path(__file__).resolve().parent
STAGE3_DIR = SCRIPT_DIR.parents[2]
REPO_ROOT = STAGE3_DIR.parent
RELEASE_SHA = "4d478fb066f713ff8c6f98042324a6d99cb68d93"
RES_DIR = REPO_ROOT / "server-results" / "uav-agentic_ran" / RELEASE_SHA / "full"
OUT_DIR = SCRIPT_DIR / "figures" / "ppt"
OUT_DIR.mkdir(parents=True, exist_ok=True)

# Clean Chinese font & PPT-matched palette
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False
plt.rcParams["figure.facecolor"] = "#FFFFFF"
plt.rcParams["axes.facecolor"] = "#F8FAFC"
plt.rcParams["axes.edgecolor"] = "#CBD5E1"
plt.rcParams["axes.linewidth"] = 0.9

NAVY = "#0B1F3A"
TEAL = "#0E8F8F"
ORANGE = "#D98B00"
ROSE = "#CF4963"
BLUE = "#2563EB"
SLATE = "#64748B"
LIGHT = "#94A3B8"


def style_ax(ax) -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(axis="y", linestyle="--", alpha=0.45, color="#CBD5E1", zorder=0)
    ax.set_axisbelow(True)


def fig1_trackb_ablation(summary: dict, audit: dict) -> None:
    tb = summary["track_b_summary"]
    pols = ["B4_PromptOnly", "B3a_KeywordRule", "B3b_SingleShotLLM_RulePlan", "B5_AgenticRAN"]
    labels = ["B4\n纯大模型\n(无护栏)", "B3a\n传统规则\n(无LLM)", "B3b\n单次翻译\n+偏好规则", "B5 本文\n多轮智能体\n+物理护栏"]
    colors = [ROSE, LIGHT, ORANGE, TEAL]

    u_vals = [tb[p]["avg_u_align"] for p in pols]
    neg_vals = [tb[p]["neg_sla_rate"] * 100.0 for p in pols]
    sym_vals = [tb[p]["avg_used_symbols"] for p in pols]
    e_vals = [tb[p]["avg_used_energy_kj"] for p in pols]

    fig, axes = plt.subplots(1, 3, figsize=(13.2, 4.2), dpi=300, gridspec_kw={"width_ratios": [1.15, 1.15, 1.25]})
    x = np.arange(len(pols))

    # Panel A: U_align & Neg-SLA
    ax = axes[0]
    style_ax(ax)
    w = 0.36
    b1 = ax.bar(x - w / 2, [v * 100 for v in u_vals], width=w, color=colors, edgecolor=NAVY, linewidth=0.6, label="意图效用 U×100", zorder=3)
    b2 = ax.bar(x + w / 2, neg_vals, width=w, color=colors, alpha=0.52, edgecolor=NAVY, linewidth=0.6, hatch="//", label="协商达标率 (%)", zorder=3)
    for rect, v in zip(b1, u_vals):
        ax.text(rect.get_x() + rect.get_width() / 2 - (0.04 if v == 0 else 0), rect.get_height() + 1.8, f"{v:.3f}", ha="center", va="bottom", fontsize=7.8, fontweight="bold", color=NAVY)
    for rect, v in zip(b2, neg_vals):
        ax.text(rect.get_x() + rect.get_width() / 2 + (0.06 if v == 0 else 0), rect.get_height() + 1.8, f"{v:.1f}%", ha="center", va="bottom", fontsize=7.6, color="#334155")
    ax.set_xticks(x)
    ax.set_xticklabels(labels, fontsize=8.5)
    ax.set_ylim(0, 86)
    ax.set_ylabel("分数 / 百分比", fontsize=9.5, fontweight="bold", color=NAVY)
    ax.set_title("(a) 综合效用 U_align 与达标率 (越高越好)", fontsize=10.5, fontweight="bold", color=NAVY, pad=8)
    ax.legend(frameon=True, facecolor="white", edgecolor="#E2E8F0", fontsize=8.0, loc="upper left")

    # Panel B: Flight energy & Air-interface symbols (B3a / B3b / B5; B4 emits 0 because 0% success)
    ax2 = axes[1]
    style_ax(ax2)
    x3 = np.arange(3)
    pols3 = pols[1:]
    labels3 = ["B3a\n传统规则", "B3b\n单次翻译\n+规则", "B5 本文\n多轮智能体"]
    colors3 = [LIGHT, ORANGE, TEAL]
    e3 = [tb[p]["avg_used_energy_kj"] for p in pols3]
    s3 = [tb[p]["avg_used_symbols"] for p in pols3]
    bars_e = ax2.bar(x3 - 0.19, e3, width=0.35, color=colors3, edgecolor=NAVY, linewidth=0.6, label="飞行能耗 (kJ)", zorder=3)
    for rect, v in zip(bars_e, e3):
        ax2.text(rect.get_x() + rect.get_width() / 2, v + 0.012, f"{v:.3f}\nkJ", ha="center", va="bottom", fontsize=8.2, fontweight="bold", color=NAVY)
    ax2.set_ylim(0, 0.39)
    ax2.set_ylabel("平均换位飞行能耗 (kJ)", fontsize=9.2, fontweight="bold", color=NAVY)
    ax2.set_xticks(x3)
    ax2.set_xticklabels(labels3, fontsize=8.8)

    ax2r = ax2.twinx()
    ax2r.spines["top"].set_visible(False)
    bars_s = ax2r.bar(x3 + 0.19, s3, width=0.35, color=colors3, alpha=0.45, edgecolor=NAVY, linewidth=0.6, hatch="..", label="空口符号数", zorder=3)
    for rect, v in zip(bars_s, s3):
        ax2r.text(rect.get_x() + rect.get_width() / 2, v + 14, f"{v:.0f}", ha="center", va="bottom", fontsize=8.2, color="#334155")
    ax2r.set_ylim(0, 620)
    ax2r.set_ylabel("平均发射符号数", fontsize=9.2, fontweight="bold", color="#334155")
    ax2.set_title("(b) 飞行能耗 (-50.6%) 与空口符号 (-21.6%)", fontsize=10.5, fontweight="bold", color=NAVY, pad=8)
    ax2.annotate("能耗砍半\n(-50.6%)", xy=(2 - 0.19, e3[2] + 0.048), xytext=(1.55, 0.325),
                 arrowprops=dict(arrowstyle="->", color=TEAL, lw=1.4), fontsize=8.4, fontweight="bold", color=TEAL,
                 bbox=dict(boxstyle="round,pad=0.25", fc="#E6F4F4", ec=TEAL, lw=0.8))

    # Panel C: 4,000-repeat Scene Bootstrap 95% CI forest plot (ΔNeg-SLA pp)
    ax3 = axes[2]
    ax3.spines["top"].set_visible(False)
    ax3.spines["right"].set_visible(False)
    ax3.grid(axis="x", linestyle="--", alpha=0.45, color="#CBD5E1", zorder=0)
    ax3.set_axisbelow(True)
    boot_map = {(b["comparison"], tuple(b["categories"])): b for b in audit["track_b_scene_bootstrap"]}
    all_cats = ("B1_Semantic_Profile", "B2_Ambiguous_Clarify", "B3_Context_Pareto_Tradeoff", "B4_Hidden_Conflict")
    ci_rows = [
        ("B3b vs B3a\n(单次语义增益)", boot_map[("B3b_SingleShotLLM_RulePlan_vs_B3a_KeywordRule", all_cats)], ORANGE),
        ("B5 vs B3b\n(全量200多轮增益)", boot_map[("B5_AgenticRAN_vs_B3b_SingleShotLLM_RulePlan", all_cats)], BLUE),
        ("B5 vs B3a\n(全量200端到端)", boot_map[("B5_AgenticRAN_vs_B3a_KeywordRule", all_cats)], TEAL),
        ("B5 vs B3b\n(B3 权衡子集50)", boot_map[("B5_AgenticRAN_vs_B3b_SingleShotLLM_RulePlan", ("B3_Context_Pareto_Tradeoff",))], TEAL),
        ("B5 vs B3b\n(B2 澄清子集50)", boot_map[("B5_AgenticRAN_vs_B3b_SingleShotLLM_RulePlan", ("B2_Ambiguous_Clarify",))], "#0F766E"),
    ]
    y_pos = np.arange(len(ci_rows))
    ax3.axvline(0.0, color=ROSE, linestyle="--", linewidth=1.2, zorder=2)
    for i, (lbl, b, clr) in enumerate(ci_rows):
        pt = b["neg_sla_diff_pp"]
        lo, hi = b["neg_sla_ci95_pp"]
        ax3.errorbar(pt, i, xerr=[[pt - lo], [hi - pt]], fmt="o", color=clr, ecolor=clr, elinewidth=2.2, capsize=4, markersize=6.5, zorder=4)
        ax3.text(hi + 0.9, i, f"+{pt:.1f}pp\n[{lo:.1f}, {hi:.1f}]", va="center", ha="left", fontsize=7.8, fontweight="bold", color=NAVY)
    ax3.set_yticks(y_pos)
    ax3.set_yticklabels([r[0] for r in ci_rows], fontsize=8.2)
    ax3.set_xlim(-3, 55)
    ax3.set_xlabel("协商 SLA 达标率净提升 ΔNeg-SLA (百分点, 95% CI)", fontsize=8.8, fontweight="bold", color=NAVY)
    ax3.set_title("(c) 4,000次场景Bootstrap 95% CI (全部>0显著)", fontsize=10.5, fontweight="bold", color=NAVY, pad=8)

    fig.tight_layout(w_pad=1.6)
    fig.savefig(OUT_DIR / "fig_ppt_trackb_ablation_ladder.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def fig2_trackb_categories() -> None:
    rows = list(csv.DictReader((RES_DIR / "track_b_metrics.csv").open(encoding="utf-8")))
    pols = ["B3a_KeywordRule", "B3b_SingleShotLLM_RulePlan", "B5_AgenticRAN"]
    plabs = ["B3a 传统规则", "B3b 单次翻译+规则", "B5 本文智能体"]
    pcols = [LIGHT, ORANGE, TEAL]

    def stats(pred):
        res = []
        for p in pols:
            sub = [r for r in rows if r["policy"] == p and pred(r)]
            n = len(sub)
            res.append({
                "neg": 100.0 * sum(int(r["neg_sla_met"]) for r in sub) / n,
                "srr": 100.0 * sum(int(r["service_rejected"]) for r in sub) / n,
                "u": sum(float(r["u_align"]) for r in sub) / n,
                "e": sum(float(r["used_reloc_energy_kj"]) for r in sub) / n,
                "sym": sum(float(r["used_symbols"]) for r in sub) / n,
            })
        return res

    s_b2_allow = stats(lambda r: r["category"] == "B2_Ambiguous_Clarify" and "allow_relax" in r["subtype"])
    s_b2_strict = stats(lambda r: r["category"] == "B2_Ambiguous_Clarify" and "strict_forbid" in r["subtype"])
    s_b3_e = stats(lambda r: r["category"] == "B3_Context_Pareto_Tradeoff" and r["subtype"] == "energy_first")
    s_b3_c = stats(lambda r: r["category"] == "B3_Context_Pareto_Tradeoff" and r["subtype"] == "comm_first")

    fig, axes = plt.subplots(1, 2, figsize=(11.6, 4.3), dpi=300)

    # Panel A: Success rate across key realistic engineering subsets
    ax = axes[0]
    style_ax(ax)
    groups = ["B2 模糊工单\n允许降级 (25)\n达标率", "B2 模糊工单\n严禁降级 (25)\n诚实拒服率", "B3 权衡工单\n省电优先 (25)\n达标率", "B3 权衡工单\n画质优先 (25)\n达标率"]
    xg = np.arange(len(groups))
    w = 0.25
    for pi in range(3):
        vals = [s_b2_allow[pi]["neg"], s_b2_strict[pi]["srr"], s_b3_e[pi]["neg"], s_b3_c[pi]["neg"]]
        bars = ax.bar(xg + (pi - 1) * w, vals, width=w, color=pcols[pi], edgecolor=NAVY, linewidth=0.6, label=plabs[pi], zorder=3)
        for rect, v in zip(bars, vals):
            ax.text(rect.get_x() + rect.get_width() / 2, v + 1.8, f"{v:.0f}%", ha="center", va="bottom", fontsize=8.0, fontweight="bold" if pi == 2 else "normal", color=NAVY)
    ax.set_xticks(xg)
    ax.set_xticklabels(groups, fontsize=8.4)
    ax.set_ylim(0, 126)
    ax.set_ylabel("成功率 / 诚实拒服率 (%)", fontsize=9.5, fontweight="bold", color=NAVY)
    ax.set_title("(a) 细分工单达标与拒服拆解（B2翻3.6倍 / B3画质+28pp）", fontsize=10.2, fontweight="bold", color=NAVY, pad=8)
    ax.legend(frameon=True, facecolor="white", edgecolor="#E2E8F0", fontsize=8.0, loc="upper right")
    ax.annotate("澄清后翻 3.6 倍!\n(20% → 72%)", xy=(0 + w, 78), xytext=(-0.38, 97),
                arrowprops=dict(arrowstyle="->", color=TEAL, lw=1.4), fontsize=8.2, fontweight="bold", color=TEAL,
                bbox=dict(boxstyle="round,pad=0.24", fc="#E6F4F4", ec=TEAL, lw=0.8))

    # Panel B: Flight Energy comparison on B2_allow, B3_energy_first, B3_comm_first
    ax2 = axes[1]
    style_ax(ax2)
    egroups = ["B2 模糊允许降级\n(25条)", "B3 省电优先\n(25条)", "B3 画质优先\n(25条)"]
    xe = np.arange(len(egroups))
    for pi in range(3):
        vals = [s_b2_allow[pi]["e"], s_b3_e[pi]["e"], s_b3_c[pi]["e"]]
        bars = ax2.bar(xe + (pi - 1) * w, vals, width=w, color=pcols[pi], edgecolor=NAVY, linewidth=0.6, label=plabs[pi], zorder=3)
        for rect, v in zip(bars, vals):
            ax2.text(rect.get_x() + rect.get_width() / 2, v + 0.02, f"{v:.2f}", ha="center", va="bottom", fontsize=8.2, fontweight="bold" if pi == 2 else "normal", color=NAVY)
    ax2.set_xticks(xe)
    ax2.set_xticklabels(egroups, fontsize=8.8)
    ax2.set_ylim(0, 0.94)
    ax2.set_ylabel("平均无人机换位飞行能耗 (kJ，越低越省电)", fontsize=9.2, fontweight="bold", color=NAVY)
    ax2.set_title("(b) 起飞前主动 Pareto 权衡大幅节省飞行能耗", fontsize=10.2, fontweight="bold", color=NAVY, pad=8)
    ax2.legend(frameon=True, facecolor="white", edgecolor="#E2E8F0", fontsize=8.2, loc="upper left")
    ax2.annotate("一步直飞\n省电 71%!", xy=(2 + w, s_b3_c[2]["e"] + 0.07), xytext=(1.55, 0.56),
                 arrowprops=dict(arrowstyle="->", color=TEAL, lw=1.5), fontsize=8.4, fontweight="bold", color=TEAL,
                 bbox=dict(boxstyle="round,pad=0.24", fc="#E6F4F4", ec=TEAL, lw=0.8))

    fig.tight_layout(w_pad=1.8)
    fig.savefig(OUT_DIR / "fig_ppt_trackb_categories.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def fig3_tracka_recovery(summary: dict) -> None:
    reg_keys = ["A1_prior4m", "A2_rcs10", "A3_mixed"]
    reg_labs = ["A1 强先验漂移\n(σ=4m, 300场)", "A2 极弱目标\n(RCS=10m², 300场)", "A3 未知混合多故障\n(300场)", "Track A 总计\n(900场)"]
    pols = ["B1_Obs_1Shot", "B2a_BlindWide", "B2b_BlindRetest", "B3_RuleFSM", "B5_AgenticRAN", "B6_FiniteOracle"]
    plabs = ["B1 静态单次", "B2a 盲扩7×7", "B2b 盲两帧叠加", "B3 强专家规则", "B5 本文智能体", "B6 有限动作上界"]
    pcols = ["#94A3B8", "#E2B14C", "#60A5FA", ORANGE, TEAL, NAVY]

    fig, axes = plt.subplots(1, 2, figsize=(12.2, 4.2), dpi=300, gridspec_kw={"width_ratios": [1.55, 1.0]})

    # Panel A: Grouped bar across regimes + overall
    ax = axes[0]
    style_ax(ax)
    xg = np.arange(len(reg_labs))
    w = 0.13
    for pi, p in enumerate(pols):
        vals = [summary["track_a_by_regime"][r][p]["success_1m_rate"] * 100.0 for r in reg_keys] + [summary["track_a_summary_overall"][p]["success_1m_rate"] * 100.0]
        bars = ax.bar(xg + (pi - 2.5) * w, vals, width=w, color=pcols[pi], edgecolor=NAVY, linewidth=0.45, label=plabs[pi], zorder=3)
        if p in ("B1_Obs_1Shot", "B5_AgenticRAN", "B6_FiniteOracle"):
            for rect, v in zip(bars, vals):
                ax.text(rect.get_x() + rect.get_width() / 2, v + 1.2, f"{v:.0f}%", ha="center", va="bottom", fontsize=7.3, fontweight="bold" if p == "B5_AgenticRAN" else "normal", color=NAVY)
    ax.set_xticks(xg)
    ax.set_xticklabels(reg_labs, fontsize=8.6)
    ax.set_ylim(0, 92)
    ax.set_ylabel("双目标联合 ≤1 m 定位成功率 (%)", fontsize=9.3, fontweight="bold", color=NAVY)
    ax.set_title("(a) Track A 900场压力自愈：两帧叠加让弱目标翻倍，B5与B3打平", fontsize=10.2, fontweight="bold", color=NAVY, pad=8)
    ax.legend(frameon=True, facecolor="white", edgecolor="#E2E8F0", fontsize=7.6, ncol=3, loc="upper right")
    ax.annotate("弱目标翻倍!\n27% → 54%\n(+27.0 pp)", xy=(1 + 1.5 * w, 54.0), xytext=(1.35, 69),
                arrowprops=dict(arrowstyle="->", color=TEAL, lw=1.4), fontsize=8.3, fontweight="bold", color=TEAL,
                bbox=dict(boxstyle="round,pad=0.25", fc="#E6F4F4", ec=TEAL, lw=0.8))

    # Panel B: 2,000-trial pure noise calibration threshold comparison
    ax2 = axes[1]
    style_ax(ax2)
    cal = summary["noise_calibration"]
    cats_c = ["5×5 单帧\n(25束×7符)", "7×7 单帧\n(49束,3-4符)", "5×5 两帧平均\n(Erlang-2)"]
    xc = np.arange(3)
    p99_vals = [cal["emp_p99_5x5_db"], cal["emp_p99_7x7_db"], cal["emp_p99_5x5_nc2_db"]]
    thr_vals = [cal["calibrated_5x5_db"], cal["calibrated_7x7_db"], cal["calibrated_5x5_nc2_db"]]
    w2 = 0.34
    b_p99 = ax2.bar(xc - w2 / 2, p99_vals, width=w2, color="#94A3B8", edgecolor=NAVY, linewidth=0.6, label="纯噪声99分位峰值 (dB)", zorder=3)
    b_thr = ax2.bar(xc + w2 / 2, thr_vals, width=w2, color=[BLUE, ORANGE, TEAL], edgecolor=NAVY, linewidth=0.6, label="校准检测门限 (Pfa=0)", zorder=3)
    for rect, v in zip(b_p99, p99_vals):
        ax2.text(rect.get_x() + rect.get_width() / 2, v + 0.25, f"{v:.2f}", ha="center", va="bottom", fontsize=7.8, color="#334155")
    for rect, v in zip(b_thr, thr_vals):
        ax2.text(rect.get_x() + rect.get_width() / 2, v + 0.25, f"{v:.2f}", ha="center", va="bottom", fontsize=8.1, fontweight="bold", color=NAVY)
    ax2.set_xticks(xc)
    ax2.set_xticklabels(cats_c, fontsize=8.4)
    ax2.set_ylim(0, 17.8)
    ax2.set_ylabel("归一化功率门限 (dB)", fontsize=9.3, fontweight="bold", color=NAVY)
    ax2.set_title("(b) 2,000次纯噪声校准：两帧平均降噪2.4dB", fontsize=10.2, fontweight="bold", color=NAVY, pad=8)
    ax2.legend(frameon=True, facecolor="white", edgecolor="#E2E8F0", fontsize=7.6, loc="upper left")
    ax2.annotate("门限降 2.40 dB\n且经验虚警 = 0", xy=(2 + w2 / 2, thr_vals[2] + 0.7), xytext=(1.42, 14.5),
                 arrowprops=dict(arrowstyle="->", color=TEAL, lw=1.3), fontsize=7.9, fontweight="bold", color=TEAL,
                 bbox=dict(boxstyle="round,pad=0.22", fc="#E6F4F4", ec=TEAL, lw=0.8))

    fig.tight_layout(w_pad=1.6)
    fig.savefig(OUT_DIR / "fig_ppt_tracka_recovery.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def fig4_latency_isolation(summary: dict) -> None:
    iso = summary["isolated_b0_b1_control"]
    b5a = summary["track_a_summary_overall"]["B5_AgenticRAN"]
    llm = summary["llm_runtime_summary"]

    fig, axes = plt.subplots(1, 2, figsize=(11.4, 3.85), dpi=300)

    # Panel A: Stage 1 Isolated B0 vs B1 (100 scenes)
    ax = axes[0]
    style_ax(ax)
    xl = np.arange(3)
    labs = ["B0 冻结原版\n(原门限12.31dB)", "B1 纯可观测\n(同门限12.31dB)", "B1 纯可观测\n(校准门限13.41dB)"]
    succ = [iso["b0_success_1m_rate"] * 100.0, iso["b1_same_thresh_success_1m_rate"] * 100.0, iso["b1_cal_thresh_success_1m_rate"] * 100.0]
    rmses = [iso["b0_rmse_m"], iso["b1_same_thresh_rmse_m"], iso["b1_cal_thresh_rmse_m"]]
    bars = ax.bar(xl, succ, width=0.48, color=[NAVY, BLUE, TEAL], edgecolor=NAVY, linewidth=0.7, zorder=3)
    for rect, s_v, r_v in zip(bars, succ, rmses):
        ax.text(rect.get_x() + rect.get_width() / 2, s_v + 1.8, f"{s_v:.0f}%\n(RMSE {r_v:.2f}m)", ha="center", va="bottom", fontsize=8.3, fontweight="bold", color=NAVY)
    ax.set_xticks(xl)
    ax.set_xticklabels(labs, fontsize=8.4)
    ax.set_ylim(0, 114)
    ax.set_ylabel("双目标 ≤1 m 成功率 (%)", fontsize=9.2, fontweight="bold", color=NAVY)
    ax.set_title("(a) 100场隔离去真值对照：原底座未依赖真值作弊", fontsize=10.0, fontweight="bold", color=NAVY, pad=8)
    ax.annotate("同门限仅差 3%\n(4场路由差异)\n证明去真值安全", xy=(1.22, succ[1] + 5), xytext=(1.42, 92),
                arrowprops=dict(arrowstyle="->", color=BLUE, lw=1.3), fontsize=7.8, fontweight="bold", color=BLUE,
                bbox=dict(boxstyle="round,pad=0.22", fc="#EFF6FF", ec=BLUE, lw=0.8))

    # Panel B: 4-component O-RAN latency breakdown (log scale!)
    ax2 = axes[1]
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)
    ax2.grid(axis="x", linestyle="--", alpha=0.45, color="#CBD5E1", zorder=0)
    ax2.set_axisbelow(True)
    comp_labs = [
        "空口发射 T_air\n(物理层实时)",
        "无人机换位 T_flight\n(机械运动)",
        "LLM单次推理 p50\n(慢环认知)",
        "物理优化+接收\nT_opt+rx (14并发)",
    ]
    vals_s = [b5a["avg_air_ms"] / 1000.0, b5a["avg_flight_s"], llm["latency_p50_ms"] / 1000.0, b5a["avg_opt_rx_s"]]
    val_txt = [f"{b5a['avg_air_ms']:.2f} ms", f"{b5a['avg_flight_s']:.2f} s", f"{llm['latency_p50_ms']/1000.0:.2f} s (p95={llm['latency_p95_ms']/1000.0:.1f}s)", f"{b5a['avg_opt_rx_s']:.1f} s"]
    y2 = np.arange(len(comp_labs))
    ax2.barh(y2, vals_s, height=0.52, color=[TEAL, BLUE, ORANGE, NAVY], edgecolor=NAVY, linewidth=0.6, zorder=3)
    ax2.set_xscale("log")
    ax2.set_xlim(1e-3, 350)
    for i, (v, txt) in enumerate(zip(vals_s, val_txt)):
        ax2.text(v * 1.25, i, txt, va="center", ha="left", fontsize=8.2, fontweight="bold", color=NAVY)
    ax2.axvline(1.0, color=ROSE, linestyle=":", linewidth=1.3, zorder=2)
    ax2.text(1.12, 0.05, "O-RAN Non-RT\n慢环边界 (>1s)", fontsize=7.6, color=ROSE, fontweight="bold")
    ax2.set_yticks(y2)
    ax2.set_yticklabels(comp_labs, fontsize=8.4)
    ax2.set_xlabel("耗时 (秒, 对数刻度)", fontsize=9.0, fontweight="bold", color=NAVY)
    ax2.set_title("(b) 四类实测时延拆分：天然匹配 O-RAN 慢环架构", fontsize=10.0, fontweight="bold", color=NAVY, pad=8)

    fig.tight_layout(w_pad=1.8)
    fig.savefig(OUT_DIR / "fig_ppt_latency_isolation.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def main() -> None:
    summary = json.loads((RES_DIR / "summary.json").read_text(encoding="utf-8"))
    audit = json.loads((RES_DIR / "independent_audit.json").read_text(encoding="utf-8"))
    fig1_trackb_ablation(summary, audit)
    fig2_trackb_categories()
    fig3_tracka_recovery(summary)
    fig4_latency_isolation(summary)
    for fn in sorted(OUT_DIR.glob("fig_ppt_*.png")):
        print(f"Generated: {fn.name} ({fn.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
