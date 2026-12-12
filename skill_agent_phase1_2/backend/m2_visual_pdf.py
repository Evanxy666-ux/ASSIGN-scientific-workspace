"""Portrait mentor-facing PDF preview for a single-seed, two-frame comparison.

The caller supplies a verified, read-only report model and presentation images.
No database, scientific worker, or artifact store is accessed here.
"""
import io
import os
from pathlib import Path
import re

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph


PAGE_W, PAGE_H = A4
MARGIN = 52
WIDTH = PAGE_W - 2 * MARGIN
INK = HexColor("#173844")
BODY = HexColor("#293F46")
MUTED = HexColor("#475F65")
BLUE = HexColor("#236A88")
GOLD = HexColor("#C78526")
LINE = HexColor("#C7D7D7")
PALE = HexColor("#EAF4F4")
REGULAR = "ASSIGNVisualDeng"
BOLD = "ASSIGNVisualDengBold"


def _register_fonts():
    font_dir = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    regular = Path(os.environ.get("ASSIGN_REPORT_CJK_FONT", str(font_dir / "Deng.ttf")))
    bold = Path(os.environ.get("ASSIGN_REPORT_CJK_BOLD_FONT", str(regular.with_name("Dengb.ttf"))))
    for name, path in ((REGULAR, regular), (BOLD, bold)):
        if name not in pdfmetrics.getRegisteredFontNames():
            if not path.is_file():
                raise FileNotFoundError("Required embedded report font: " + path.name)
            pdfmetrics.registerFont(TTFont(name, str(path)))


def _text(canvas, x, top, value, size=11.5, *, bold=False, color=BODY, align="left"):
    canvas.setFont(BOLD if bold else REGULAR, size)
    canvas.setFillColor(color)
    draw = {"left": canvas.drawString, "right": canvas.drawRightString,
            "center": canvas.drawCentredString}[align]
    draw(x, PAGE_H - top, str(value))


_TEXT_UNITS = re.compile(
    r"[ \t]+|[（《〈「『“‘【(]*"
    r"(?:[A-Za-z0-9αβÅ]+(?:[·./-][A-Za-z0-9αβÅ]+)*(?: (?:nM|Å|aa)\b)?|[^\s])"
    r"[，。；：、！？）》〉」』”’】,;:!?)]*"
)


def _para(canvas, x, top, width, value, size=11.5, leading=18, *, bold=False, color=BODY):
    # Break between Chinese text units, keeping punctuation with its adjacent
    # word and preserving Latin names, decimal values, and scientific symbols.
    font = BOLD if bold else REGULAR
    lines = []
    for block in str(value).split("\n"):
        line = ""
        for unit in _TEXT_UNITS.findall(block):
            trial = line + unit
            if line.strip() and pdfmetrics.stringWidth(trial.rstrip(), font, size) > width:
                lines.append(line.rstrip())
                line = unit.lstrip()
            else:
                line = trial
        lines.append(line.strip())
    for line in lines:
        if pdfmetrics.stringWidth(line, font, size) > width + 0.01:
            raise ValueError("Unbreakable text exceeds the report column")
        _text(canvas, x, top + size, line, size, bold=bold, color=color)
        top += leading
    return top


def _rule(canvas, left, right, top, color=LINE, weight=0.65):
    canvas.setStrokeColor(color)
    canvas.setLineWidth(weight)
    canvas.line(left, PAGE_H - top, right, PAGE_H - top)


def _background(canvas, left, top, width, height, color=PALE):
    canvas.setFillColor(color)
    canvas.rect(left, PAGE_H - top - height, width, height, stroke=0, fill=1)


def _running(canvas, doc, number):
    _text(canvas, MARGIN, 45, "ASSIGN", 14, bold=True, color=INK)
    _text(canvas, MARGIN + 65, 45, "/  科研摘要", 10.5, color=MUTED)
    _text(canvas, PAGE_W - MARGIN, 45, str(doc["accession"]), 11, align="right", color=MUTED)
    _rule(canvas, MARGIN, PAGE_W - MARGIN, 58)
    _rule(canvas, MARGIN, PAGE_W - MARGIN, PAGE_H - 48)
    _text(canvas, MARGIN, PAGE_H - 31, "科研快照  " + doc["snapshot_sha256"][:12], 9.5, color=MUTED)
    _text(canvas, PAGE_W - MARGIN, PAGE_H - 31, f"{number} / 3", 9.5, color=MUTED, align="right")


def _ensure_page(top):
    if top > PAGE_H - 60:
        raise ValueError("Visual summary content exceeds the safe A4 page area")


