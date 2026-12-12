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

def manuscript_pdf(article,figures,locale,sid):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib import colors
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.platypus import Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table
    from reportlab.lib.enums import TA_JUSTIFY
    out=io.BytesIO()
    font='ASSIGNReportCJK'
    path=Path(os.environ.get('ASSIGN_REPORT_CJK_FONT',str(Path(os.environ.get('WINDIR','C:/Windows'))/'Fonts'/'Deng.ttf')))
    if font not in pdfmetrics.getRegisteredFontNames():
        if not path.is_file():raise HTTPException(409,'CONFIGURE_CJK_REPORT_FONT')
        pdfmetrics.registerFont(TTFont(font,str(path)))
    style=ParagraphStyle('manuscript-body',fontName=font,fontSize=10,leading=16,wordWrap='CJK',spaceAfter=8,alignment=TA_JUSTIFY)
    title=ParagraphStyle('manuscript-title',parent=style,fontSize=23,leading=30,textColor=colors.HexColor('#174d57'),spaceAfter=16)
    head=ParagraphStyle('manuscript-heading',parent=style,fontSize=16,leading=22,spaceBefore=9,textColor=colors.HexColor('#174d57'))
    tiny=ParagraphStyle('manuscript-table',parent=style,fontSize=7,leading=10,spaceAfter=0)
    para=lambda v,st=style:Paragraph(html.escape(str(v)),st)
    story=[para(article['title'],title),para(('Abstract' if locale=='en' else '摘要'),head),para(article['abstract'])]
    for i,section in enumerate(article['sections'],1):
        story.extend([para(f"{i}. {section['title']}",head),para(section['text'])])
    for caption,png in figures:
        story.extend([PageBreak(),KeepTogether([Image(io.BytesIO(png),width=515,height=359.5),Spacer(1,9),para(caption),para(article['boundary'],tiny)])])
    story.extend([PageBreak(),para('Table 1. '+('Experimental candidate nominations and controls' if locale=='en' else '实验候选提名与对照'),head)])
    columns=article['table']['columns']; data=article['table']['rows']
    for indices in ([0,1,2,3,4,5,6,7],[0,8,9,10,11,12,13,14,15,16]):
        cells=[[para(row[i],tiny) for i in indices] for row in [columns,*data]]
        widths=[80,95,72,45,45,61,56,61] if len(indices)==8 else [77]+[48.5]*9
        tbl=Table(cells,colWidths=widths,repeatRows=1,splitByRow=1)
        tbl.setStyle([('VALIGN',(0,0),(-1,-1),'TOP'),('BACKGROUND',(0,0),(-1,0),colors.HexColor('#dceae7')),
                      ('LINEBELOW',(0,0),(-1,0),.8,colors.HexColor('#32676b')),('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,colors.HexColor('#f3f6f5')])])
        story.extend([tbl,Spacer(1,20)])
    class Numbered(Canvas):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,**{**kwargs,'invariant':1});self.frames=[]
        def showPage(self):
            self.frames.append(dict(self.__dict__));self._startPage()
        def save(self):
            total=len(self.frames)
            for frame in self.frames:
                self.__dict__.update(frame)
                self.setFont(font,8);self.drawString(36,A4[1]-26,article['title'][:65])
                self.setFont(font,7);self.drawString(36,24,"Snapshot SHA-256 "+sid)
                self.drawRightString(A4[0]-36,24,f"{self._pageNumber} / {total}")
                super().showPage()
            super().save()
    doc=SimpleDocTemplate(out,pagesize=A4,title=article['title'],leftMargin=34,rightMargin=34,topMargin=51,bottomMargin=43)
    doc.build(story,canvasmaker=Numbered)
    return out.getvalue()
