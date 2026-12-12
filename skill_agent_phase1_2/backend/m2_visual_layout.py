"""Local, paginated HTML and PDF presentation of the same frozen report sections."""
import base64
import io
from html import escape

from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (Image, KeepTogether, LongTable, PageBreak, Paragraph,
                                SimpleDocTemplate, Spacer, Table, TableStyle)

from .m2_visual_pdf import BLUE, BODY, BOLD, GOLD, INK, LINE, MUTED, PALE, REGULAR, _register_fonts


def section(key, title, *blocks):
    return {"key": key, "title": title, "blocks": list(blocks)}


def table(headers, rows, weights=None):
    return ("table", (headers, list(rows), weights))


def paragraph(value):
    return ("p", value)


def figures(items):
    return ("figures", list(items))


def _esc(value):
    return escape(str(value), quote=True)


def html_report(title, lang, sections, key, version, archive):
    css = """
*{box-sizing:border-box}body{background:#e5eeee;color:#293f46;margin:0;font:15px/1.58 'DengXian','Microsoft YaHei',Arial,sans-serif}
main{max-width:900px;margin:24px auto;background:white;padding:40px clamp(20px,6vw,65px)}
header{border-top:5px solid #236a88;padding-top:12px}header small,footer{color:#475f65}h1,h2,h3{color:#173844;line-height:1.22}h1{font-size:32px;margin:.4em 0}
h2{font-size:23px;margin-top:1.5em;border-bottom:1px solid #c7d7d7;padding-bottom:.35em}h3{font-size:15px;margin:1em 0 .2em}p{margin:.45em 0 .8em}
.hero{padding:13px 20px;background:#eaf4f4;border-left:3px solid #236a88;color:#173844;font-weight:bold;font-size:22px}
table{border-collapse:collapse;table-layout:fixed;width:100%;margin:9px 0 17px}th,td{text-align:left;vertical-align:top;overflow-wrap:anywhere;padding:6px 8px;border-bottom:1px solid #dce5e5}th{background:#eaf4f4;color:#173844}
tbody tr:nth-child(even){background:#f8fafa}.images{display:flex;gap:14px;margin:12px 0}.images figure{flex:1;min-width:0;margin:0}.images img{display:block;width:100%;height:170px;object-fit:contain}.images figcaption{font-size:.9em;color:#475f65}
nav a{display:block;color:#236a88}footer{margin-top:20px;border-top:1px solid #c7d7d7;padding-top:9px;font-size:11px;overflow-wrap:anywhere}
@page{size:A4;margin:17mm}@media print{body,main{margin:0;padding:0;background:white}header,h2,h3{break-after:avoid}tr,figure,.images{break-inside:avoid}thead{display:table-header-group}body{font-size:10.5pt}.summary section+section{break-before:page}}
@media(max-width:560px){.images{display:block}.images figure+figure{margin-top:8px}main{margin:0}th,td{padding:4px}}
"""
    label = ("证据档案" if archive else "科研摘要") if lang == "zh" else ("Evidence archive" if archive else "Scientific summary")
    csp = """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">"""
    out = [f'<!doctype html><html lang="{lang}"><meta charset="utf-8">{csp}<meta name="viewport" content="width=device-width,initial-scale=1"><title>{_esc(title)}</title><style>{css}</style>',
           f'<main class="{"archive" if archive else "summary"}"><header><small>ASSIGN · {_esc(label)}</small><h1>{_esc(title)}</h1></header>']
    if archive:
        out.append('<nav aria-label="Contents">' + ''.join(f'<a href="#{s["key"]}">{_esc(s["title"])}</a>' for s in sections) + '</nav>')
    for s in sections:
        out.append(f'<section id="{s["key"]}"><h2>{_esc(s["title"])}</h2>')
        for kind, value in s["blocks"]:
            if kind in {"p", "hero", "label"}:
                tag = 'h3' if kind == 'label' else 'p'
                out.append(f'<{tag} class="{kind}">{_esc(value)}</{tag}>')
            elif kind == "table":
                head, rows, weights = value
                cols = '' if not weights else '<colgroup>' + ''.join(f'<col style="width:{100*w/sum(weights):.2f}%">' for w in weights) + '</colgroup>'
                out.append('<table>' + cols + '<thead><tr>' + ''.join(f'<th scope="col">{_esc(h)}</th>' for h in head) + '</tr></thead><tbody>')
                out.extend('<tr>' + ''.join(f'<td>{_esc(v)}</td>' for v in row) + '</tr>' for row in rows)
                out.append('</tbody></table>')
            elif kind == "figures":
                out.append('<div class="images">')
                for caption, png in value:
                    out.append(f'<figure><img alt="{_esc(caption)}" src="data:image/png;base64,{base64.b64encode(png).decode()}"><figcaption>{_esc(caption)}</figcaption></figure>')
                out.append('</div>')
        out.append('</section>')
    out.append(f'<footer>{_esc(version)} · SHA-256 {key}</footer></main></html>')
    return ''.join(out).encode()


