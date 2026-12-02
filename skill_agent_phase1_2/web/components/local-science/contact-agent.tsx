'use client';
import {useEffect,useRef,useState} from 'react';
import {get,post,explain} from './api-client';

type Measurement={intersection_size:number;union_size:number;common_decidable:number;jaccard:number|null;reason?:string};
type Accounting={state:string;input_tokens:number|null;output_tokens:number|null;conservative_micro_cny:number};
type Decision={id:string;action:string;reason?:string;finding?:string;limit?:string;invocation_id:string;source:string};
type Run={id:string;study:string;case_id:string;status:string;phase:string;checkpoint:number;objective:string;reason?:string;
  sources:{name:string;href:string}[];decisions:Decision[];requests:{ordinal:number;error?:string;invocation_id:string;offered:string[];accounting:Accounting}[];
  observation:{scientific_state:string;task_id?:string;operation_id?:string;threshold_4?:Measurement};conclusion?:Decision};
type Index={question:string|null;cases:string[];runs:Run[];provider_ready:boolean};
const inflight=['READY','RUNNING'];
const states:Record<string,string>={READY:'已排队',RUNNING:'正在研判',WAITING_SESSION:'等待本机会话',AWAIT_HUMAN:'等待人工决定',
  COMPLETE:'已完成',STOPPED:'已停止',RECONCILE:'等待状态对账',BLOCKED:'执行受限'};
const cases:Record<string,string>={B1:'已保存比较',B2:'有限本地执行',B3:'只读数据'};
const actions:Record<string,string>={READ_SCOPED_EVIDENCE:'读取本研究科研证据',READ_EXISTING_COMPARISON:'打开已有比较',
  REQUEST_ONE_NATIVE_DISTANCE:'申请本地 Native 距离分析',RECONCILE_EXISTING_OPERATION:'核对原任务',
  REPORT:'报告实际比较结果',ASK_RESEARCHER:'交请研究人员处理',STOP:'停止研判'};

