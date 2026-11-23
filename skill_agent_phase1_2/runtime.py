"""Fail-closed, local-only JSON adapter runner. No subprocess/network backend."""
import argparse
import hashlib
import json
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from . import adapters
from .source_loader import digest
from .run_paths import (DEFAULT_CONTEXT, guarded, atomic_json, add_context_arguments,
                        context_from_arguments)

BASE=Path(__file__).resolve().parent
RUNS=DEFAULT_CONTEXT.area('runs')
OPS={'identity':adapters.identity,'contacts':adapters.contacts,'admet':adapters.admet,
     'evidence':adapters.evidence,'d2-replay':adapters.d2_replay}

class SkillError(ValueError):
    pass

def validate(value,schema,path='$'):
    """The complete subset used by bundled schemas; unknown keywords fail closed."""
    known={'$schema','type','properties','required','additionalProperties','items','enum','const',
           'minimum','maximum','minLength','pattern','minItems','maxItems'}
    if set(schema)-known:raise SkillError('UNSUPPORTED_SCHEMA_KEYWORD')
    if 'const' in schema and value!=schema['const']:raise SkillError(path+': CONST')
    if 'enum' in schema and value not in schema['enum']:raise SkillError(path+': ENUM')
    t=schema.get('type')
    ok={'object':isinstance(value,dict),'array':isinstance(value,list),'string':isinstance(value,str),
        'integer':type(value) is int,'number':type(value) in (int,float)}
    if t and not ok.get(t,False):raise SkillError(path+': TYPE '+t)
    if type(value) in (int,float):
        if not math.isfinite(value):raise SkillError(path+': NONFINITE')
        if 'minimum' in schema and value<schema['minimum']:raise SkillError(path+': MINIMUM')
        if 'maximum' in schema and value>schema['maximum']:raise SkillError(path+': MAXIMUM')
    if isinstance(value,str):
        if len(value)<schema.get('minLength',0):raise SkillError(path+': EMPTY')
        if 'pattern' in schema and not re.search(schema['pattern'],value):raise SkillError(path+': PATTERN')
    if isinstance(value,list):
        if not schema.get('minItems',0)<=len(value)<=schema.get('maxItems',float('inf')):raise SkillError(path+': ARRAY_SIZE')
        for i,x in enumerate(value):validate(x,schema.get('items',{}),path+f'[{i}]')
    if isinstance(value,dict):
        if not set(schema.get('required',[]))<=value.keys():raise SkillError(path+': MISSING_FIELD')
        props=schema.get('properties',{})
        if schema.get('additionalProperties') is False and set(value)-props.keys():raise SkillError(path+': UNKNOWN_FIELD')
        for k,x in value.items():
            if k in props:validate(x,props[k],path+'.'+k)

def dispatch(request):
    try:
        op=request.get('operation') if isinstance(request,dict) else None
        if op not in OPS:raise SkillError('OPERATION_NOT_ALLOWED')
        schema_path=BASE/'schemas'/f'{op}.input.schema.json'
        validate(request,json.loads(schema_path.read_text()))
        if op!='d2-replay' and request['evidence_scope']!='ISOLATED_FIXTURE':
            raise SkillError('PHASE1_2_FIXTURE_COMPUTATION_ONLY')
        used=[]
        result=OPS[op](request['payload'],used)
        validate(result,json.loads((BASE/'schemas'/f'{op}.result.schema.json').read_text()))
        for x in used:
            p=Path(x.get('absolute_path',x['path']))
            if digest(p)!=x['sha256']:raise SkillError('SOURCE_CHANGED_DURING_READ')
        provenance={'evidence_scope':request['evidence_scope'],'source_functions':used,
            'request_sha256':hashlib.sha256(json.dumps(request,sort_keys=True,ensure_ascii=False).encode()).hexdigest(),
            'schema_sha256':digest(schema_path),'python':sys.version,'executable':sys.executable,
            'execution_backend':'LOCAL_WINDOWS','remote_connected':False,'gpu_jobs':0,
            'adapter_hashes':{x.name:digest(x) for x in BASE.glob('*.py')},
            'timestamp_utc':datetime.now(timezone.utc).isoformat()}
        out={'schema_version':'1.0','status':'LOCAL_COMPLETED','operation':op,
             'evidence_scope':request['evidence_scope'],'result':result,'provenance':provenance}
        validate(out,json.loads((BASE/'schemas/output.schema.json').read_text()))
        return out
    except SkillError:raise
    except Exception as e:raise SkillError(type(e).__name__+': '+str(e)) from e