class _Book(SimpleDocTemplate):
    def afterFlowable(self, item):
        if hasattr(item, 'outline_id'):
            self.canv.bookmarkPage(item.outline_id)
            self.canv.addOutlineEntry(item.getPlainText(), item.outline_id, 0, False)


def pdf_report(title, lang, sections, key, version, archive):
    _register_fonts()
    output = io.BytesIO()
    doc = _Book(output, pagesize=A4, topMargin=19*mm, bottomMargin=20*mm, leftMargin=17*mm, rightMargin=17*mm,
                title=title, author="ASSIGN", invariant=1)
    width = doc.width - 12
    base = ParagraphStyle('Body', fontName=REGULAR, fontSize=10, leading=15, textColor=BODY,
                          spaceAfter=6, splitLongWords=True, wordWrap='CJK' if lang == 'zh' else 'LTR')
    def style(name, **kwargs):
        return ParagraphStyle(name, parent=base, **kwargs)
    title_style = style("Title", fontName=BOLD, fontSize=21, leading=27, textColor=INK, spaceAfter=12)
    h2 = style("Section", fontName=BOLD, fontSize=15, leading=20, textColor=INK, keepWithNext=True, spaceBefore=8)
    h3 = style("Subsection", fontName=BOLD, textColor=BLUE, keepWithNext=True, spaceBefore=6)
    small = style("Cell", fontSize=8.6, leading=12, spaceAfter=0)
    head = style("Column", fontName=BOLD, fontSize=8.5, leading=12, textColor=INK, spaceAfter=0)
    hero = style("Metric", fontName=BOLD, fontSize=18, leading=25, textColor=INK, backColor=PALE, borderPadding=7,
                 spaceBefore=8, spaceAfter=16)
    def p(text, face=base):
        return Paragraph(_esc(text), face)
    story = [p(title, title_style)]
    if archive:
        for s in sections:
            story.append(Paragraph(f'<link href="#{s["key"]}" color="#236A88">{_esc(s["title"])}</link>', base))
    for i, s in enumerate(sections):
        if i and not archive:
            story.append(PageBreak())
        heading = p(s["title"], h2)
        heading.outline_id = s['key']
        story.append(heading)
        for kind, value in s["blocks"]:
            if kind in {'p', 'hero', 'label'}:
                story.append(p(value, {'p':base,'hero':hero,'label':h3}[kind]))
            elif kind == 'table':
                headers, rows, weights = value
                weights = weights or [1] * len(headers)
                cells = [[p(h, head) for h in headers]] + [[p(v, small) for v in row] for row in rows]
                data = LongTable(cells, colWidths=[width*w/sum(weights) for w in weights], repeatRows=1,
                                 hAlign='LEFT', splitByRow=1, splitInRow=1)
                data.setStyle(TableStyle([('VALIGN',(0,0),(-1,-1),'TOP'),('BACKGROUND',(0,0),(-1,0),PALE),
                                          ('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,colors.HexColor('#F8FAFA')]),
                                          ('LINEBELOW',(0,0),(-1,0),.5,LINE),('TOPPADDING',(0,0),(-1,-1),4),
                                          ('BOTTOMPADDING',(0,0),(-1,-1),4)]))
                story.extend([data, Spacer(1,6)])
            elif kind == 'figures' and value:
                col = width / len(value)
                cells = []
                for caption, png in value:
                    with PILImage.open(io.BytesIO(png)) as im:
                        scale = min((col-14)/im.width, 170/im.height)
                        pic = Image(io.BytesIO(png), im.width*scale, im.height*scale)
                    cells.append([pic, Spacer(1,4), p(caption,small)])
                group = Table([cells], [col]*len(cells))
                group.setStyle(TableStyle([('VALIGN',(0,0),(-1,-1),'TOP')]))
                story.append(KeepTogether([group,Spacer(1,6)]))
    label = ("证据档案" if archive else "科研摘要") if lang=='zh' else ("Evidence archive" if archive else "Scientific summary")
    def footer(c, document):
        c.saveState()
        c.setFont(REGULAR, 8)
        c.setFillColor(MUTED)
        c.drawString(doc.leftMargin, A4[1]-13*mm, 'ASSIGN  /  ' + label)
        c.setStrokeColor(LINE)
        c.line(doc.leftMargin,15*mm,A4[0]-doc.rightMargin,15*mm)
        c.drawString(doc.leftMargin,10*mm,version + '  ·  ' + key[:16])
        c.drawRightString(A4[0]-doc.rightMargin,10*mm,str(document.page))
        c.restoreState()
    doc.build(story,onFirstPage=footer,onLaterPages=footer)
    return output.getvalue()