export default function ContactAgent({study,en}:{study:string;en:boolean}){
  const base='/researches/'+encodeURIComponent(study)+'/cpu/contact-agent';
  const [index,setIndex]=useState<Index|null>(null),[run,setRun]=useState<Run|null>(null);
  const [caseId,setCase]=useState('B1'),[question,setQuestion]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  const generation=useRef(0),selected=useRef(''),selectedCase=useRef('B1'),active=useRef(false),key=useRef({signature:'',value:''}),secret=useRef<HTMLInputElement>(null);
  const t=(a:string,b:string)=>en?b:a;
  function selectContext(id:string,nextCase:string){
    selected.current=id;selectedCase.current=nextCase;setCase(nextCase);setRun(null);setError('');
    const url=new URL(location.href);
    if(id)url.searchParams.set('agentRun',id);else url.searchParams.delete('agentRun');
    url.searchParams.set('agentCase',nextCase);
    history.replaceState(history.state,'',url);
  }
  function current(id:string,rev:number){return rev===generation.current&&selected.current===id;}
  function apply(s:Run,rev:number){
    if(!current(s.id,rev)||s.study!==study||s.case_id!==selectedCase.current)return;
    setRun(s);setIndex(i=>i&&({...i,runs:[s,...i.runs.filter(r=>r.id!==s.id)]}));
  }
  function showHistory(row:Run,rev:number){
    if(row.study!==study)return;
    selectContext(row.id,row.case_id);
    void get<Run>(base+'/runs/'+row.id).then(s=>apply(s,rev)).catch(e=>{
      if(current(row.id,rev))setError(explain(e,en));
    });
  }
  useEffect(()=>{const rev=++generation.current;selected.current='';setRun(null);setIndex(null);setError('');
    void get<Index>(base).then(i=>{
      if(generation.current!==rev)return;
      setIndex(i);setQuestion(i.question||'');
      const query=new URL(location.href).searchParams,candidate=query.get('agentCase')||'',wanted=query.get('agentRun');
      const explicitCase=i.cases.includes(candidate)?candidate:'';
      const first=wanted?i.runs.find(r=>r.id===wanted):explicitCase?undefined:i.runs[0];
      if(first&&first.study===study&&i.cases.includes(first.case_id)){showHistory(first,rev);return;}
      if(i.cases.length)selectContext('',explicitCase||i.cases[0]);
      if(wanted)setError(t('当前研究没有该研判。','This run is not in this study.'));
    }).catch(e=>{if(generation.current===rev)setError(explain(e,en));});
    return ()=>{generation.current++;selected.current='';};
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[study]);
  useEffect(()=>{if(!run||!inflight.includes(run.status))return;const rev=generation.current;const timer=setInterval(()=>{
    void get<Run>(base+'/runs/'+run.id).then(s=>apply(s,rev)).catch(e=>{if(current(run.id,rev))setError(explain(e,en));});
  },1600);return ()=>clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[study,run?.id,run?.status]);
  async function handle(action:()=>Promise<void>){if(active.current)return;active.current=true;setBusy(true);setError('');const rev=generation.current;
    try{await action();}catch(e){if(generation.current===rev)setError(explain(e,en));}finally{setBusy(false);active.current=false;}}
  async function start(){await handle(async()=>{const rev=generation.current;const submittedCase=selectedCase.current;
    if(submittedCase!==caseId||!index?.cases.includes(submittedCase))return;
    const sig=study+'|'+submittedCase+'|'+question;
    if(key.current.signature!==sig)key.current={signature:sig,value:crypto.randomUUID()};
    const s=await post<Run>(base+'/runs',{case_id:submittedCase,objective:question},key.current.value);
    if(rev!==generation.current||s.study!==study||s.case_id!==submittedCase||selectedCase.current!==submittedCase)return;
    selectContext(s.id,submittedCase);apply(s,rev);});}
  const m=run?.observation.threshold_4;
  return <div className="research-agent">
    {error&&<p role="alert">{error}</p>}
    {!index?<p>{t('读取研究作用域…','Loading study…')}</p>:!index.cases.length?<p>{t('当前研究未配置该方法。','This method is not available for this study.')}</p>:<>
      <section className="panel"><h3>{t('受体接触比较','Receptor contacts')}</h3>
        <p>89380218 · Seed 17 / 9J0B · UPG</p>
        <label htmlFor="contact-case">{t('研究数据与权限','Study data and permission')}</label>
        <select id="contact-case" value={caseId} disabled={busy} onChange={e=>selectContext('',e.target.value)}>{index.cases.map(c=><option key={c} value={c}>{c} · {cases[c]}</option>)}</select>
        <label htmlFor="contact-question">{t('科研问题','Research question')}</label>
        <textarea id="contact-question" value={question} onChange={e=>setQuestion(e.target.value)} maxLength={300}/>
        {!index.provider_ready&&<div><label htmlFor="contact-provider">{t('DeepSeek 本机会话凭据','DeepSeek session credential')}</label>
          <input id="contact-provider" ref={secret} type="password" autoComplete="off"/>
          <button disabled={busy} onClick={()=>void handle(async()=>{const rev=generation.current;const input=secret.current;if(!input)return;
            const value=input.value;input.value='';await post('/providers/deepseek/configure',{key:value},crypto.randomUUID());
            const updated=await get<Index>(base);if(generation.current===rev)setIndex(updated);})}>{t('配置本机会话','Configure session')}</button></div>}
        <button disabled={busy||!index.provider_ready||question!==index.question} onClick={()=>void start()}>{t('确认目标并开始','Confirm and start')}</button>
      </section>
      {index.runs.length>0&&<section className="panel"><label htmlFor="contact-history">{t('已保存的研究问题','Saved research questions')}</label>
        <select id="contact-history" value={selected.current} disabled={busy} onChange={e=>{
          const row=index.runs.find(r=>r.id===e.target.value);if(row)showHistory(row,generation.current);
        }}><option value="">—</option>
          {index.runs.map(s=><option key={s.id} value={s.id}>{s.case_id} · {states[s.status]||s.status} · {s.id.slice(0,8)}</option>)}</select></section>}
      {run&&<section className="panel ra-reading"><h3>{run.case_id} · {states[run.status]||run.status}</h3>
        <p>{run.objective}</p><p>{run.observation.scientific_state}{run.reason?' · '+run.reason:''}</p>
        {run.observation.task_id&&<p>{t('科研任务','Scientific task')} · {run.observation.task_id}</p>}
        {m&&<table><thead><tr><th>{t('共同可判定','Comparable residues')}</th><th>∩ / ∪</th><th>Jaccard</th></tr></thead><tbody>
          <tr><td>{m.common_decidable}</td><td>{m.intersection_size} / {m.union_size}</td><td>{m.jaccard===null?t('未定义','Undefined'):m.jaccard.toFixed(4)}</td></tr></tbody></table>}
        {run.conclusion&&<><p>{run.conclusion.finding||run.conclusion.reason}</p>{run.conclusion.limit&&<p>{run.conclusion.limit}</p>}</>}
        <ol>{run.decisions.map(d=><li key={d.id}><strong>{actions[d.action]||d.action}</strong> {d.reason||d.finding}</li>)}</ol>
        {run.requests.length>0&&<details><summary>{t('模型调用与费用','Model calls and cost')} · {run.requests.length}</summary><ul>
          {run.requests.map(r=><li key={r.invocation_id}>{r.ordinal} · {r.accounting.state==='ACCOUNTED_UPPER'
            ?t('供应商未返回用量，按预留上界计入','Usage unavailable, reserved upper bound used')
            :t('已核验输入/输出 Token','Verified input/output tokens')+' '+r.accounting.input_tokens+' / '+r.accounting.output_tokens}
            {' · ¥'+(r.accounting.conservative_micro_cny/1e6).toFixed(6)}</li>)}</ul></details>}
        {run.sources.map(s=><p key={s.href}><a className="ra-source" href={s.href} target="_blank" rel="noreferrer">{s.name}</a></p>)}
        {run.status==='WAITING_SESSION'||inflight.includes(run.status)?<button disabled={busy||!index.provider_ready} onClick={()=>void handle(async()=>{
          const rev=generation.current;apply(await post<Run>(base+'/runs/'+run.id+'/resume',{},crypto.randomUUID()),rev);})}>{t('续接同一研判','Resume this run')}</button>:null}
      </section>}
    </>}
  </div>;
}
