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
    from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table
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
    en=locale=="en"
    head.keepWithNext=True
    tiny.alignment=0
    def grid(data,widths):
        rows=[[para(v,tiny) for v in row] for row in data]
        table=Table(rows,colWidths=widths,repeatRows=1,splitByRow=1)
        table.setStyle([('VALIGN',(0,0),(-1,-1),'MIDDLE'),('LINEABOVE',(0,0),(-1,0),1.2,colors.black),
                        ('LINEBELOW',(0,0),(-1,0),.6,colors.black),('LINEBELOW',(0,-1),(-1,-1),1.2,colors.black),
                        ('LEFTPADDING',(0,0),(-1,-1),3),('RIGHTPADDING',(0,0),(-1,-1),3)])
        story.extend([table,Spacer(1,10)])
    story=[para('ASSIGN   /   RESEARCH ARTICLE',tiny),Spacer(1,9),para(article['title'],title),
           para('Abstract' if en else '摘要',head),para(article['abstract'])]
    box=ParagraphStyle('highlights',parent=style,backColor=colors.HexColor('#edf4f2'),borderPadding=8,alignment=0)
    story.extend([Spacer(1,6),Paragraph(('<b>Highlights</b>' if en else '研究亮点')+'<br/>'+
                  '<br/>'.join('• '+html.escape(v) for v in article.get('highlights',[])),box),Spacer(1,7)])
    for i,section in enumerate(article['sections'],1):
        story.append(para(f"{i}. {section['title']}",head))
        story.extend(para(v) for v in section.get('paragraphs',[section['text']]))
        for num in ([i-1] if 2<=i<=5 else [])+section.get("additional_figures",[]):
            caption,png=figures[num-1]
            story.append(KeepTogether([Image(io.BytesIO(png),width=505,height=505*960/1400),
                                       Spacer(1,6),para(caption)]))
        if i==5:
            story.append(para('Table 1. Experimental priorities and controls' if en else '表 1 · 实验提名与对照',head))
            data=[article['table']['columns'],*article['table']['rows']]
            for start in range(1,len(data[0]),6):
                block=[[row[0],*row[start:start+6]] for row in data]
                count=len(block[0])-1
                grid(block,[85]+[425/count]*count)
        for extra in section.get("tables",[]):
            if extra["rows"]:
                story.append(para(extra["title"],head))
                grid([extra["columns"],*extra["rows"]],[510/len(extra["columns"])]*len(extra["columns"]))
    story.extend([para(article['boundary']),para('Appendix Table S1. Provenance' if en else '附录表 S1 · 数据溯源清单',head)])
    grid([['Name','Type','SHA-256'] if en else ['名称','类型','SHA-256'],
          *[[r['name'],r['type'],r['sha256']] for r in article.get('provenance_appendix',[])]],[83,76,351])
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
                self.setFont(font,7);self.drawString(36,24,"Snapshot SHA-256 "+sid[:12])
                self.drawRightString(A4[0]-36,24,f"{self._pageNumber} / {total}")
                super().showPage()
            super().save()
    doc=SimpleDocTemplate(out,pagesize=A4,title=article['title'],leftMargin=34,rightMargin=34,topMargin=51,bottomMargin=43)
    doc.build(story,canvasmaker=Numbered)
    return out.getvalue()
