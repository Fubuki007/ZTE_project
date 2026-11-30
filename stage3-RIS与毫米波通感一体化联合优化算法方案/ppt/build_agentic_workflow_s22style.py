#!/usr/bin/env python3
"""
Build a 1-slide native editable PowerPoint flowchart matching the exact visual style
of Slide 22 (build_nlos_crb_slides_20261124.py), illustrating the end-to-end
Agentic AI-RAN + Frozen UAV-RIS NLOS-ISAC workflow.
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence, Tuple

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches, Pt


PPT_DIR = Path(__file__).resolve().parent
STAGE3_DIR = PPT_DIR.parent
OUT_PPTX = PPT_DIR / "deliverables" / "Agentic_AI_RAN_端到端全流程图_仿第22页风格.pptx"
OUT_PPTX.parent.mkdir(parents=True, exist_ok=True)

FONT = "Microsoft YaHei"

C = {
    "bg": RGBColor(0xF8, 0xFA, 0xFC),
    "white": RGBColor(0xFF, 0xFF, 0xFF),
    "navy": RGBColor(0x0B, 0x1F, 0x3A),
    "ink": RGBColor(0x0F, 0x17, 0x2A),
    "slate": RGBColor(0x47, 0x55, 0x69),
    "muted": RGBColor(0x64, 0x74, 0x8B),
    "teal": RGBColor(0x0E, 0x8F, 0x8F),
    "teal_soft": RGBColor(0xE6, 0xF4, 0xF4),
    "orange": RGBColor(0xD9, 0x8B, 0x00),
    "orange_soft": RGBColor(0xFE, 0xF3, 0xC7),
    "border": RGBColor(0xE2, 0xE8, 0xF0),
    "card_border": RGBColor(0xCB, 0xD5, 0xE1),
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


def add_rect(
    slide,
    x: float,
    y: float,
    w: float,
    h: float,
    fill: RGBColor,
    line_color: RGBColor | None = None,
    line_pt: float = 0.75,
    rounded: bool = False,
):
    shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
    shp = slide.shapes.add_shape(shape_type, px(x), px(y), px(w), px(h))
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


def add_textbox(
    slide,
    text: str,
    x: float,
    y: float,
    w: float,
    h: float,
    size_pt: float = 13.0,
    color: RGBColor = C["ink"],
    bold: bool = False,
    align=PP_ALIGN.LEFT,
    valign=MSO_ANCHOR.TOP,
    line_spacing: float = 1.18,
):
    tb = slide.shapes.add_textbox(px(x), px(y), px(w), px(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = valign
    tf.margin_left = 0
    tf.margin_right = 0
    tf.margin_top = 0
    tf.margin_bottom = 0
    for idx, line in enumerate(text.split("\n")):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.alignment = align
        p.line_spacing = line_spacing
        run = p.add_run()
        run.text = line
        set_run_font(run, size_pt, color, bold)
    return tb


def add_rich_bullets(
    slide,
    items: Sequence[Tuple[str, str]],
    x: float,
    y: float,
    w: float,
    h: float,
    title_pt: float = 10.0,
    body_pt: float = 9.6,
    title_color: RGBColor = C["teal"],
    body_color: RGBColor = C["ink"],
    space_after_pt: float = 4.0,
):
    tb = slide.shapes.add_textbox(px(x), px(y), px(w), px(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = 0
    tf.margin_right = 0
    tf.margin_top = 0
    tf.margin_bottom = 0
    for idx, (head, body) in enumerate(items):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.line_spacing = 1.22
        p.space_after = Pt(space_after_pt)
        if head:
            r1 = p.add_run()
            r1.text = head
            set_run_font(r1, title_pt, title_color, bold=True)
        if body:
            r2 = p.add_run()
            r2.text = body
            set_run_font(r2, body_pt, body_color, bold=False)
    return tb


def add_flow_box(
    slide,
    x: float,
    y: float,
    w: float,
    h: float,
    title: str,
    subtitle: str,
    fill: RGBColor,
    border: RGBColor,
    border_pt: float = 1.35,
    title_pt: float = 12.0,
    sub_pt: float = 9.5,
):
    shp = add_rect(slide, x, y, w, h, fill, border, border_pt, rounded=True)
    tf = shp.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.margin_left = px(10)
    tf.margin_right = px(10)
    tf.margin_top = px(6)
    tf.margin_bottom = px(6)
    p0 = tf.paragraphs[0]
    p0.alignment = PP_ALIGN.CENTER
    p0.space_after = Pt(4)
    r0 = p0.add_run()
    r0.text = title
    set_run_font(r0, title_pt, C["navy"], bold=True)
    for line in subtitle.split("\n"):
        p = tf.add_paragraph()
        p.alignment = PP_ALIGN.CENTER
        p.line_spacing = 1.18
        r = p.add_run()
        r.text = line
        set_run_font(r, sub_pt, C["slate"], bold=False)
    return shp


def add_flow_diamond(slide, x: float, y: float, w: float, h: float, text: str, fill: RGBColor, border: RGBColor):
    shp = slide.shapes.add_shape(MSO_SHAPE.DIAMOND, px(x), px(y), px(w), px(h))
    shp.fill.solid()
    shp.fill.fore_color.rgb = fill
    shp.line.color.rgb = border
    shp.line.width = Pt(1.5)
    shp.shadow.inherit = False
    tf = shp.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.margin_left = px(14)
    tf.margin_right = px(14)
    for idx, line in enumerate(text.split("\n")):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.alignment = PP_ALIGN.CENTER
        p.line_spacing = 1.15
        r = p.add_run()
        r.text = line
        set_run_font(r, 11.5 if idx == 0 else 11.8, C["navy"], bold=True)
    return shp


def add_flow_arrow(slide, direction: str, x: float, y: float, w: float, h: float, color: RGBColor):
    shape_map = {
        "right": MSO_SHAPE.RIGHT_ARROW,
        "left": MSO_SHAPE.LEFT_ARROW,
        "down": MSO_SHAPE.DOWN_ARROW,
    }
    shp = slide.shapes.add_shape(shape_map[direction], px(x), px(y), px(w), px(h))
    shp.fill.solid()
    shp.fill.fore_color.rgb = color
    shp.line.fill.background()
    shp.shadow.inherit = False
    try:
        shp.adjustments[0] = 0.42
        shp.adjustments[1] = 0.48
    except Exception:
        pass
    return shp


def build() -> Path:
    prs = Presentation()
    prs.slide_width = px(1280)
    prs.slide_height = px(720)

    s = prs.slides.add_slide(prs.slide_layouts[6])
    s.background.fill.solid()
    s.background.fill.fore_color.rgb = C["bg"]

    # Header & Footer chrome matched 1:1 to Slide 22
    add_rect(s, 0, 0, 1280, 7.2, C["teal"])
    add_rect(s, 52.8, 41.3, 7.2, 69.1, C["teal"])
    add_textbox(
        s,
        "Agentic AI-RAN / 升级后全流程 · 怎么闭环的",
        78.7, 34.0, 920, 24, size_pt=9.5, color=C["teal"], bold=True,
    )
    add_textbox(
        s,
        "加入 Agentic AI-RAN 后的全流程：工单澄清规划 → 物理护栏核验 → 闭环感知交付",
        78.7, 56.0, 1140, 48, size_pt=21.0, color=C["navy"], bold=True,
    )
    add_rect(s, 78.7, 121.9, 1126, 1.0, C["border"])
    add_textbox(s, "Agentic AI-RAN × RIS", 1036, 35.5, 193, 22, size_pt=8.5, color=C["muted"], align=PP_ALIGN.RIGHT)
    add_textbox(s, "Agentic AI-RAN · RIS 通感一体化端到端全流程", 78.7, 689.3, 770, 20, size_pt=8.5, color=C["muted"])
    add_textbox(s, "29", 1147, 688.0, 53, 23, size_pt=9.0, color=C["teal"], bold=True, align=PP_ALIGN.RIGHT)

    # Phase 1 & Phase 2 headers (matching Slide 22 exact x/y)
    add_textbox(s, "阶段 1：起飞前 · 认知澄清与离线权衡（O-RAN 慢环）", 78.7, 148, 540, 24, size_pt=12.0, color=C["teal"], bold=True)
    add_rect(s, 78.7, 176, 540.7, 1.2, C["teal"])

    add_textbox(s, "阶段 2：过铁门 · 护栏放行与盲区粗捕获（空口执行）", 664.0, 148, 540, 24, size_pt=12.0, color=C["teal"], bold=True)
    add_rect(s, 664.0, 176, 540.7, 1.2, C["teal"])

    # Top row boxes (exact Slide 22 grid)
    bx = [78.7, 371.4, 664.0, 956.7]
    bw, bh = 248.0, 118.0
    y_top = 192.0

    add_flow_box(
        s, bx[0], y_top, bw, bh,
        "01  工单解析与缺授权澄清",
        "读懂模糊自然语言工单与红线\n缺授权主动反问（澄清 F1 = 1.00）",
        C["teal_soft"], C["teal"],
    )
    add_flow_box(
        s, bx[1], y_top, bw, bh,
        "02  起飞前 Pareto 算账选型",
        "零耗电调工具扫画质/电量前沿\n硬冲突直接零发射诚实拒服",
        C["teal_soft"], C["teal"],
    )
    add_flow_box(
        s, bx[2], y_top, bw, bh,
        "03  确定性物理护栏硬核验",
        "校安全空域、电量与符号 ≥175\n非法即拦截（已执行违约 0.00%）",
        C["white"], C["card_border"],
    )
    add_flow_box(
        s, bx[3], y_top, bw, bh,
        "04  冻结底座执行与 RIS 粗扫",
        "UAV 飞抵 + 2-bit RIS 联合优化\n5×5 扫盲区 + 去真值门限 13.41 dB",
        C["teal_soft"], C["teal"],
    )

    for ax in (335.0, 628.0, 920.0):
        add_flow_arrow(s, "right", ax, y_top + 50.0, 28.0, 18.0, C["teal"])

    # Down arrow from Box 04 -> Diamond 05
    add_flow_arrow(s, "down", 1071.5, 320.0, 18.0, 44.0, C["teal"])

    # Phase 3 header above bottom row
    add_textbox(s, "阶段 3：锁定后 · 256 符号全带宽精定位与可审计交付（零改动底层）", 78.7, 336, 834, 24, size_pt=12.0, color=C["teal"], bold=True)
    add_rect(s, 78.7, 364, 833.3, 1.2, C["teal"])

    # Bottom row (Right -> Left)
    y_bot = 378.0
    add_flow_diamond(s, 974.0, 372.0, 213.4, 130.0, "05\n捕获成功?", C["orange_soft"], C["orange"])

    add_textbox(s, "是", 928.0, 404.0, 28, 20, size_pt=10.5, color=C["teal"], bold=True, align=PP_ALIGN.CENTER)
    add_flow_arrow(s, "left", 920.0, y_bot + 50.0, 38.0, 18.0, C["teal"])

    add_flow_box(
        s, bx[2], y_bot, bw, bh,
        "06  精 RIS 实时重定心",
        "核验剩余预算 ≥256 符号后放行\n按实测粗位均分 8 组斜扫",
        C["teal_soft"], C["teal"],
    )
    add_flow_arrow(s, "left", 628.0, y_bot + 50.0, 28.0, 18.0, C["teal"])

    add_flow_box(
        s, bx[1], y_bot, bw, bh,
        "07  全带宽延迟窗精定位",
        "12,672 频段截 ±4 格（保能 99%）\n8 组联算破除左右模糊至厘米级",
        C["teal_soft"], C["teal"],
    )
    add_flow_arrow(s, "left", 335.0, y_bot + 50.0, 28.0, 18.0, C["teal"])

    add_flow_box(
        s, bx[0], y_bot, bw, bh,
        "08  SLA 交付与全链路审计",
        "输出 3D 坐标 + 通信达标状态\n附真实能耗/符号账单与轨迹日志",
        C["white"], C["navy"], border_pt=1.6,
    )

    # Fallback / Track A Recovery branch (Down from Diamond 05)
    add_flow_arrow(s, "down", 1071.5, 508.0, 18.0, 34.0, C["orange"])
    add_textbox(s, "否", 1096.0, 513.0, 26, 20, size_pt=10.5, color=C["orange"], bold=True)
    add_flow_box(
        s, bx[3], 548.0, bw, 76.0,
        "失锁重测补救 / 停机保账",
        "预算≥175 补扫+两帧平均(11.01 dB)\n弱目标捞回翻倍；不足即安全停机",
        C["orange_soft"], C["orange"], border_pt=1.4, title_pt=11.0, sub_pt=8.9,
    )

    # Bottom-left comparison + mini-glossary card
    add_rect(s, 78.7, 548.0, 833.3, 76.0, C["white"], C["card_border"], 0.9, rounded=True)
    add_rich_bullets(
        s,
        [
            ("对比第 22 页纯物理层：", "新增起飞前 01–03（澄清 + Pareto 选型 + 0% 违约护栏）与失锁重测；工单达标 +16.0 pp、飞行能耗减半 (-50.6%)。"),
            ("专业名词速查：", "O-RAN 慢环 = 秒级编排；Pareto = 画质/电量最优折中；EVR = 已执行违约率 (0%)；两帧平均 = 叠两回波压噪。"),
        ],
        96.0, 561.0, 800.0, 56.0, title_pt=9.6, body_pt=9.4, title_color=C["teal"], body_color=C["ink"], space_after_pt=7.0,
    )

    # Bottom takeaway line
    add_rect(s, 78.7, 636.0, 1126.0, 1.0, C["border"])
    add_textbox(
        s,
        "核心思路：起飞前先“问清授权、算清电账、过物理铁门”，空口阶段零改动复用 UAV-RIS 底座并配“失锁重测 + 8 组斜扫”稳妥交付。",
        78.7, 645.0, 1126.0, 26.0, size_pt=11.8, color=C["navy"], bold=True,
    )

    s.notes_slide.notes_text_frame.text = (
        "【汇报讲稿】这张图完全沿用前面第 22 页的蛇形流程图风格，一眼就能看出加入 Agentic AI-RAN 后整个系统是怎么闭环运转的。\n"
        "最左上角阶段 1（01、02）是起飞前的智能大脑（O-RAN 慢环）：01 先读懂自然语言模糊工单，如果缺授权边界就主动反问调度员（全量实测澄清 F1 = 1.00）；"
        "02 在无人机还没起飞、一焦耳电都没花之前，先调用物理工具算清画质、精度与电量的 Pareto 权衡前沿，遇到硬冲突直接零发射诚实拒服。\n"
        "接着进入阶段 2（03、04）：大模型提的任何高层方案，必须先过 03 确定性物理护栏硬核验（不撞楼、不越界、电量够、符号够），全量 6,200 组实测已执行违约率 EVR = 0.00%；"
        "放行后才由 04 零改动调用前面冻结好的 28 GHz UAV-RIS 底座完成悬停与 5×5 盲区粗扫，并用纯可观测去真值门限 13.41 dB 判定。\n"
        "右侧 05 菱形判断：万一遇到弱目标第一次抓丢了，只要剩余符号够 175，就走下方橙色补救框做二次补扫+两帧非相干功率平均（Erlang-2 校准门限 11.01 dB），弱目标捕获率直接翻倍；"
        "捕获成功后走下方阶段 3（06、07、08 从右往左），核验 256 符号预算后完成 8 组斜扫与全带宽精定位，最后交付 3D 坐标、通信达标状态和完整可审计能耗账单。"
    )

    prs.save(str(OUT_PPTX))
    print(f"Built Slide-22-style Agentic AI-RAN workflow slide: {OUT_PPTX}")
    return OUT_PPTX


if __name__ == "__main__":
    build()
