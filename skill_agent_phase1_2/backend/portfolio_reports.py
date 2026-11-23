"""Locale-independent scientific snapshot; render localized reports from that snapshot only."""
import csv
import hashlib
import html
import io
import json
import os
from pathlib import Path
from typing import Literal
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from fastapi import APIRouter, HTTPException, Request, Response
from .db import json_value
from .artifacts import verified_bytes
from .external_handoffs import Strict
from .optimization_portfolio import _get, status
from ..scientific.contracts import canonical_json, digest


COPY={
    'zh':('母体优化组合报告','母体','衍生物','已登记谱系','已绑定评价','配对目标','母体值','衍生物值','变化','单位',
          '可比较性与实验验证须分别核验。空值表示暂无合格观测。','状态','证据快照'),
    'en':('Parent optimization portfolio','Parent','Derivative','Registered lineages','Bound evaluations','Paired objective',
          'Parent value','Derivative value','Change','Unit','Comparisons require compatible evidence. An empty value indicates no qualified observation.',
          'Status','Evidence snapshot')}
STATUS={'MET':('已达目标','Objective met'),'NOT_MET':('未达目标','Objective not met'),
        'NOT_EVALUABLE':('暂无法评价','Insufficient evidence'),'DESCRIPTIVE_MODEL_DELTA':('模型描述性差值','Descriptive model difference')}
OBJECTIVES={
    'LOWER_MW':('降低分子量','Lower molecular weight'),'LOWER_CLOGP':('降低 cLogP','Lower cLogP'),
    'IMPROVE_SOLUBILITY':('提高预测水溶性','Increase predicted aqueous solubility'),
    'IMPROVE_CACO2_PERMEABILITY':('提高预测 Caco-2 透膜性','Increase predicted Caco-2 permeability'),
    'REDUCE_MICROSOMAL_CLEARANCE':('降低预测微粒体清除率','Reduce predicted microsomal clearance'),
    'REDUCE_HERG_RISK':('降低预测 hERG 风险','Reduce predicted hERG risk'),
    'MAINTAIN_ON_TARGET':('保持主靶预测结合','Maintain predicted on-target binding'),
    'REDUCE_OFF_TARGET':('降低潜在脱靶预测结合','Reduce predicted off-target binding'),
    'PRESERVE_KEY_CONTACTS':('保持关键残基接触','Retain key residue contacts'),
    'PRESERVE_CORE':('保留登记核心骨架','Retain the registered core scaffold')}


def registered_comparisons(conn, rid, pid):
    """Only consume a registered comparison whose three derivative QC/PLIP pins
    descend from this portfolio's actual D2 tasks. A bound task is not a result.
    """
    rows=conn.execute('''SELECT b.parent_id, o.derivative_record_id, o.canonical_record_id,
        m.identity, t.parameters->>'target_accession' AS target, b.payload->>'seed' AS seed,
        q.result->>'artifact_id' AS qc, p.result->>'artifact_id' AS plip
        FROM portfolio_evaluation_bindings b
        JOIN portfolio_child_origins o USING(portfolio_id,parent_id,derivative_record_id)
        JOIN molecules m ON m.id=b.parent_id JOIN input_batches ib ON ib.id=m.batch_id AND ib.research_id=%s
        JOIN tasks t ON t.id=b.task_id AND t.kind='d2' AND t.status='COMPLETED'
        JOIN task_dependencies qd ON qd.run_id=t.run_id AND qd.depends_on=t.node_key
        JOIN tasks q ON q.run_id=t.run_id AND q.node_key=qd.node_key AND q.kind='qc' AND q.status='COMPLETED'
        JOIN task_dependencies pd ON pd.run_id=q.run_id AND pd.depends_on=q.node_key
        JOIN tasks p ON p.run_id=q.run_id AND p.node_key=pd.node_key AND p.kind='plip' AND p.status='COMPLETED'
        WHERE b.portfolio_id=%s ORDER BY b.parent_id,b.evaluation_key''',(rid,pid)).fetchall()
    result=[]
    if not rows:
        return result
    for row in conn.execute("""SELECT a.* FROM artifacts a JOIN runs r ON r.id=a.run_id WHERE
            r.research_id=%s AND a.kind='SCIENTIFIC_COMPARISON_RESULT' ORDER BY a.id""",(rid,)).fetchall():
        report=json.loads(verified_bytes(row))
        if (report.get('research_id')!=str(rid) or report.get('run_id')!=str(row['run_id'])
                or report.get('evidence_mode')!='REGISTERED_PRODUCTION' or report.get('comparison')!='PARENT_DERIVATIVE'
                or not report.get('relationship_verified') or report.get('calculation_status')!='COMPLETE'
                or not (report.get('formal_ranking_eligible') or report.get('provenance_scope')=='INDEPENDENT_EXPLORATORY_D2')):
            continue
        subject=report['subject']
        for parent in matched_comparison_parents(report,rows):
            result.append({'parent_id':parent,'derivative_record_id':subject['molecule_id'],'target':subject['target_accession'],
                'artifact_id':str(row['id']),'sha256':row['sha256'],'scientific_status':report['scientific_status'],
                'formal_ranking_eligible':report['formal_ranking_eligible'],'provenance_scope':report.get('provenance_scope'),
                'parent':report['baseline_affinity'],'derivative':report['subject_affinity'],
                'contacts':report['contacts'],'seed_evidence':{side:[{'seed':s['seed'],'artifacts':s['artifacts']} for s in seeds]
                    for side,seeds in report['seed_evidence'].items()}})
    return result


