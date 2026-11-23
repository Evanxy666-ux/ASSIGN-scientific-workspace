"""Frozen study progress with exact run, input and evidence references."""
import csv
import hashlib
import html
import io
from typing import Literal
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from fastapi import APIRouter, HTTPException, Request, Response

from .db import json_value, serializable
from .external_handoffs import Strict
from .research_task_views import workflow
from ..scientific.contracts import canonical_json, digest


STAGE_NAMES = {
    'study_created': ('研究创建','Study creation'), 'molecular_input': ('分子输入','Molecular input'),
    'identity_qc': ('身份核验','Identity QC'), 'target_preflight': ('靶点预检','Target preflight'),
    'literature': ('文献与参考物','Literature and references'), 'on_target': ('主靶预测','On-target predictions'),
    'contact_analysis': ('接触分析','Contact analysis'), 'candidate_screening': ('候选筛选','Candidate screening'),
    'target_fishing': ('靶点探索交接','Target fishing handoff'), 'off_target': ('脱靶及通路','Off-target and pathways'),
    'prioritization': ('母体优选','Parent selection'), 'optimization': ('分子优化','Optimization'),
    'derivative_evaluation': ('衍生物再评价','Derivative evaluation'), 'reports': ('报告与证据','Reports and evidence')}

STATES = {'COMPLETE': ('已完成','Completed'),'NOT_STARTED': ('尚未开始','Not started'),
          'IN_PROGRESS': ('进行中','In progress'),'HOLD': ('需要处理','Action required'),
          'WAITING_INPUT': ('等待输入','Waiting for input'),'PARTIAL': ('部分完成','Partially complete'),
          'WAITING_EXTERNAL': ('等待外部结果','Awaiting external result'),
          'RECONCILING': ('正在核对执行状态','Reconciling execution'),
          'PAUSED': ('已暂停','Paused'), 'CANCELLED': ('已取消','Cancelled'),
          'WAITING_APPROVAL': ('等待批准','Awaiting approval')}


def freeze(db, conn, rid):
    # One MVCC snapshot across stages, runs and newly-arriving artifacts.
    with db.transaction() as reader:
        reader.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        progress = workflow(reader,rid)
        research = reader.execute('SELECT id,name,target_accession FROM researches WHERE id=%s',(rid,)).fetchone()
        runs = reader.execute('SELECT id,recipe,status,evidence_scope FROM runs WHERE research_id=%s ORDER BY id',(rid,)).fetchall()
        inputs = reader.execute('SELECT id,kind,status,content_sha256 FROM input_batches WHERE research_id=%s ORDER BY id',(rid,)).fetchall()
        artifacts = reader.execute("""SELECT a.id,a.run_id,a.kind,a.sha256,a.size_bytes FROM artifacts a
            JOIN runs r ON r.id=a.run_id WHERE r.research_id=%s AND a.kind IN
            ('SCIENTIFIC_NODE_RESULT','PROSPECTIVE_EVIDENCE_PACKAGE','SCIENTIFIC_COMPARISON_RESULT','EVIDENCE')
            ORDER BY a.run_id,a.id""",(rid,)).fetchall()
    snapshot = serializable({'schema':'StudyStageReport.v1','research':research,
        'scope':'STUDY_PROGRESS_AT_CAPTURE','workflow':progress,'runs':runs,'inputs':inputs,'artifacts':artifacts})
    sid = digest(snapshot)
    row = conn.execute("""INSERT INTO study_stage_reports(research_id,snapshot_id,payload) VALUES(%s,%s,%s)
        ON CONFLICT DO NOTHING RETURNING created_at""",(rid,sid,json_value(snapshot))).fetchone()
    if not row:
        row = conn.execute('SELECT created_at FROM study_stage_reports WHERE research_id=%s AND snapshot_id=%s',
                           (rid,sid)).fetchone()
    return {'snapshot_id':sid,'created_at':row['created_at']}


def render(snapshot,sid,locale):
    from .portfolio_reports import report_pdf
    en = locale=='en'
    title = ('研究阶段报告','Study progress report')[en]+' · '+snapshot['research']['name']
    note = ('本报告冻结生成时的研究进度。分母空白表示研究范围尚未确定。预测结果和正式比较分别按登记证据核验。',
            'This snapshot records study progress at capture. A blank denominator means the scope is undetermined. Predictions and formal comparisons retain their own evidence requirements.')[en]
    head = (['研究阶段','状态','已登记或完成','分母'],['Stage','Status','Registered or complete','Denominator'])[en]
    rows = []
    data = io.StringIO(newline='')
    writer = csv.writer(data)
    writer.writerow(['stage','state','completed','total'])
    for stage in snapshot['workflow']['stages']:
        key,state = stage['key'],stage['state']
        rows.append([STAGE_NAMES[key][en],STATES.get(state,('请查看阶段详情','See stage details'))[en],
                     stage['completed'],stage['total'] if stage['total'] is not None else ''])
        writer.writerow([key,state,stage['completed'],stage['total']])
    table = ''.join('<tr>'+''.join('<td>'+html.escape(str(v))+'</td>' for v in row)+'</tr>' for row in [head,*rows])
    outputs = {'snapshot.json':canonical_json(snapshot).encode(),'stages.csv':data.getvalue().encode('utf-8-sig'),
        'report.html':(f'<!doctype html><html lang="{locale}"><meta charset="utf-8"><title>{html.escape(title)}</title>'
                       f'<h1>{html.escape(title)}</h1><p>{note}</p><table>{table}</table><p>{sid}</p></html>').encode(),
        'report.pdf':report_pdf(title,note,[(head,rows)],locale,sid)}
    outputs['manifest.json'] = canonical_json({'snapshot_id':sid,'locale':locale,
         'files':{name:hashlib.sha256(content).hexdigest() for name,content in outputs.items()}}).encode()
    buffer = io.BytesIO()
    with ZipFile(buffer,'w') as archive:
        for name,content in sorted(outputs.items()):
            archive.writestr(ZipInfo(name),content,compress_type=ZIP_DEFLATED)
    return buffer.getvalue()


def router(db,mutate):
    reports = APIRouter()

    @reports.post('/stage-reports')
    async def create(research_id:UUID,body:Strict,request:Request):
        return await mutate(request,lambda c:freeze(db,c,research_id),offload=True)

    @reports.get('/stage-reports')
    def list_reports(research_id:UUID):
        with db.transaction() as conn:
            return {'items':conn.execute("""SELECT snapshot_id,created_at FROM study_stage_reports
                WHERE research_id=%s ORDER BY created_at DESC,snapshot_id""",(research_id,)).fetchall()}

    @reports.get('/stage-reports/{sid}/{locale}.zip')
    def download(research_id:UUID,sid:str,locale:Literal['zh','en']):
        with db.transaction() as conn:
            row=conn.execute('SELECT payload FROM study_stage_reports WHERE research_id=%s AND snapshot_id=%s',
                             (research_id,sid)).fetchone()
        if not row:
            raise HTTPException(404,'STUDY_STAGE_SNAPSHOT_NOT_FOUND')
        if digest(row['payload'])!=sid:
            raise HTTPException(409,'STUDY_STAGE_SNAPSHOT_HASH_DRIFT')
        return Response(render(row['payload'],sid,locale),media_type='application/zip',
            headers={'Content-Disposition':f'attachment; filename="study-progress-{sid[:16]}-{locale}.zip"'})
    return reports
