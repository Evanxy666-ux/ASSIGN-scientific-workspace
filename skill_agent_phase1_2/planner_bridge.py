"""Interactive host-LLM bridge to existing AgentTools; never chooses a next action.

One explicit tool request per invocation. The actual Codex host selects requests;
the executor constrains scientific order. This is NOT a standalone model client.
No shell/code/network arguments or automatic retries are implemented here.
"""
import argparse
import json
import os
import re
import time
from datetime import datetime, timezone
from .agent_api import AgentTools
from .executor import BASE, canonical_hash, read_json, require
from .runtime import write_json
from .adapters import local_file
from .source_loader import digest
from .run_paths import DEFAULT_CONTEXT, storage_lock, guarded, add_context_arguments, context_from_arguments

TOOLS = {name: {} for name in ['inspect_task','list_available_skills','create_plan',
                              'validate_evidence','generate_report']}
TOOLS.update(execute_authorized_local_step={'node':'node'}, observe_result={'node':'node'},
             request_human_review={'reason':'text'})
NODES = ['identity','d2-replay','contacts','admet','evidence','report']
ROOT = DEFAULT_CONTEXT.area('agent_sessions')

def tool_schemas():
    return [dict(name=name, input_schema=dict(type='object',additionalProperties=False,
        required=list(args),properties={k:dict(type='string',**({'enum':NODES} if t=='node' else {'minLength':1}))
                                      for k,t in args.items()})) for name,args in TOOLS.items()]

class HostSession:
    def __init__(self, config, *, context=None):
        require(set(config)=={'session_id','task','user_objective','planner_owner','decision_origin',
                            'host_thread_id','model_identifier','granted_scope'},'SESSION_SCHEMA')
        require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,99}',config['session_id']), 'SESSION_ID')
        require(config['planner_owner']=='Codex'==config['task']['planner_owner'],'PLANNER_OWNER_MISMATCH')
        require(config['decision_origin'] in ['CODEX_HOST_INTERACTIVE','ENGINEERING_TEST_NOT_LLM'],'ORIGIN')
        require(config['granted_scope'] in ['LOCAL_ONLY_NO_PREDICTION','NONE'],'AUTHORIZATION_SCOPE')
        self.context=context or DEFAULT_CONTEXT
        require(not (BASE/'agent_sessions'/config['session_id']).exists(),'LEGACY_SESSION_CONFLICT_USE_NEW_SESSION_ID')
        self.config=config;self.root=self.context.path('agent_sessions',config['session_id'])
        self.api=AgentTools(config['task'],'Codex',context=self.context)
        binding=self.context.bind()
        with storage_lock(self.root,'planner.lock',ValueError,'PLANNER_BUSY'):
            if (self.root/'session.json').exists():
                require(read_json(self.root/'session.json')==config,'SESSION_CONFIG_CONFLICT')
                self.context.verify_binding(read_json(self.root/'run_binding.json'))
            else:
                require(all(p.name=='planner.lock' for p in self.root.iterdir()),'SESSION_DIRECTORY_CONFLICT')
                (self.root/'calls').mkdir()
                write_json(self.root/'session.json',config)
                write_json(self.root/'run_binding.json',binding)
                self._event('TASK_CREATED',authority='USER_APPROVED_LOCAL_PHASE4_SCOPE',state='PLANNING')

    def events(self):
        p=guarded(self.root/'agent_events.jsonl')
        history=[json.loads(s) for s in p.read_text(encoding='utf8').splitlines()] if p.exists() else []
        prior=None
        for i,e in enumerate(history,1):
            v=dict(e);h=v.pop('event_hash',None)
            require(h==canonical_hash(v) and v.get('previous_hash')==prior and v.get('sequence')==i,'AGENT_LEDGER_DRIFT')
            prior=h
        return history

    def _event(self,event,**fields):
        rows=self.events()
        e=dict(sequence=len(rows)+1,time_utc=datetime.now(timezone.utc).isoformat(),event=event,
               decision_origin=self.config['decision_origin'],host_thread_id=self.config['host_thread_id'],
               previous_hash=rows[-1]['event_hash'] if rows else None,**fields)
        e['event_hash']=canonical_hash(e)
        with guarded(self.root/'agent_events.jsonl').open('a',encoding='utf8') as f:f.write(json.dumps(e,ensure_ascii=False)+'\n')

    def call(self, request):
        require(set(request)=={'request_id','tool','arguments','decision'},'REQUEST_SCHEMA')
        require(isinstance(request['decision'],str) and 0<len(request['decision'])<=1000,'BRIEF_DECISION_REQUIRED')
        require(re.fullmatch(r'[A-Za-z0-9_-]{1,80}',request['request_id']),'REQUEST_ID')
        with storage_lock(self.root,'planner.lock',ValueError,'PLANNER_BUSY'):
            self.context.verify_binding(read_json(self.root/'run_binding.json'))
            require(read_json(self.root/'session.json')==self.config,'SESSION_CONFIG_DRIFT')
            rows=self.events();key=request['request_id'];reqhash=canonical_hash(request)
            old=[e for e in rows if e.get('request_id')==key]
            if old:
                require(old[0]['request_hash']==reqhash,'REQUEST_ID_CONFLICT')
                done=[e for e in old if e['event']=='OBSERVATION_RECEIVED']
                require(len(done)==1,'INCOMPLETE_TOOL_CALL_REQUIRES_REVIEW')
                p=self.root/'calls'/(key+'.json')
                require(p.is_file() and digest(p)==done[0]['response_sha256'],'OBSERVATION_HASH_DRIFT')
                return read_json(p)
            self._event('TOOL_SELECTED',request_id=key,request_hash=reqhash,request=request,
                        selection_by='HOST_LLM' if self.config['decision_origin']=='CODEX_HOST_INTERACTIVE' else 'TEST_CODE')
            start=time.monotonic();tool=request['tool'];args=request['arguments']
            try:
                require(tool in TOOLS,'TOOL_NOT_ALLOWED')
                require(isinstance(args,dict) and set(args)==set(TOOLS[tool]),'TOOL_ARGUMENT_SCHEMA')
                for k,t in TOOLS[tool].items():
                    require(isinstance(args[k],str) and 0<len(args[k])<=1000,'ARGUMENT_TYPE')
                    if t=='node':require(args[k] in NODES,'UNKNOWN_NODE')
                if tool=='execute_authorized_local_step':
                    require(self.config['granted_scope']=='LOCAL_ONLY_NO_PREDICTION','COMPUTE_AUTHORIZATION_MISSING')
                    # A failed host call cannot be silently retried, even if executor was not initialized.
                    require(not any(e['event']=='FAILED_PAUSED' for e in rows),'AGENT_PAUSED_NO_AUTO_RESUME')
                    started={e['request_id'] for e in rows if e['event']=='TOOL_SELECTED'}
                    finished={e['request_id'] for e in rows if e['event']=='OBSERVATION_RECEIVED'}
                    require(started==finished,'INCOMPLETE_TOOL_CALL_REQUIRES_REVIEW')
                result=self.api.call(tool,args)
                response=dict(ok=True,result=result)
                self._event('TOOL_EXECUTED',request_id=key,request_hash=reqhash,tool=tool,
                            execution_by='DETERMINISTIC_EXECUTOR_AND_BOUND_SCIENTIFIC_FUNCTIONS',elapsed_seconds=time.monotonic()-start)
                if tool=='request_human_review':self._event('WAITING_HUMAN_REVIEW',reason=args['reason'])
            except BaseException as e:
                response=dict(ok=False,error=str(e),auto_retry=False)
                self._event('FAILED_PAUSED',request_id=key,request_hash=reqhash,error=str(e),elapsed_seconds=time.monotonic()-start)
                if not isinstance(e,Exception):raise
            response['executor_state']=self.api.executor.inspect()
            response['task_id']=self.config['task']['task_id']
            p=self.root/'calls'/(key+'.json');write_json(p,response)
            self._event('OBSERVATION_RECEIVED',request_id=key,request_hash=reqhash,response_sha256=digest(p),
                        response_path=str(p),ok=response['ok'],state=response['executor_state']['status'])
            return response