def write_json(path,value):
    guarded(path)
    with path.open('x',encoding='utf-8') as f:json.dump(value,f,ensure_ascii=False,indent=2,allow_nan=False)

def execute(request,run_id,*,context=None):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}',run_id):raise SkillError('INVALID_RUN_ID')
    context=context or DEFAULT_CONTEXT
    binding=context.bind()
    if (BASE/'runs'/run_id).exists():raise SkillError('LEGACY_OUTPUT_CONFLICT_USE_NEW_RUN_ID')
    root=context.area('runs');root.mkdir(parents=True,exist_ok=True)
    path=context.path('runs',run_id)
    try:path.mkdir()
    except FileExistsError:raise SkillError('RUN_ALREADY_EXISTS_NO_OVERWRITE')
    try:
        write_json(path/'run_binding.json',binding)
        atomic_json(path/'state.json',{'status':'RUNNING'})
        write_json(path/'request.json',request)
        out=dispatch(request)
        write_json(path/'result.json',out)
        write_json(path/'provenance.json',out['provenance'])
        if request['operation']=='evidence':
            with (path/'report.md').open('x',encoding='utf-8') as f:
                f.write('# Isolated evidence-rule fixture report\n\nNOT SCIENTIFIC RESULTS. No ranking. No experimental validation.\n\n')
                f.write('```json\n'+json.dumps(out['result'],ensure_ascii=False,indent=2)+'\n```\n')
        context.verify_binding(binding)
        hashes={p.name:digest(p) for p in path.iterdir() if p.is_file() and p.name!='state.json'}
        event=dict(sequence=1,previous_hash=None,state='OUTPUTS_VALIDATED',evidence_scope=request['evidence_scope'],scientific_authority=False,artifacts=hashes)
        event['event_hash']=hashlib.sha256(json.dumps(event,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        with (path/'events.jsonl').open('x',encoding='utf8') as f:f.write(json.dumps(event,ensure_ascii=False)+'\n')
        hashes['events.jsonl']=digest(path/'events.jsonl')
        write_json(path/'output_hashes.json',hashes)
        atomic_json(path/'state.json',{'status':'LOCAL_COMPLETED','output_hashes_sha256':digest(path/'output_hashes.json')})
        return path
    except BaseException as e:
        failure={'state':'FAILED_PAUSED' if isinstance(e,Exception) else 'INTERRUPTED_PAUSED','error':str(e) or type(e).__name__,'auto_retry':False}
        write_json(path/'failure.json',failure)
        atomic_json(path/'state.json',{'status':failure['state'],'error':failure['error']})
        raise

def main(expected_operation=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--request',required=True);p.add_argument('--run-id',required=True)
    add_context_arguments(p,standalone=True)
    a=p.parse_args()
    try:
        source=adapters.local_file(a.request)
        q=json.loads(source.read_text(encoding='utf-8-sig'))
        if expected_operation and q.get('operation')!=expected_operation:raise SkillError('SKILL_OPERATION_MISMATCH')
        print(str(execute(q,a.run_id,context=context_from_arguments(a))));return 0
    except Exception as e:
        print('STOP: '+str(e),file=sys.stderr);return 2

if __name__=='__main__':raise SystemExit(main())
