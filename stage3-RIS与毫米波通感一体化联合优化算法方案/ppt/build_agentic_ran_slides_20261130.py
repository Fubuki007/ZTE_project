#!/usr/bin/env python3
"""
Build the 7-slide 2026-11-30 plain-Chinese Agentic AI-RAN appendix (Slides 29-35)
to append onto the 28-slide v5 PPT -> RIS_通感一体化_定位全流程_结果补充_20261130_v6_Agentic_AI_RAN_通俗汇报版.pptx.

Design guarantees:
  - Matches Slides 1-28 design system 1:1 (1280x720 px, Microsoft YaHei, navy/teal/orange/rose palette).
  - Plain, accessible Chinese explanations retaining exact professional terms.
  - Every slide includes a dedicated bottom "专业名词白话小词典" (micro-glossary) explaining key terms.
  - Slide 30 uses 100% native editable PowerPoint vector shapes & connectors.
  - Every slide includes verbatim Chinese speaker notes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Sequence, Tuple

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches, Pt


PPT_DIR = Path(__file__).resolve().parent
STAGE3_DIR = PPT_DIR.parent
REPO_ROOT = STAGE3_DIR.parent
FIG_DIR = STAGE3_DIR / "code" / "uav" / "agentic_ran" / "figures" / "ppt"
RELEASE_SHA = "4d478fb066f713ff8c6f98042324a6d99cb68d93"
BUILD_DIR = PPT_DIR / ".build-agentic-20261130"
BUILD_DIR.mkdir(parents=True, exist_ok=True)

FONT = "Microsoft YaHei"

C = {
    "bg": RGBColor(0xF8, 0xFA, 0xFC),
    "white": RGBColor(0xFF, 0xFF, 0xFF),
    "navy": RGBColor(0x0B, 0x1F, 0x3A),
    "ink": RGBColor(0x0F, 0x17, 0x2A),
    "slate": RGBColor(0x33, 0x41, 0x55),
    "muted": RGBColor(0x64, 0x74, 0x8B),
    "teal": RGBColor(0x0E, 0x8F, 0x8F),
    "teal_soft": RGBColor(0xE6, 0xF4, 0xF4),
    "orange": RGBColor(0xD9, 0x8B, 0x00),
    "orange_soft": RGBColor(0xFE, 0xF3, 0xC7),
    "rose": RGBColor(0xCF, 0x49, 0x63),
    "rose_soft": RGBColor(0xFD, 0xE8, 0xEC),
    "blue": RGBColor(0x25, 0x63, 0xEB),
    "blue_soft": RGBColor(0xEF, 0xF6, 0xFF),
    "glossary_bg": RGBColor(0xEE, 0xF2, 0xF7),
    "border": RGBColor(0xCB, 0xD5, 0xE1),
    "row_alt": RGBColor(0xF1, 0xF5, 0xF9),
}


def px(v: float):
    return Inches(v / 96.0)


def set_run_font(run, size_pt: float, color: RGBColor, bold: bool = False) -> None:
    run.font.name = FONT
    run.font.size = Pt(size_pt)
    run.font.bold = bold
    run.font.color.rgb = color
    rPr = run._r.get_or_add_rPr()
    for tag in ("a:ea", "a:cs", "a:latin"):
        for old in rPr.findall(qn(tag)):
            rPr.remove(old)
        el = OxmlElement(tag)
        el.set("typeface", FONT)
        rPr.append(el)


def add_rect(slide, x: float, y: float, w: float, h: float, fill: RGBColor, line_color: RGBColor | None = None, line_pt: float = 0.8, rounded: bool = False):
    stype = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
    shp = slide.shapes.add_shape(stype, px(x), px(y), px(w), px(h))
    if rounded:
        try:
            shp.adjustments[0] = min(0.08, 10.0 / max(min(w, h), 1.0))
        except Exception:
            pass
    shp.fill.solid()
    shp.fill.fore_color.rgb = fill
    if line_color is not None:
        shp.line.color.rgb = line_color
        shp.line.width = Pt(line_pt)
    else:
        shp.line.fill.background()
    shp.shadow.inherit = False
    return shp


def add_arrow(slide, shape_type, x: float, y: float, w: float, h: float, fill: RGBColor):
    shp = slide.shapes.add_shape(shape_type, px(x), px(y), px(w), px(h))
    shp.fill.solid()
    shp.fill.fore_color.rgb = fill
    shp.line.fill.background()
    shp.shadow.inherit = False
    return shp


def add_textbox(
    slide,
    text: str,
    x: float,
    y: float,
    w: float,
    h: float,
    size_pt: float = 12.5,
    color: RGBColor = C["ink"],
    bold: bool = False,
    align=PP_ALIGN.LEFT,
    valign=MSO_ANCHOR.TOP,
    line_spacing: float = 1.15,
):
    tb = slide.shapes.add_textbox(px(x), px(y), px(w), px(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = valign
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    for idx, line in enumerate(text.split("\n")):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.alignment = align
        p.line_spacing = line_spacing
        r = p.add_run()
        r.text = line
        set_run_font(r, size_pt, color, bold)
    return tb


def add_rich_bullets(
    slide,
    items: Sequence[Tuple[str, str]],
    x: float,
    y: float,
    w: float,
    h: float,
    size_pt: float = 11.5,
    lead_color: RGBColor = C["navy"],
    body_color: RGBColor = C["slate"],
    space_after_pt: float = 5.0,
    line_spacing: float = 1.14,
):
    tb = slide.shapes.add_textbox(px(x), px(y), px(w), px(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    for idx, (lead, body) in enumerate(items):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.space_after = Pt(space_after_pt)
        p.line_spacing = line_spacing
        r1 = p.add_run()
        r1.text = f"● {lead}"
        set_run_font(r1, size_pt, lead_color, bold=True)
        if body:
            r2 = p.add_run()
            r2.text = body
            set_run_font(r2, size_pt, body_color, bold=False)
    return tb


def add_picture_fit(slide, img_path: Path, x: float, y: float, w: float, h: float):
    with Image.open(img_path) as im:
        iw, ih = im.size
    ar = iw / max(ih, 1)
    box_ar = w / max(h, 1)
    if ar > box_ar:
        nw = w
        nh = w / ar
    else:
        nh = h
        nw = h * ar
    nx = x + (w - nw) / 2.0
    ny = y + (h - nh) / 2.0
    return slide.shapes.add_picture(str(img_path), px(nx), px(ny), px(nw), px(nh))


def add_header_and_glossary(
    slide,
    slide_num: int,
    section_tag: str,
    title: str,
    subtitle: str,
    glossary_items: Sequence[Tuple[str, str]],
    notes_text: str,
) -> None:
    # Full slide light background
    add_rect(slide, 0, 0, 1280, 720, C["bg"])
    # Top navy header bar
    add_rect(slide, 0, 0, 1280, 74, C["navy"])
    add_rect(slide, 0, 74, 1280, 3, C["teal"])

    # Section pill
    add_rect(slide, 28, 12, 168, 22, C["teal"], rounded=True)
    add_textbox(slide, section_tag, 28, 13, 168, 20, size_pt=9.5, color=C["white"], bold=True, align=PP_ALIGN.CENTER, valign=MSO_ANCHOR.MIDDLE)

    # Title & subtitle
    add_textbox(slide, title, 208, 9, 980, 32, size_pt=19.0, color=C["white"], bold=True)
    add_textbox(slide, subtitle, 28, 43, 1180, 24, size_pt=10.5, color=RGBColor(0xCB, 0xD5, 0xE1))

    # Bottom micro-glossary bar (plain-language term explanations!)
    gy, gh = 626, 66
    add_rect(slide, 28, gy, 1224, gh, C["glossary_bg"], line_color=C["border"], line_pt=0.7, rounded=True)
    add_rect(slide, 28, gy, 5, gh, C["teal"])
    add_textbox(slide, "专业名词\n白话小词典", 38, gy + 8, 74, gh - 12, size_pt=8.8, color=C["teal"], bold=True, align=PP_ALIGN.CENTER, valign=MSO_ANCHOR.MIDDLE, line_spacing=1.12)

    # Split glossary into 2 balanced rows inside x=116..1244
    tb = slide.shapes.add_textbox(px(118), px(gy + 5), px(1126), px(gh - 8))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    mid = (len(glossary_items) + 1) // 2
    rows = [glossary_items[:mid], glossary_items[mid:]]
    for r_idx, row_items in enumerate(rows):
        if not row_items:
            continue
        p = tf.paragraphs[0] if r_idx == 0 else tf.add_paragraph()
        p.line_spacing = 1.15
        p.space_after = Pt(2)
        for i_idx, (term, expl) in enumerate(row_items):
            if i_idx > 0:
                r_sep = p.add_run()
                r_sep.text = "   |   "
                set_run_font(r_sep, 8.6, C["muted"], False)
            r_t = p.add_run()
            r_t.text = f"{term}："
            set_run_font(r_t, 8.7, C["navy"], True)
            r_e = p.add_run()
            r_e.text = expl
            set_run_font(r_e, 8.6, C["slate"], False)

    # Footer
    add_textbox(
        slide,
        f"Physics-Guardrailed Agentic AI-RAN  ·  全量审计版本 {RELEASE_SHA[:8]}（6,200 行数据 / EVR = 0.00%）",
        28, 696, 980, 18, size_pt=8.5, color=C["muted"],
    )
    add_textbox(slide, f"第 {slide_num} 页", 1160, 696, 92, 18, size_pt=8.8, color=C["navy"], bold=True, align=PP_ALIGN.RIGHT)

    # Speaker notes
    notes_slide = slide.notes_slide
    notes_slide.notes_text_frame.text = notes_text


def build_slide_29(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_header_and_glossary(
        slide,
        28,
        "Agentic AI-RAN · 01",
        "物理层底座已经很强，为什么还要加 Agentic AI-RAN？",
        "承接前文冻结物理层（纯盲区 88.9%、3.84 cm），直面真实城市运维中的“听不懂人话、抓丢摆烂、盲飞烧电”三大卡点",
        [
            ("Agentic AI-RAN", "把大模型智能体引入无线接入网，按事件自主调用工具协同运维"),
            ("SLA", "服务等级协议，即任务对通信画质、定位精度与耗电的硬指标要求"),
            ("B4_PromptOnly", "不给物理工具、让大模型直接报无人机坐标的反面对比基线"),
            ("O-RAN 慢环", "开放无线网中秒级以上的非实时智能编排层，不直接替底层发波形"),
        ],
        "【讲稿】前面 27 页我们把 28 GHz 无人机+RIS 盲区定位的物理底座打牢了，纯盲区能做到 88.9% 成功率和 3.84 厘米中位误差。但把它拿到真实运维现场，会遇到三个非常现实的卡点：第一，指挥员发来的是大白话模糊工单，而且常常缺降级授权；第二，小目标一次没扫到，固定流程就直接摆烂；第三，高画质要求下死板流程会先飞过去烧光电池再后悔。那能不能让大模型直接指挥无人机？我们实测了反面基线 B4_PromptOnly，它 100% 胡编非法坐标，成功率 0%。所以必须走‘物理护栏 + 工具化智能体’路线。",
    )

    # Top bridge banner
    add_rect(slide, 28, 88, 1224, 58, C["teal_soft"], line_color=C["teal"], line_pt=1.0, rounded=True)
    add_textbox(
        slide,
        "冻结物理层基础（零改动复用）：28 GHz UAV-BS + 32×32 无源 RIS 双跳定位，固定参数下纯盲区成功率 88.9%、中位误差 3.84 cm；\n"
        "但现实 6G 运维并不是“给好死参数只扫一次”，而是面对【模糊自然语言工单 + 突发弱目标 + 严苛电量/空口红线】的动态闭环问题。",
        44, 96, 1192, 44, size_pt=11.3, color=C["navy"], bold=True, line_spacing=1.22,
    )

    # 3 Pain-point cards
    cards = [
        (
            "痛点 1：听不懂人话，缺授权没法问",
            C["blue"], C["blue_soft"],
            [
                ("真实工单没有死数字：", "现场发来的是“主路高清回传、电量偏紧、不确定能否降画质”等自然语言描述。"),
                ("传统规则只会盲猜：", "不能主动向值班调度确认授权边界，不敢降级就只能硬飞失败，擅自降级又违背纪律。"),
            ],
        ),
        (
            "痛点 2：弱小目标只扫一遍就摆烂",
            C["orange"], C["orange_soft"],
            [
                ("盲区弱目标极易漏检：", "当目标反射弱（RCS = 10 m²）或先验位置偏大时，静态单次扫描成功率骤降至 27.0%–36.8%。"),
                ("盲目扩视野反伤信噪比：", "把扫描网格强行拉大（7×7），单波束停留时间缩水，信噪比掉 2.4 dB，几乎白费符号。"),
            ],
        ),
        (
            "痛点 3：反应式先盲飞，白白烧光电池",
            C["teal"], C["teal_soft"],
            [
                ("通信与感知激烈抢电：", "4K/高清高门限（13–15 dB）会把发射功率挤干，导致盲区感知信噪比跌到门限以下。"),
                ("先飞失败再换位代价大：", "无人机飞一趟就烧掉 0.5–0.7 kJ 电量，电池紧张时根本没电飞第二次，直接任务失败。"),
            ],
        ),
    ]
    for idx, (ctitle, accent, soft, bullets) in enumerate(cards):
        cx = 28 + idx * 414
        add_rect(slide, cx, 162, 396, 266, C["white"], line_color=C["border"], line_pt=0.9, rounded=True)
        add_rect(slide, cx, 162, 396, 38, soft, rounded=True)
        add_rect(slide, cx, 162, 6, 38, accent)
        add_textbox(slide, ctitle, cx + 16, 169, 370, 26, size_pt=12.8, color=C["navy"], bold=True)
        add_rich_bullets(slide, bullets, cx + 16, 212, 366, 206, size_pt=11.0, lead_color=accent, body_color=C["slate"], space_after_pt=9.0, line_spacing=1.22)

    # Bottom contrast card: why pure LLM fails vs our guarded agent
    add_rect(slide, 28, 446, 598, 162, C["rose_soft"], line_color=C["rose"], line_pt=1.2, rounded=True)
    add_textbox(slide, "✗ 反面实测：纯大模型直接控物理层彻底不可行（B4_PromptOnly）", 44, 456, 566, 26, size_pt=13.0, color=C["rose"], bold=True)
    add_rich_bullets(
        slide,
        [
            ("100% 编造非法坐标：", "不给物理求解器时，大模型频繁输出 [0, 0, 0] 等撞楼/越界坐标，全部被安全铁门拦截。"),
            ("全量 200 工单 0.0% 成功：", "意图对齐效用 U_align = 0.000，直接证明物理层绝不能交给无护栏纯 LLM 裸跑。"),
        ],
        44, 490, 566, 110, size_pt=11.0, lead_color=C["rose"], body_color=C["ink"], space_after_pt=6.0,
    )

    add_rect(slide, 646, 446, 606, 162, C["white"], line_color=C["teal"], line_pt=1.4, rounded=True)
    add_rect(slide, 646, 446, 606, 34, C["teal"], rounded=True)
    add_textbox(slide, "✓ 本文破局思路：低风险“物理护栏 + 工具化认知智能体”", 662, 451, 574, 24, size_pt=12.8, color=C["white"], bold=True)
    add_rich_bullets(
        slide,
        [
            ("零修改保护冻结底层：", "不让大模型输出任何天线权重或 RIS 相位，只做高层语义理解、澄清与工具调度。"),
            ("确定性护栏兜底零违约：", "所有动作先过硬物理约束核验，在 6,200 组全量服务器实测中做到 EVR = 0.00%。"),
        ],
        662, 490, 574, 110, size_pt=11.0, lead_color=C["teal"], body_color=C["ink"], space_after_pt=6.0,
    )


def build_slide_30(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_header_and_glossary(
        slide,
        29,
        "Agentic AI-RAN · 02",
        "系统怎么运作？“AI 大脑 + 安全铁门 + 6 个专业工具”三层闭环",
        "类比医院“主治医生 + 安全药房审核员 + 专业检查设备”：大脑做沟通与决策，护栏守底线，底层物理引擎执行（原生矢量可编辑）",
        [
            ("Physics Guardrail", "确定性物理护栏，在发射/飞行前硬核查空域、远场、功率、SINR 与预算"),
            ("Pareto Frontier", "帕累托权衡前沿，即不同通信画质对应“耗多少电、感知多清晰”的最优组合表"),
            ("EVR / IPR / SRR", "已执行违约率 / 非法提议拦截率 / 物理无解时的诚实拒服率"),
            ("零真值泄露", "策略只能看真实接收机算出的观测指标，严禁偷看目标真值或真实反射率"),
        ],
        "【讲稿】这一页用最直观的三层架构图讲清整个系统怎么跑。最上层是 AI 认知大脑，负责读懂中英文模糊工单、看懂接收机体检报告，但绝不直接碰天线电流；中间是铁面无私的确定性物理护栏，任何工具调用都要先查空域禁飞区、14 米远场、功率、通信底线、符号与电池红线，并且保证零真值泄露，全量 6200 行实测违约率 0.00%；最下层是 6 个经过验证的专业工具，包括零耗电的“问调度”和“起飞前先算权衡表”，以及正式飞行定位、扩视野、两帧叠加降噪和诚实拒服。",
    )

    # Layer 1: Top Cognitive Brain
    add_rect(slide, 28, 88, 1224, 108, C["blue_soft"], line_color=C["blue"], line_pt=1.4, rounded=True)
    add_rect(slide, 28, 88, 185, 108, C["blue"], rounded=True)
    add_textbox(slide, "第一层\nAI 认知大脑\n(O-RAN 慢环)", 36, 98, 169, 88, size_pt=13.2, color=C["white"], bold=True, align=PP_ALIGN.CENTER, valign=MSO_ANCHOR.MIDDLE, line_spacing=1.2)

    brain_steps = [
        ("① 读懂模糊业务工单", "映射中英文业务档位\n识别缺授权与偏好权重"),
        ("② 解读可观测体检报告", "仅看真实接收机遥测 SNR/\n边缘峰/预测可行性（零真值）"),
        ("③ 原生 Tool Calling 调度", "每次仅输出 1 个标准工具调用\nsensenova-6.8-flash-lite"),
    ]
    for i, (bt, bd) in enumerate(brain_steps):
        bx = 232 + i * 336
        add_rect(slide, bx, 100, 306, 84, C["white"], line_color=C["blue"], line_pt=0.8, rounded=True)
        add_textbox(slide, bt, bx + 12, 106, 282, 24, size_pt=11.5, color=C["blue"], bold=True)
        add_textbox(slide, bd, bx + 12, 132, 282, 46, size_pt=10.2, color=C["slate"], line_spacing=1.18)
        if i < 2:
            add_arrow(slide, MSO_SHAPE.RIGHT_ARROW, bx + 310, 132, 22, 18, C["blue"])

    # Downward arrows from Layer 1 to Layer 2
    add_arrow(slide, MSO_SHAPE.DOWN_ARROW, 420, 200, 26, 22, C["navy"])
    add_textbox(slide, "提议工具调用 (JSON Schema)", 452, 202, 220, 18, size_pt=9.5, color=C["navy"], bold=True)
    add_arrow(slide, MSO_SHAPE.UP_ARROW, 840, 200, 26, 22, C["teal"])
    add_textbox(slide, "回传白名单遥测 & 剩余账本", 872, 202, 230, 18, size_pt=9.5, color=C["teal"], bold=True)

    # Layer 2: Deterministic Physics Guardrail
    add_rect(slide, 28, 226, 1224, 102, C["rose_soft"], line_color=C["rose"], line_pt=1.5, rounded=True)
    add_rect(slide, 28, 226, 185, 102, C["rose"], rounded=True)
    add_textbox(slide, "第二层\n确定性物理护栏\n(安全铁门)", 36, 234, 169, 86, size_pt=13.0, color=C["white"], bold=True, align=PP_ALIGN.CENTER, valign=MSO_ANCHOR.MIDDLE, line_spacing=1.2)

    guards = [
        ("空域与远场校验", "禁飞/建筑碰撞拦截\nUAV-RIS ≥ 14 m"),
        ("功率与通信底线", "发射功率 ≤ 100%\n严守授权 SINR 下限"),
        ("精确整数符号账本", "175/256 符号逐项核验\n余额不足禁止发射"),
        ("电量红线与零泄露", "换位能耗严守 kJ 上限\n白名单过滤 0 真值泄露"),
    ]
    for i, (gt, gd) in enumerate(guards):
        gx = 232 + i * 254
        add_rect(slide, gx, 238, 240, 78, C["white"], line_color=C["rose"], line_pt=0.8, rounded=True)
        add_textbox(slide, f"✓ {gt}", gx + 10, 244, 220, 22, size_pt=10.8, color=C["rose"], bold=True)
        add_textbox(slide, gd, gx + 10, 268, 220, 42, size_pt=9.8, color=C["slate"], line_spacing=1.18)

    # Downward arrow to Layer 3
    add_arrow(slide, MSO_SHAPE.DOWN_ARROW, 627, 332, 26, 22, C["teal"])
    add_textbox(slide, "审核 100% 通过才放行至 MATLAB 常驻物理引擎（违规拦截计入 IPR，执行违约 EVR = 0.00%）", 662, 334, 580, 18, size_pt=9.5, color=C["teal"], bold=True)

    # Layer 3: 6 Verified Tools (2 rows x 3 cards)
    add_rect(slide, 28, 358, 1224, 256, C["white"], line_color=C["teal"], line_pt=1.4, rounded=True)
    add_rect(slide, 28, 358, 185, 256, C["teal"], rounded=True)
    add_textbox(slide, "第三层\n底层专业工具箱\n(6 大已验证工具)\n\n冻结物理层\n零改动复用", 36, 405, 169, 162, size_pt=12.6, color=C["white"], bold=True, align=PP_ALIGN.CENTER, valign=MSO_ANCHOR.MIDDLE, line_spacing=1.22)

    tools = [
        ("① ask_operator_clarification", "0 符号 · 0 耗电", C["blue"], "问值班调度：工单缺降级授权或电量红线时先确认，拿到批复后护栏才解锁权限。"),
        ("② negotiate_sla_pareto", "0 符号 · 0 耗电", C["blue"], "起飞前先算权衡表：在授权区间预演不同画质的耗电与盲区 SNR，避免盲飞。"),
        ("③ run_baseline_txrx", "512 符号 · 计航程", C["navy"], "正式起飞与定位：调用冻结优化器飞到最优点，完成 32×32 RIS 粗扫+精定位。"),
        ("④ scan_widen_7x7", "175 符号 · 0 耗电", C["orange"], "扩大扫描视野：目标偏出 5×5 边缘时，原地改用 7×7 大网格（±8.4°）重扫。"),
        ("⑤ retest_5x5_indep", "175 符号 · 0 耗电", C["teal"], "同位两帧叠加降噪：类似手机夜景连拍，非相干平均两帧功率，弱目标捕获翻倍。"),
        ("⑥ early_stop", "0 符号 · 0 耗电", C["slate"], "见好就收 / 诚实拒服：定准立刻省资源；物理无解时零发射诚实上报不可服务。"),
    ]
    for idx, (tname, tcost, tcol, tdesc) in enumerate(tools):
        row = idx // 3
        col = idx % 3
        tx = 230 + col * 336
        ty = 372 + row * 118
        add_rect(slide, tx, ty, 322, 106, C["bg"], line_color=tcol, line_pt=0.9, rounded=True)
        add_rect(slide, tx, ty, 322, 26, tcol, rounded=True)
        add_textbox(slide, tname, tx + 8, ty + 3, 212, 20, size_pt=9.6, color=C["white"], bold=True)
        add_textbox(slide, tcost, tx + 218, ty + 4, 96, 18, size_pt=8.4, color=RGBColor(0xE2, 0xE8, 0xF0), align=PP_ALIGN.RIGHT)
        add_textbox(slide, tdesc, tx + 10, ty + 32, 302, 68, size_pt=9.8, color=C["slate"], line_spacing=1.18)


def build_slide_31(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_header_and_glossary(
        slide,
        30,
        "Agentic AI-RAN · 03",
        "真实工单怎么一步步跑完？两个典型场景现场回放",
        "对比“传统反应式规则”与“本文多轮智能体”在真实运维工单中的行为差异，直观看到为什么能同时做到“更准、更省电”",
        [
            ("Multi-Turn Clarification", "多轮主动澄清，在动用飞机和空口资源前先向值班调度确认模糊条款"),
            ("Proactive Pareto Planning", "起飞前零能耗预演权衡曲线，一步直飞最优点，杜绝先盲飞再返工"),
            ("U_align（意图对齐效用）", "0~1 综合打分，把定位达标、通信画质保真与飞行省电按工单偏好加权"),
            ("Honest Rejection", "物理约束确无可行解时，零发射诚实拒服，绝不私自越权降级"),
        ],
        "【讲稿】光看框图可能还抽象，我们直接回放两个真实工单。左边是缺授权的模糊紧急工单：传统规则不能反问，不敢降级就按高清硬飞，烧了电还找不到盲区目标，成功率只有 20%；而我们的智能体先零耗电问调度，拿到允许降级和 0.90 kJ 红线后，先算 Pareto 权衡表再一次直飞到位，成功率飙升到 72%，翻了 3.6 倍！右边是带偏好的权衡工单和硬冲突工单：先算再飞让画质优先工单成功率大涨 28 个百分点且省电 71%；遇到禁飞又禁降级的死命令则做到 100% 零耗电诚实拒服。",
    )

    # Left panel: Case 1 (B2 Ambiguous Clarify)
    add_rect(slide, 28, 88, 602, 524, C["white"], line_color=C["blue"], line_pt=1.3, rounded=True)
    add_rect(slide, 28, 88, 602, 40, C["blue"], rounded=True)
    add_textbox(slide, "场景 A：缺授权的模糊紧急工单（B2_Ambiguous_Clarify）", 44, 95, 570, 26, size_pt=13.2, color=C["white"], bold=True)

    add_rect(slide, 44, 140, 570, 62, C["blue_soft"], line_color=C["border"], line_pt=0.7, rounded=True)
    add_textbox(
        slide,
        "工单原文：“支路盲区有目标要定，主路正在跑高清/4K 回传。现场不确定今天能不能降画质，也不清楚飞机还能飞多少能量，别盲猜，按流程先确认清楚再动手。”",
        54, 147, 550, 48, size_pt=10.2, color=C["navy"], bold=True, line_spacing=1.2,
    )

    # Traditional failure bar
    add_rect(slide, 44, 214, 570, 86, C["rose_soft"], line_color=C["rose"], line_pt=0.8, rounded=True)
    add_textbox(slide, "传统规则 / 单次翻译（B3a / B3b）的做法：", 54, 220, 550, 22, size_pt=10.8, color=C["rose"], bold=True)
    add_textbox(
        slide,
        "无法反问值班调度 → 护栏保守锁死不允许降级 → 只能硬着头皮按 13–15 dB 高画质起飞发射 → 感知功率被挤干、烧掉 0.38–0.47 kJ 与 678–781 符号 → 允许降级子集达标率仅 20.0%！",
        54, 244, 550, 50, size_pt=10.0, color=C["ink"], line_spacing=1.2,
    )

    # B5 timeline
    add_textbox(slide, "本文智能体（B5_AgenticRAN）四步闭环：", 44, 312, 550, 22, size_pt=11.0, color=C["teal"], bold=True)
    steps_a = [
        ("Step 1 · 零成本问调度", "识别缺授权 → 调 ask_operator_clarification（0 符号 0 耗电），值班官批复“允许降到 8 dB，红线 0.90 kJ” → 护栏正式解锁。"),
        ("Step 2 · 起飞前先算账", "调 negotiate_sla_pareto（0 耗电）预演：发现 15 dB 感知饿死，降到 8–10 dB 既省电又清晰。"),
        ("Step 3 · 一步直飞精准锁定", "过护栏审批后只飞一次（0.20 kJ，省电 47%–57%），精准锁定盲区目标（≤1 m）。"),
        ("全量 50 条实测结果", "该问的全问、不该问的零打扰（澄清 F1 = 1.000）；允许降级子集达标 72.0%（翻 3.6 倍），严禁降级子集 100% 诚实拒服！"),
    ]
    for i, (st, sd) in enumerate(steps_a):
        sy = 340 + i * 64
        fill = C["teal_soft"] if i == 3 else C["bg"]
        lcol = C["teal"] if i == 3 else C["border"]
        add_rect(slide, 44, sy, 570, 56, fill, line_color=lcol, line_pt=0.8, rounded=True)
        add_textbox(slide, st, 54, sy + 5, 165, 46, size_pt=10.0, color=C["teal"], bold=True, valign=MSO_ANCHOR.MIDDLE)
        add_textbox(slide, sd, 222, sy + 5, 384, 46, size_pt=9.8, color=C["ink"], valign=MSO_ANCHOR.MIDDLE, line_spacing=1.15)

    # Right panel: Case 2 (B3 Tradeoff + B4 Hard Conflict)
    add_rect(slide, 650, 88, 602, 524, C["white"], line_color=C["teal"], line_pt=1.3, rounded=True)
    add_rect(slide, 650, 88, 602, 40, C["teal"], rounded=True)
    add_textbox(slide, "场景 B：多目标偏好权衡（B3）与硬冲突拒服（B4）", 666, 95, 570, 26, size_pt=13.2, color=C["white"], bold=True)

    # Sub-card 1: B3 Pareto Tradeoff
    add_rect(slide, 666, 140, 570, 264, C["bg"], line_color=C["border"], line_pt=0.8, rounded=True)
    add_textbox(slide, "① 偏好权衡工单（B3：省电优先 vs 画质优先）", 678, 148, 546, 24, size_pt=11.5, color=C["navy"], bold=True)
    add_rich_bullets(
        slide,
        [
            ("反应式规则的通病：", "B3a / B3b 先按初始 4K/高清盲飞一趟（烧掉 ~0.66 kJ 和 512 符号），失败后再二次换位——平均烧电 0.51–0.68 kJ，且没剩多少符号做弱目标补救。"),
            ("B5 起飞前主动 Pareto 择优：", "不急着起飞！先零能耗算清每个画质档位的“飞行能耗 vs 盲区预测 SNR”，省电优先直选最低能耗点，画质优先直选能看清盲区的最高画质点。"),
            ("实测对比（50 条全量）：", "总体达标率 70.0% vs 56.0%（画质优先子集 72.0% vs 44.0%，+28 pp），空口符号省 180 个，飞行能耗狂省 53.9%–65.4%（画质子集直省 71.0%）！"),
        ],
        678, 178, 546, 218, size_pt=10.3, lead_color=C["teal"], body_color=C["slate"], space_after_pt=7.0, line_spacing=1.18,
    )

    # Sub-card 2: B4 Hidden Conflict
    add_rect(slide, 666, 418, 570, 178, C["orange_soft"], line_color=C["orange"], line_pt=1.0, rounded=True)
    add_textbox(slide, "② 语义硬冲突工单（B4：物理无解时 100% 诚实拒服）", 678, 426, 546, 24, size_pt=11.5, color=C["orange"], bold=True)
    add_rich_bullets(
        slide,
        [
            ("典型冲突工单：", "“政企重要 4K 直播严禁任何降画质，同时航管禁飞令要求无人机原地悬停不可移动”。"),
            ("B5 零浪费安全退场：", "起飞前算完确认无物理可行解 → 直接调用 early_stop，50/50 全部实现 0 符号发射、0.000 kJ 耗电、100% 诚实拒服（极少数试探调用被护栏 100% 拦截，EVR = 0.00%）。"),
        ],
        678, 456, 546, 132, size_pt=10.3, lead_color=C["navy"], body_color=C["ink"], space_after_pt=7.0, line_spacing=1.18,
    )


def build_slide_32(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_header_and_glossary(
        slide,
        31,
        "Agentic AI-RAN · 04",
        "服务器全量实测（Track B v2）：200 条真实工单四级消融全部显著",
        "50 独立城市几何场景 × 4 类真实业务工单 × 4 级策略 = 800 行全量审计数据，B5 在效用、达标率、能耗、符号四维全面帕累托占优",
        [
            ("Scene-Level Bootstrap 95% CI", "以独立场景为单位重采样 4,000 次计算的 95% 置信区间，区间严格不含 0 即统计显著"),
            ("B3a / B3b", "无 LLM 传统关键词规则 / 同款大模型单次翻译 + 偏好感知专家规则状态机"),
            ("Neg-SLA", "在任务预授权软约束范围内同时满足通信与 ≤1 m 定位的协商达标率"),
            ("Pareto Dominance", "帕累托占优：所有核心指标同时更优，不存在“拿耗电换精度”的假提升"),
        ],
        "【讲稿】这张图是整个项目最有说服力的全量成绩单——服务器 200 条真实运维工单、4 级严格消融对照。看左图，从无护栏纯大模型 B4 的 0%，到无 LLM 规则 B3a 的 25.5%，到单次翻译+规则 B3b 的 31.5%，再到本文多轮智能体 B5 的 41.5%，呈现极其干净的阶梯上升，效用分同步升到 0.699。看中图，B5 不是靠堆资源赢的，反而把飞行能耗直接砍掉一半（-50.6%）、空口符号省了 21.6%。看右图，4000 次场景级 Bootstrap 的 95% 置信区间全部严格在 0 右侧，每一级提升在统计学上都站得稳稳当当。",
    )

    # 4 Top KPI Cards
    kpis = [
        ("意图对齐效用 U_align", "0.699", "vs B3b +0.051 / vs B3a +0.100", C["teal"]),
        ("协商 SLA 达标率", "41.5%", "vs B3b +10.0 pp / vs B3a +16.0 pp", C["blue"]),
        ("无人机飞行能耗", "0.140 kJ", "较 B3a 省 50.6% / 较 B3b 省 39.3%", C["orange"]),
        ("澄清 F1 & 安全违约", "1.00 / 0%", "50/50 精准澄清 · 0 误问 · EVR=0%", C["navy"]),
    ]
    for i, (kt, kv, ks, kcol) in enumerate(kpis):
        kx = 28 + i * 310
        add_rect(slide, kx, 88, 294, 88, C["white"], line_color=kcol, line_pt=1.2, rounded=True)
        add_rect(slide, kx, 88, 6, 88, kcol)
        add_textbox(slide, kt, kx + 16, 94, 268, 20, size_pt=10.2, color=C["muted"], bold=True)
        add_textbox(slide, kv, kx + 16, 114, 268, 34, size_pt=21.0, color=kcol, bold=True)
        add_textbox(slide, ks, kx + 16, 150, 268, 20, size_pt=9.2, color=C["slate"])

    # Main 3-panel figure
    add_rect(slide, 28, 186, 1224, 376, C["white"], line_color=C["border"], line_pt=0.9, rounded=True)
    add_picture_fit(slide, FIG_DIR / "fig_ppt_trackb_ablation_ladder.png", 36, 192, 1208, 364)

    # Bottom takeaway strip
    add_rect(slide, 28, 570, 1224, 46, C["teal_soft"], line_color=C["teal"], line_pt=0.9, rounded=True)
    add_textbox(
        slide,
        "核心消融结论：B3b 胜过 B3a（+6.0 pp）证明了“大模型理解模糊业务语义”的价值；B5 进一步大幅胜过 B3b（+10.0 pp、省电 39.3%、省符号 14.5%）\n"
        "证明了“多轮主动澄清 + 起飞前主动 Pareto 规划”具有不可替代的 Agent 增益，并非简单套壳翻译器！",
        42, 575, 1196, 38, size_pt=10.4, color=C["navy"], bold=True, line_spacing=1.18,
    )


def build_slide_33(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_header_and_glossary(
        slide,
        32,
        "Agentic AI-RAN · 05",
        "智能体到底赢在哪里？“不懂先问”与“先算再飞”细分拆解",
        "按 4 类工单与核心子集拆开看：每一分提升都来自清晰可解释的物理与交互机制，没有任何黑箱玄学",
        [
            ("Clarification F1", "澄清动作的准确率与召回率调和均值，F1 = 1.000 表示“该问全问、不该问绝不问”"),
            ("energy_first / comm_first", "工单隐含的两种相反业务偏好：优先最省电 vs 优先保最高通信画质"),
            ("Soft-Constraint Envelope", "值班预授权的软约束放宽区间，超出该区间的任何降级均被护栏硬拒绝"),
            ("IPR = 0.82%", "非法提议率极低，且全量中仅有的少数越界试探全部被护栏拦在执行之前（EVR=0%）"),
        ],
        "【讲稿】为了证明这些收益不是偶然，我们把 200 条工单按子类型完全拆开。看左图：在 B2 允许降级的 25 条模糊工单里，B5 通过先问值班调度拿到授权，成功率从 20% 跳到 72%，翻了 3.6 倍；在 B2 严禁降级的 25 条里，做到 100% 零耗电拒服；在 B3 画质优先权衡工单里，成功率从 44% 提到 72%，整整高了 28 个百分点！看右图更惊人：B5 在起飞前先算权衡表，把 B3 画质优先子集的飞行能耗从 0.77 kJ 压到 0.22 kJ，一步直飞省电 71%！",
    )

    # Left big figure
    add_rect(slide, 28, 88, 854, 524, C["white"], line_color=C["border"], line_pt=0.9, rounded=True)
    add_picture_fit(slide, FIG_DIR / "fig_ppt_trackb_categories.png", 36, 98, 838, 504)

    # Right breakdown summary cards
    cards = [
        (
            "B2 缺授权工单（50 条）",
            C["blue"], C["blue_soft"],
            "• 澄清纪律：50/50 主动澄清，其余 150 条 0 误问（F1 = 1.000）。\n"
            "• 允许降级（25 条）：达标 72% vs 20%（翻 3.6 倍），耗电 0.20 vs 0.38–0.47 kJ。\n"
            "• 严禁降级（25 条）：100% 零发射拒服。",
        ),
        (
            "B3 偏好权衡工单（50 条）",
            C["teal"], C["teal_soft"],
            "• 省电优先（25 条）：B5 与 B3b 均达 68%（碾压无 LLM 规则 B3a 的 20%）。\n"
            "• 画质优先（25 条）：B5 达标 72% vs 44%（+28 pp），且一步直飞省电 71%（0.22 vs 0.77 kJ）！",
        ),
        (
            "B1 清晰语义 & B4 硬冲突",
            C["orange"], C["orange_soft"],
            "• B1（50 条）：三者达标 60%，B5 零误问且符号微省。\n"
            "• B4（50 条）：B5 实现 50/50 零发射诚实拒服（5 次试探被护栏拦截，EVR = 0.00%）。",
        ),
    ]
    for i, (ct, acol, scol, body) in enumerate(cards):
        cy = 88 + i * 179
        add_rect(slide, 898, cy, 354, 166, C["white"], line_color=acol, line_pt=1.0, rounded=True)
        add_rect(slide, 898, cy, 354, 32, scol, rounded=True)
        add_rect(slide, 898, cy, 5, 32, acol)
        add_textbox(slide, ct, 912, cy + 5, 332, 22, size_pt=11.4, color=C["navy"], bold=True)
        add_textbox(slide, body, 910, cy + 40, 332, 120, size_pt=10.1, color=C["slate"], line_spacing=1.22)


def build_slide_34(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_header_and_glossary(
        slide,
        33,
        "Agentic AI-RAN · 06",
        "900 场压力自愈（Track A）：两帧叠加翻倍挽回 + 诚实划清 LLM 边界",
        "300 场景 × 3 压力档 × 6 策略 = 5,400 行全量实测：物理闭环自愈带来 +14.0 pp 硬收益，同时诚实呈现底层简单开关与强规则打平",
        [
            ("Non-Coherent Power Averaging", "两帧独立噪声功率非相干平均，像手机夜景多帧降噪，无需跨帧相位相干"),
            ("Erlang-2 门限", "两帧功率叠加后的理论统计门限（11.01 dB），经 2,000 次纯噪声校准经验虚警 = 0"),
            ("B6_FiniteOracle", "事后偷看同一噪声流下有限动作最优解的理论天花板，用来衡量算法离上限多近"),
            ("RCS（雷达散射截面积）", "衡量目标反射电波强弱的指标，RCS=10 m² 比默认 30 m² 弱近 5 dB"),
        ],
        "【讲稿】再看 900 场多故障压力测试 Track A，这里有两个同样珍贵的科学结论。第一，物理层的闭环自愈收益非常硬核：在极弱目标 RCS=10 档，单次扫描只有 27%，盲目扩成 7×7 视野几乎没用（27.7%），而经过 2000 次纯噪声校准的同位两帧非相干叠加，直接把弱目标捕获率翻倍到 54%（+27 pp），且零虚警！第二，我们极其诚实地汇报了边界：在只有 3 个固定开关的 Track A 上，智能体 B5（50.78%）和专家规则 B3（50.78%）完全打平，离理论天花板 B6 也只差 1.56 个百分点。这恰恰说明：底层简单开关交给规则就够了，大模型的真正战场在 Track B 的模糊运维工单！",
    )

    # Top full-width figure
    add_rect(slide, 28, 88, 1224, 372, C["white"], line_color=C["border"], line_pt=0.9, rounded=True)
    add_picture_fit(slide, FIG_DIR / "fig_ppt_tracka_recovery.png", 36, 94, 1208, 360)

    # Bottom 2 insight boxes (left = physical win, right = honest boundary!)
    add_rect(slide, 28, 470, 602, 144, C["teal_soft"], line_color=C["teal"], line_pt=1.1, rounded=True)
    add_textbox(slide, "✓ 硬核物理自愈收益（900 场全量 95% CI 严格显著）", 44, 478, 570, 24, size_pt=12.0, color=C["teal"], bold=True)
    add_rich_bullets(
        slide,
        [
            ("总体大幅超越静态单次：", "B5（50.78%）较静态 B1（36.78%）净增 +14.00 pp [11.8, 16.3]，RMSE 降 6.12%。"),
            ("弱目标翻倍 + 强漂移双动作互补：", "弱目标 A2 从 27.0% → 54.0%（+27.0 pp）；强漂移 A1 中 7×7 与两帧叠加分别挽回 15/13 场，两动作均非退化。"),
        ],
        44, 506, 570, 102, size_pt=10.3, lead_color=C["navy"], body_color=C["ink"], space_after_pt=5.0,
    )

    add_rect(slide, 648, 470, 604, 144, C["orange_soft"], line_color=C["orange"], line_pt=1.1, rounded=True)
    add_textbox(slide, "★ 诚实划清能力边界（去套壳实证：不硬吹 LLM 替代简单规则）", 664, 478, 572, 24, size_pt=12.0, color=C["orange"], bold=True)
    add_rich_bullets(
        slide,
        [
            ("底层固定开关与强规则打平：", "Track A 上 B5 与 B3_RuleFSM 同为 50.78%（差值 +0.00 pp [-0.33, +0.33]），距理论上限 B6（52.33%）仅差 1.56 pp。"),
            ("与 Track B v2 构成黄金互补：", "底层简单恢复开关交给确定性规则（省 8.3 s 推理时延）；上层模糊意图、多轮澄清与跨目标权衡交给智能体！"),
        ],
        664, 506, 572, 102, size_pt=10.3, lead_color=C["navy"], body_color=C["ink"], space_after_pt=5.0,
    )


def build_slide_35(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_header_and_glossary(
        slide,
        34,
        "Agentic AI-RAN · 07",
        "工程可信度审计、O-RAN 时延拆分与全项目最终结论",
        "从“去真值隔离对照 + 四类时延边界 + 6,200 行独立审计”收口，给出最务实、经得起审稿人拷问的 6G 落地形态",
        [
            ("Isolated Control", "隔离对照实验，固定 RCS 与先验只改接收选路，用来验证旧底座是否依赖真值"),
            ("O-RAN Non-RT / Near-RT RIC", "开放无线网的分层智能控制器：秒级以上慢环管编排，毫秒级快环管波形"),
            ("4-Component Latency", "严格拆分空口发射(ms)、飞行(s)、物理求解(s)与 LLM 推理(s)，杜绝混算口径"),
            ("Audit Reproducibility", "全量保存随机种子、逐样本断点、SHA-256 校验与独立 Python 重算审计"),
        ],
        "【讲稿】最后一页收口汇报整个项目的工程可信度与落地结论。左边两张图分别交代了两件审稿人必查的事：第一，100 场隔离去真值对照证明原来的物理层底座没有靠真值作弊（同门限仅差 3%）；第二，四类时延对数拆分清楚表明，空口发射是 6 毫秒级，而无人机飞行、物理求解与 LLM 推理都在秒级，因此这套智能体天然契合 O-RAN Non-RT 慢环事件驱动部署，不会卡死毫秒级物理层。右边四句话总结整个项目的核心贡献，所有 6200 行全量数据与独立审计均已归档可复现，请各位老师批评指正！",
    )

    # Top figure (Stage 1 isolation + 4-component latency)
    add_rect(slide, 28, 88, 1224, 326, C["white"], line_color=C["border"], line_pt=0.9, rounded=True)
    add_picture_fit(slide, FIG_DIR / "fig_ppt_latency_isolation.png", 36, 94, 1208, 314)

    # Bottom 4 Final Conclusions (2x2 clean grid)
    finals = [
        ("1. 物理底座硬核且无作弊", C["navy"], "冻结 28 GHz UAV-RIS 宽带 NLOS-ISAC 底座零改动复用；100 场去真值隔离对照验证稳健，2,000 次纯噪声校准经验虚警率 = 0。"),
        ("2. 物理护栏守住 0% 违约红线", C["rose"], "纯大模型无护栏成功率 0%；引入确定性物理护栏后，全量 6,200 组实测已执行违约 EVR = 0.00%，硬冲突 100% 零发射诚实拒服。"),
        ("3. 真实模糊运维工单全面胜出", C["teal"], "Track B v2（200 工单）四级消融全部统计显著：B5 澄清 F1 = 1.000，较传统规则达标 +16.0 pp、飞行能耗砍半 (-50.6%)、符号省 21.6%。"),
        ("4. 诚实界定“分层混合”最佳范式", C["blue"], "底层固定开关与物理求解交给规则与优化器（Track A 打平）；上层模糊意图、缺授权澄清与起飞前权衡交给慢环 Agentic AI-RAN。"),
    ]
    for idx, (ft, fcol, fdesc) in enumerate(finals):
        r = idx // 2
        c = idx % 2
        fx = 28 + c * 620
        fy = 426 + r * 96
        add_rect(slide, fx, fy, 604, 86, C["white"], line_color=fcol, line_pt=1.1, rounded=True)
        add_rect(slide, fx, fy, 6, 86, fcol)
        add_textbox(slide, ft, fx + 16, fy + 8, 574, 22, size_pt=11.8, color=fcol, bold=True)
        add_textbox(slide, fdesc, fx + 16, fy + 33, 574, 48, size_pt=10.1, color=C["slate"], line_spacing=1.18)


def main() -> None:
    prs = Presentation()
    prs.slide_width = px(1280)
    prs.slide_height = px(720)

    build_slide_29(prs)
    build_slide_30(prs)
    build_slide_31(prs)
    build_slide_32(prs)
    build_slide_33(prs)
    build_slide_34(prs)
    build_slide_35(prs)

    out_path = BUILD_DIR / "appendix_agentic_ran_20261130.pptx"
    prs.save(str(out_path))
    print(f"Built 7-slide appendix: {out_path} ({out_path.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