def compact(response):
    """Display bounded observations; full response bytes remain hashed on disk."""
    r=dict(response);v=r.get('result')
    if isinstance(v,dict) and 'result' in v and 'node' in v:
        data=v['result'];records=data.get('records',[])
        r['result']=dict(node=v['node'],scope=v['evidence_scope'],operation_class=v['operation_class'],
            record_count=len(records),dependencies=v['dependencies'],
            summary={k:data[k] for k in ['selected_ids','frozen_comparison','scope'] if k in data})
        if v['node']=='d2-replay':r['result']['summary'].update({k:data['snapshot'][k] for k in ['rows','evidence_tiers']})
        if v['node']=='contacts':r['result']['summary'].update(raw_union_incomplete=sum(x.get('raw_contact_union_coverage')=='INCOMPLETE' for x in records),consensus_complete=sum(x.get('consensus_union_coverage')=='COMPLETE' for x in records))
    if isinstance(v,str):r['result']={'text_preview':v[:600],'full_text_saved_in_call_artifact':True}
    if isinstance(v,list) and v and isinstance(v[0],dict) and 'metadata' in v:
        r['result']=[{'operation':x['operation'],'metadata':x['metadata']} for x in v]
    return r

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--session',required=True);p.add_argument('--tool',required=True)
    p.add_argument('--request-id',required=True);p.add_argument('--decision',required=True)
    p.add_argument('--node');p.add_argument('--reason')
    add_context_arguments(p)
    a=p.parse_args();config=read_json(local_file(a.session))
    args={k:v for k,v in [('node',a.node),('reason',a.reason)] if v is not None}
    r=HostSession(config,context=context_from_arguments(a)).call(dict(request_id=a.request_id,tool=a.tool,arguments=args,decision=a.decision))
    print(json.dumps(compact(r),ensure_ascii=False));return 0 if r['ok'] else 2

if __name__=='__main__':raise SystemExit(main())