def _overview(canvas, doc):
    _running(canvas, doc, 1)
    title = doc["title"]
    # The comparison phrase stays with its experimental object when line breaking.
    if "与实验参考" in title:
        first, second = title.split("与实验参考", 1)
        title = first.rstrip() + "\n与实验参考" + second
    top = _para(canvas, MARGIN, 86, WIDTH, title, 25.5, 34, bold=True, color=INK)
    context = [doc["target"] + " · " + doc["accession"]]
    if doc.get("species"):
        context.append(str(doc["species"]))
    if doc.get("construct_label"):
        context.append(str(doc["construct_label"]))
    elif doc.get("construct_length"):
        context.append(f"全长 {doc['construct_length']} aa")
    top = _para(canvas, MARGIN, top + 13, WIDTH, "   /   ".join(context), 11, 16, color=MUTED)
    top += 24
    _background(canvas, MARGIN, top, WIDTH, 112)
    _background(canvas, MARGIN, top, 3.4, 112, BLUE)
    hero_left = MARGIN + 19
    _text(canvas, hero_left, top + 28, "模型预测 IC50-like", 12, bold=True, color=INK)
    _text(canvas, hero_left, top + 86, doc["ic50"], 46, bold=True, color=BLUE)
    number_width = pdfmetrics.stringWidth(str(doc["ic50"]), BOLD, 46)
    _text(canvas, hero_left + number_width + 9, top + 86, "nM", 20, color=BLUE)
    _text(canvas, MARGIN + WIDTH - 18, top + 55, "Run 级亲和力", 12, bold=True, color=INK, align="right")
    _text(canvas, MARGIN + WIDTH - 18, top + 78,
          f"Seed {doc['seed']}  ·  有效 Seed 数 {doc['seed_count']}", 10.8, color=MUTED, align="right")

    top += 153
    _text(canvas, MARGIN, top, "核心发现", 16, bold=True, color=INK)
    top += 12
    for item in doc["findings"]:
        top = _para(canvas, MARGIN, top, WIDTH, item, 12.3, 20) + 10

    top += 27
    _text(canvas, MARGIN, top, "模型输出", 16, bold=True, color=INK)
    top += 16
    _rule(canvas, MARGIN, MARGIN + WIDTH, top, color=INK, weight=0.85)
    columns = [
        ("结合概率", doc["probability"], "预测任务 · Run 级"),
        ("结构置信度", doc["confidence"], "结构阶段 · 整体置信度"),
        ("配体 iPTM", doc["ligand_iptm"], "结构阶段 · 配体界面"),
    ]
    for i, (label, value, source) in enumerate(columns):
        x = MARGIN + i * WIDTH / len(columns)
        _text(canvas, x, top + 24, label, 11, color=MUTED)
        _text(canvas, x, top + 51, value, 20, bold=True, color=INK)
        _text(canvas, x, top + 74, source, 10, color=MUTED)
    _rule(canvas, MARGIN, MARGIN + WIDTH, top + 89)
    _ensure_page(top + 89)
    canvas.showPage()


def _fit_image(canvas, raw, x, top, width, height):
    image = ImageReader(io.BytesIO(raw))
    w, h = image.getSize()
    scale = min(width / w, height / h)
    dw, dh = w * scale, h * scale
    canvas.drawImage(image, x + (width - dw) / 2, PAGE_H - top - (height + dh) / 2,
                     width=dw, height=dh, mask="auto")


def _structure(canvas, doc, images):
    _running(canvas, doc, 2)
    top = _para(canvas, MARGIN, 85, WIDTH, "受体拟合与配体位置", 25.5, 34, bold=True, color=INK)
    top = _para(canvas, MARGIN, top + 10, WIDTH,
                f"实验锚点  {doc['reference']}     /     预测构象  {doc['candidate']} · Seed {doc['seed']}",
                11, 16, color=MUTED)
    top += 25
    gutter = 19
    panel = (WIDTH - gutter) / 2
    for i, (mode, label) in enumerate([("GLOBAL", "A   GLOBAL · 全局拟合"), ("POCKET", "B   POCKET · 口袋拟合")]):
        x = MARGIN + i * (panel + gutter)
        frame = doc["frames"][mode]
        _rule(canvas, x, x + panel, top, color=BLUE, weight=1.2)
        _text(canvas, x, top + 24, label, 13.3, bold=True, color=INK)
        _fit_image(canvas, images[mode], x, top + 38, panel, 225)
        _rule(canvas, x, x + panel, top + 271)
        _text(canvas, x, top + 292, f"{frame['ca']} 个 Cα   /   RMSD {frame['rmsd']} Å", 11.1, bold=True, color=INK)
    top += 315

    _text(canvas, MARGIN, top + 11, "图中对象", 12, bold=True, color=INK)
    lines = [
        (GOLD, f"{doc['reference']}：实验受体（Cartoon）和 {doc['reference_ligand']} 配体碳原子"),
        (BLUE, f"{doc['candidate']}：预测配体碳原子"),
    ]
    for color, value in lines:
        top += 23
        _background(canvas, MARGIN + 1, top + 1, 12, 7, color)
        _text(canvas, MARGIN + 22, top + 9, value, 10.5, color=BODY)
    _rule(canvas, MARGIN, MARGIN + WIDTH, top + 26)
    top = _para(canvas, MARGIN, top + 40, WIDTH, doc["caption"], 10.8, 17.8)
    _ensure_page(top)
    canvas.showPage()