def matched_comparison_parents(report, rows):
    """One canonical child can have several origins. Match each full parent graph
    and each corresponding seed's registered QC and contact artifacts separately.
    """
    subject=report['subject']
    baseline=report['seed_evidence']['baseline']
    side=report['seed_evidence']['subject']
    if (subject['target_accession']!=report['baseline']['target_accession']
            or sorted(s['seed'] for s in side)!=[17,29,43] or sorted(s['seed'] for s in baseline)!=[17,29,43]):
        return
    pinned={(str(s['seed']),s['artifacts'].get('qc_artifact_id'),s['artifacts'].get('plip_artifact_id')) for s in side}
    if any(not qc or not plip for _,qc,plip in pinned):
        return
    for parent in sorted({str(r['parent_id']) for r in rows}):
        matching=[r for r in rows if str(r['parent_id'])==parent and r['target']==subject['target_accession']
                  and subject['molecule_id'] in (r['derivative_record_id'],r['canonical_record_id'])]
        if not matching or not pinned.issubset({(r['seed'],r['qc'],r['plip']) for r in matching}):
            continue
        identity=matching[0]['identity']
        if all(s['ligand_identity']['inchikey']==identity['full_inchikey'] and
               s['ligand_identity']['isomeric_smiles']==identity['canonical_isomeric_smiles'] for s in baseline):
            yield parent


def project(view, decision):
    parents=[{'id':p['molecule_id'],'name':p.get('display_name') or p['molecule_id'],
              'full_inchikey':p['full_inchikey'],'origins':p['registered_origins'],'evaluations':p['bound_evaluations'],
              'hold':p['hold_reason'],'tradeoffs':p.get('tradeoffs')} for p in view['parents']]
    return {'schema':'PortfolioReport.v1','research_id':decision['research_id'],'portfolio_id':view['id'],
            'portfolio_sha256':view['sha256'],'decision_sha256':digest(decision),'screening_source':decision['source'],
            'stage':decision['stage'],'selection_mode':decision['mode'],'approval_status':view['status'],
            'parents':parents,'lineages':view['lineages'],'evaluations':view['evaluations'],
            'resource_holds':view['resource_holds'],'experimental_validation':False,
            'formal_query_binding':'REQUIRES_SEPARATE_ORIGINAL_QUERY_EVIDENCE'}


def freeze_report(conn,rid,pid):
    portfolio=_get(conn,rid,pid,lock=True)
    contract=portfolio['contract']
    decision=conn.execute('SELECT payload,sha256 FROM candidate_selection_decisions WHERE id=%s AND research_id=%s',
                          (portfolio['decision_id'],rid)).fetchone()
    if (not decision or digest(decision['payload'])!=decision['sha256']
            or contract['decision_sha256']!=decision['sha256'] or contract['decision_id']!=str(portfolio['decision_id'])
            or contract['research_id']!=str(rid) or decision['payload']['research_id']!=str(rid)):
        raise HTTPException(409,'PORTFOLIO_REPORT_DECISION_BINDING_INVALID')
    snapshot=project(status(conn,portfolio),decision['payload'])
    snapshot['registered_comparisons']=registered_comparisons(conn,rid,pid)
    sid=digest(snapshot)
    conn.execute('INSERT INTO portfolio_reports(snapshot_id,research_id,portfolio_id,payload) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING',
                 (sid,rid,pid,json_value(snapshot)))
    return {'snapshot_id':sid,'downloads':{l:f'/api/v1/researches/{rid}/portfolio-reports/{sid}/{l}.zip' for l in COPY}}


def report_tables(s,locale):
    t=COPY[locale]
    names={p['id']:p['name'] for p in s['parents']}
    counts=[[p['name'],p['origins'],p['evaluations']] for p in s['parents']]
    goals=[]
    for child in s['lineages']:
        for g in (child.get('objective_assessment') or {}).get('objectives',[]):
            goals.append([names[str(child['parent_id'])],child['derivative_record_id'],g['objective'],g.get('parent_value'),
                          g.get('value'),g.get('delta_child_minus_parent'),g.get('unit'),g['status']])
    comparison_headers=([t[1],t[2],'靶点','母体三 Seed 预测 IC50-like 中位数 (nM)','衍生物三 Seed 预测 IC50-like 中位数 (nM)','残基 Jaccard','比较资格']
        if locale=='zh' else [t[1],t[2],'Target','Parent three-seed median predicted IC50-like (nM)',
                                'Derivative three-seed median predicted IC50-like (nM)','Residue Jaccard','Qualification'])
    comparisons=[[names[c['parent_id']],c['derivative_record_id'],c['target'],c['parent']['median_predicted_ic50_like_nm'],
        c['derivative']['median_predicted_ic50_like_nm'],c['contacts']['consensus_j_res'],c['scientific_status']]
        for c in s.get('registered_comparisons',[])]
    return [([t[1],t[3],t[4]],counts),([t[1],t[2],t[5],t[6],t[7],t[8],t[9],t[11]],goals),(comparison_headers,comparisons)]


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


