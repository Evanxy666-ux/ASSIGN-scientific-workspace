"""Shared localized scientific table renderer."""
import html
import io
import os
from pathlib import Path
from fastapi import HTTPException


def report_pdf(title, note, tables, locale, sid):
    from reportlab.lib.pagesizes import landscape,A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table
    font='Helvetica'
    if locale=='zh':
        font='ASSIGNReportCJK'
        if font not in pdfmetrics.getRegisteredFontNames():
            path=Path(os.environ.get('ASSIGN_REPORT_CJK_FONT',str(Path(os.environ.get('WINDIR','C:/Windows'))/'Fonts'/'Deng.ttf')))
            if not path.is_file():
                raise HTTPException(409,'CONFIGURE_CJK_REPORT_FONT')
            pdfmetrics.registerFont(TTFont(font,str(path)))
    style=ParagraphStyle('report',fontName=font,fontSize=9,leading=12,wordWrap='CJK')
    def text(value):
        return Paragraph(html.escape('' if value is None else str(value)),style)
    rows=[text(title),text(note),text(sid)]
    for head,data in tables:
        rows.extend([Spacer(1,12),Table([[text(v) for v in row] for row in [head,*data]],
                        colWidths=[735/len(head)]*len(head),repeatRows=1)])
    out=io.BytesIO()
    def canvas(*args,**kwargs):
        return Canvas(*args,**{**kwargs,'invariant':1})
    SimpleDocTemplate(out,pagesize=landscape(A4),title=title,leftMargin=36,rightMargin=36).build(rows,canvasmaker=canvas)
    return out.getvalue()
