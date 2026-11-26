"""Shared localized scientific table renderer."""
import html
import io
import os
from pathlib import Path
from fastapi import HTTPException


def report_pdf(title, note, tables, locale, sid, figures=None, *, snapshot_footer=False):
    from reportlab.lib.pagesizes import landscape,A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.platypus import Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table
    from reportlab.lib import colors
    font='Helvetica'
    path=Path(os.environ.get('ASSIGN_REPORT_CJK_FONT',str(Path(os.environ.get('WINDIR','C:/Windows'))/'Fonts'/'Deng.ttf')))
    # A configured Unicode face also preserves Greek scientific symbols in English summaries.
    if locale=='zh' or (figures is not None and path.is_file()):
        font='ASSIGNReportCJK'
        if font not in pdfmetrics.getRegisteredFontNames():
            if not path.is_file():
                raise HTTPException(409,'CONFIGURE_CJK_REPORT_FONT')
            pdfmetrics.registerFont(TTFont(font,str(path)))
    style=ParagraphStyle('report',fontName=font,fontSize=9,leading=12,wordWrap='CJK')
    def text(value):
        return Paragraph(html.escape('' if value is None else str(value)),style)
    heading=ParagraphStyle('report-heading',parent=style,fontSize=17,leading=22,spaceAfter=7)
    rows=[text(title),text(note),text(sid)] if figures is None else [Paragraph(html.escape(title),heading),text(note)]
    for head,data in tables:
        table=Table([[text(v) for v in row] for row in [head,*data]],colWidths=[735/len(head)]*len(head),repeatRows=1)
        if figures is not None: table.setStyle([('VALIGN',(0,0),(-1,-1),'TOP'),('BACKGROUND',(0,0),(-1,0),colors.HexColor('#e8f0f0')),
                        ('LINEBELOW',(0,0),(-1,0),0.6,colors.HexColor('#6c858a')),
                        ('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,colors.HexColor('#f6f8f8')])])
        rows.extend([Spacer(1,12 if figures is None else 10),table])
    for caption, raster in figures or ():
        figure=Image(io.BytesIO(raster))
        figure._restrictSize(710,370)
        rows.extend([PageBreak(),KeepTogether([Paragraph(html.escape(caption),heading),figure])])
    if figures is not None and not snapshot_footer:
        rows.extend([Spacer(1,8),text(sid)])
    out=io.BytesIO()
    def canvas(*args,**kwargs):
        return Canvas(*args,**{**kwargs,'invariant':1})
    def footer(page, document):
        page.saveState()
        page.setFont(font, 8)
        page.drawString(36, 24, sid)
        page.drawRightString(landscape(A4)[0]-36, 24, str(document.page))
        page.restoreState()
    document=SimpleDocTemplate(out,pagesize=landscape(A4),title=title,leftMargin=36,rightMargin=36)
    callbacks={"onFirstPage":footer,"onLaterPages":footer} if snapshot_footer else {}
    document.build(rows,canvasmaker=canvas,**callbacks)
    return out.getvalue()