def render(s,locale):
    t=COPY[locale]
    tables=report_tables(s,locale)
    sid=digest(s)
    files={'snapshot.json':canonical_json(s).encode()}
    parts=[f'<!doctype html><html lang="{locale}"><meta charset="utf-8"><title>{t[0]}</title><h1>{t[0]}</h1><p>{t[10]}</p>']
    display_tables=[]
    csv_headers={'parents.csv':['parent','origins','evaluations'],
        'objectives.csv':['parent','derivative','objective','parent_value','derivative_value','delta','unit','status'],
        'comparisons.csv':['parent','derivative','target','parent_median_predicted_ic50_like_nm','derivative_median_predicted_ic50_like_nm','residue_jaccard','scientific_status']}
    for filename,(head,rows) in zip(csv_headers,tables):
        translated=rows
        if filename=='objectives.csv':
            translated=[[*r[:2],OBJECTIVES.get(r[2],(r[2],r[2]))[locale=='en'],*r[3:-1],
                         STATUS.get(r[-1],(r[-1],r[-1]))[locale=='en']] for r in rows]
        if filename=='comparisons.csv':
            labels={'QUALIFIED_COMPUTATIONAL_COMPARISON':('合格计算比较','Qualified computational comparison'),
                    'QUALIFIED_INDEPENDENT_COMPUTATIONAL_COMPARISON':('独立探索性计算比较','Independent exploratory computational comparison')}
            translated=[[*r[:-1],labels.get(r[-1],(r[-1],r[-1]))[locale=='en']] for r in rows]
        display_tables.append((head,translated))
        buf=io.StringIO(newline='')
        writer=csv.writer(buf)
        parts.append('<table><thead>')
        for i,row in enumerate([head,*rows]):
            tag='td' if i else 'th'
            display=translated[i-1] if i else head
            parts.append('<tr>'+''.join(f'<{tag}>'+html.escape('' if v is None else str(v))+f'</{tag}>' for v in display)+'</tr>')
            if i==0:parts.append('</thead><tbody>')
            if i:writer.writerow([("'"+v if isinstance(v,str) and v.startswith(('=','+','-','@','\t','\r')) else v) for v in row])
            else:writer.writerow(csv_headers[filename])
        parts.append('</tbody></table>')
        files[filename]=buf.getvalue().encode('utf-8-sig')
    files['report.html']=(''.join(parts)+f'<p>{t[12]} {sid}</p></html>').encode()
    files['report.pdf']=report_pdf(t[0],t[10],display_tables,locale,sid)
    manifest={'schema':'PortfolioExport.v1','source_snapshot_sha256':sid,'locale':locale,
              'files':{k:hashlib.sha256(v).hexdigest() for k,v in sorted(files.items())}}
    files['manifest.json']=canonical_json(manifest).encode()
    out=io.BytesIO()
    with ZipFile(out,'w') as z:
        for name,data in sorted(files.items()):
            z.writestr(ZipInfo(name),data,compress_type=ZIP_DEFLATED)
    return out.getvalue()


def create_reports_router(db,mutate):
    router=APIRouter(prefix='/api/v1/researches/{research_id}')
    from .study_stage_reports import router as study_stage_router
    router.include_router(study_stage_router(db,mutate))

    @router.post('/optimization-portfolios/{pid}/reports')
    async def freeze(research_id:UUID,pid:UUID,body:Strict,request:Request):
        return await mutate(request,lambda c:freeze_report(c,research_id,pid))

    @router.get('/optimization-portfolios/{pid}/reports')
    def list_saved(research_id:UUID,pid:UUID):
        with db.transaction() as conn:
            _get(conn,research_id,pid)
            rows=conn.execute("""SELECT snapshot_id,created_at FROM portfolio_reports WHERE research_id=%s
                AND portfolio_id=%s ORDER BY created_at DESC,snapshot_id""",(research_id,pid)).fetchall()
            return {'items':rows}

    @router.get('/portfolio-reports/{sid}/{locale}.zip')
    def download(research_id:UUID,sid:str,locale:Literal['zh','en']):
        with db.transaction() as conn:
            row=conn.execute('SELECT payload FROM portfolio_reports WHERE research_id=%s AND snapshot_id=%s',(research_id,sid)).fetchone()
        if not row:raise HTTPException(404,'PORTFOLIO_REPORT_NOT_FOUND')
        if digest(row['payload'])!=sid:raise HTTPException(409,'PORTFOLIO_REPORT_HASH_MISMATCH')
        return Response(render(row['payload'],locale),media_type='application/zip',
                        headers={'Content-Disposition':f'attachment; filename="portfolio-{sid[:16]}-{locale}.zip"'})
    return router