def _contacts(canvas, doc):
    _running(canvas, doc, 3)
    rows = doc["thresholds"]
    selected = next(row for row in rows if float(row["cutoff"]) == 4.0)
    top = _para(canvas, MARGIN, 85, WIDTH, "残基接触与相互作用", 25.5, 34, bold=True, color=INK)
    top = _para(canvas, MARGIN, top + 10, WIDTH,
                f"{doc['candidate']} · Seed {doc['seed']}    /    实验参考 {doc['reference']}",
                11, 16, color=MUTED) + 22
    _text(canvas, MARGIN, top, "4.0 Å 重原子距离接触", 15, bold=True, color=INK)
    top += 13
    _background(canvas, MARGIN, top, WIDTH, 78)
    figures = [
        (f"{selected['intersection']}/{selected['union']}", "交集 / 并集"),
        (selected["jaccard"], "Jaccard"),
        (str(selected["domain"]), "共同可判定位点"),
    ]
    for i, (value, label) in enumerate(figures):
        x = MARGIN + i * WIDTH / len(figures) + 15
        _text(canvas, x, top + 37, value, 24, bold=True, color=BLUE)
        _text(canvas, x, top + 60, label, 11, color=BODY)

    top += 109
    _text(canvas, MARGIN, top, "四档距离阈值", 15, bold=True, color=INK)
    top += 17
    # Numeric columns align to their right edge. The selected threshold is also marked in bold.
    stops = [0, 0.20, 0.50, 0.64, 0.78, 1]
    def row_text(items, y, bold=False, color=BODY):
        for col, value in enumerate(items):
            left = MARGIN + stops[col] * WIDTH
            right = MARGIN + stops[col + 1] * WIDTH
            _text(canvas, left + 7 if col == 0 else right - 8, y, value, 11,
                  bold=bold, color=color, align="left" if col == 0 else "right")
    _rule(canvas, MARGIN, MARGIN + WIDTH, top, color=INK, weight=0.9)
    row_text(["阈值", "共同可判定位点", "交集", "并集", "Jaccard"], top + 21, True, INK)
    top += 30
    for row in rows:
        if row is selected:
            _background(canvas, MARGIN, top, WIDTH, 27, PALE)
        _rule(canvas, MARGIN, MARGIN + WIDTH, top)
        row_text([f"{row['cutoff']} Å", row["domain"], row["intersection"], row["union"], row["jaccard"]],
                 top + 18, row is selected)
        top += 27
    _rule(canvas, MARGIN, MARGIN + WIDTH, top)
    top = _para(canvas, MARGIN, top + 13, WIDTH,
                f"在 4.0 Å 下，两个构象共有 {selected['intersection']} 个接触位点；"
                f"{doc['candidate']} 独有 {doc['native_only']} 个，实验参考独有 {doc['reference_only']} 个。",
                11, 17)
    top += 30
    _text(canvas, MARGIN, top, "PLIP 相互作用", 15, bold=True, color=INK)
    top += 13
    top = _para(canvas, MARGIN, top, WIDTH,
                f"预测构象 {doc['candidate']} 的 PLIP 分析记录了 {doc['plip_count']} 项相互作用。",
                11.5, 18)
    top = _para(canvas, MARGIN, top + 8, WIDTH, doc["plip_limit"], 11.5, 18)
    _ensure_page(top)
    canvas.showPage()


def render_visual_summary_pdf(doc, images):
    """Render the checked single-seed report without changing frozen evidence."""
    _register_fonts()
    output = io.BytesIO()
    canvas = Canvas(output, pagesize=A4, pageCompression=1, invariant=1)
    canvas.setTitle(doc["title"])
    canvas.setAuthor("ASSIGN")
    canvas.setSubject("科研摘要 · " + doc["snapshot_sha256"])
    _overview(canvas, doc)
    _structure(canvas, doc, images)
    _contacts(canvas, doc)
    canvas.save()
    return output.getvalue()
