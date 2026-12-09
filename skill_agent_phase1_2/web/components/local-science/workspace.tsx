'use client';

import {useRouter} from 'next/navigation';
import Link from 'next/link';
import {useCallback, useEffect, useRef, useState} from 'react';
import type {FormEvent,ReactNode} from 'react';
import {ApiError, cached, explain, get, post} from './api-client';
import {Navigation,contextEvent,currentContext,destination,label,scopedDate} from './navigation';
import type {View} from './navigation';
import {StudyPipeline} from './study-pipeline';
import {StudyDirectory,recordVisit} from './study-directory';
import {Activity} from './activity';
import ScienceWorkspace from './science-workspace';
import UnifiedAssistant from './unified-assistant';
import {CloudServerPanel} from './cloud-server-panel';

type Study = {id:string; name:string; display_name?:string; target_accession:string; created_at?:string;species?:string;target_name?:string;objective?:string;archived?:boolean;study_purpose?:'QA_DEMO'|'RESEARCH'|'UNCLASSIFIED';accepted_derivative_count?:number};
type Capability = {id:string; status:string; version?:string|null; reason?:string|null; verified?:boolean};
const names:Record<string,[string,string]> = {
  unified_assistant:['统一研究助手','Unified research assistant'],
  m23_project:['研究进度与登记恢复','Study progress and registration recovery'],m23b_contact:['受控接触分析','Controlled contact analysis'],
  rdkit:['分子身份与性质','Molecular identity and properties'],
  plip:['PLIP 接触分析','PLIP contact analysis'], admet:['ADMET 预测','ADMET prediction'],
  admet_read:['读取已有 ADMET 结果','Read existing ADMET results'], ai:['模型辅助研判','Model-assisted assessment'], syncraft:['SynCraft 化学编辑','SynCraft chemical editing'],
  target_fishing_local:['靶点反钓本地交接','Local target-fishing handoff'], external_data:['外部数据服务','External data providers'],
  remote_gpu:['远端 GPU','Remote GPU'], local_gpu:['本地 GPU','Local GPU']
};
const secondary:Partial<Record<View,[View,string,string][]>>={
  nominations:[['candidates','候选筛选','Candidate screening']],
  'binding-predictions':[['constructs','结构与构建体','Structures & constructs'],['replay','预测与回放','Prediction replay']],
  constructs:[['binding-predictions','结合预测','Binding prediction']],
  reports:[['evidence','证据档案','Evidence archive']],
  evidence:[['tasks','任务中心','Task center'],['history','研究历史','Study history'],['literature','文献证据','Literature'],['approvals','执行授权','Authorizations']],
  history:[['evidence','证据与运行档案','Evidence & activity']],tasks:[['evidence','证据与运行档案','Evidence & activity']]
};
function capabilityName(id:string,en:boolean) {
  return names[id.toLowerCase()]?.[en?1:0] ?? id.replace(/_/g,' ');
}
function statusName(value:string,en:boolean) {
  const statuses:Record<string,[string,string]> = {
    AVAILABLE:['可用','Available'], READY:['就绪','Ready'], VERIFIED:['已核验','Verified'],
    UNAVAILABLE:['不可用','Unavailable'], NOT_CONFIGURED:['未配置','Not configured'],
    DISABLED:['已关闭','Disabled'], NOT_IMPLEMENTED:['尚未实现','Not implemented'],
    NOT_INSTALLED:['未安装','Not installed'], NOT_VERIFIED:['待验证','Not verified'],
    PARTIAL:['部分可用','Partially available'], MISSING_DEPENDENCY:['缺少依赖','Missing dependency'],
    BLOCKED:['环境不兼容','Environment incompatible'], FAILED:['环境检测失败','Environment check failed']
  };
  return statuses[value.toUpperCase()]?.[en?1:0] ?? value;
}
function capabilityReason(cap:Capability,en:boolean) {
  const reasons:Record<string,[string,string]>={
    STUDY_SCOPED_ASSISTANT:['按当前研究读取证据，使用共享本机模型会话。','Study-scoped evidence with the shared local model session.'],
    LOCAL_RDKIT_ENVIRONMENT_REQUIRED:['请配置本地 RDKit 解释器。','Configure the local RDKit interpreter.'],
    RDKIT_IMPORT_FAILED:['已配置环境无法载入 RDKit。','The configured environment could not import RDKit.'],
    RDKIT_ENVIRONMENT_VERSION_DRIFT:['请核对已配置的 RDKit 版本。','Check the configured RDKit version.'],
    CLOUD_PROFILE_PROBE:['仅计入已确认 SSH 指纹且环境探测就绪的服务器。可在云服务器设置中重新探测。','Counts servers with a trusted SSH fingerprint and a ready environment probe. Recheck a server in cloud settings.'],
    LOCAL_FILE_HANDOFF:['可导出分子查询文件，并将靶点反钓结果导回当前研究。','Export a molecular query file and import target-fishing results into this study.'],
    PUBLIC_ACCESSION_QUERY_OR_SAVED_EVIDENCE:['可按公开数据库编号查询，或读取已保存的证据和来源。','Look up a public accession or read saved evidence and its sources.'],
    LOCAL_TOOL_PROBE:['根据已配置的本地工具环境检查。','Probed the configured local runtime.'],
    BYOK_SESSION_CONFIGURED:['当前会话已配置 Key。真实生成仅在 SynCraft 中主动启动。','A key is configured for this session. Start a generation in SynCraft.'],
    BYOK_KEY_REQUIRED:['在 SynCraft 的 AI 模式中输入你自己的 DeepSeek Key。','Enter your own DeepSeek key in the SynCraft AI mode.'],
    SAVED_MODEL_RESULTS:['可读取已登记的模型结果并保留来源。','Reads existing model results with source records.'],
    LOCAL_DETERMINISTIC_RULES:['本地 RDKit 可执行已登记的化学编辑规则。','Local RDKit can execute the registered editing rules.'],
    LOCAL_ADMET_MODEL:['本地 CPU 模型与权重已配置。','The local CPU model and weights are configured.'],
    NOT_ENABLED_IN_CPU_PROFILE:['当前 CPU 配置未启用此项。','This tool is not enabled in the current CPU profile.']
  };
  return cap.reason ? (reasons[cap.reason]?.[en?1:0] ?? (en?'See the local environment setup guide.':'请查看本地环境配置说明。')) : '';
}

export default function Workspace({view}:{view:View}){
  const [en,setEn]=useState(false),[selected,setSelected]=useState(()=>typeof window==='undefined'?'':currentContext().study),[tools,setTools]=useState(false);
  const [historical,setHistorical]=useState(false),[scope,setScope]=useState('');
  const [studies,setStudies]=useState<Study[]>(()=>cached<{items:Study[]}>('/researches')?.items??[]),[caps,setCaps]=useState<Capability[]>(()=>cached<{items:Capability[]}>('/capabilities')?.items??[]);
  const [busy,setBusy]=useState(()=>!cached('/researches')),[failure,setFailure]=useState<unknown>(null),[capError,setCapError]=useState<unknown>(null);
  const [showForm,setShowForm]=useState(false),[posting,setPosting]=useState(false),[formError,setFormError]=useState<unknown>(null);
  const [name,setName]=useState(''),[target,setTarget]=useState(''),[species,setSpecies]=useState(''),[objective,setObjective]=useState('');
  const [duplicates,setDuplicates]=useState<Study[]>([]);
  const pending=useRef({body:'',key:''}),lock=useRef(false),epoch=useRef(0),formEpoch=useRef(0);
  const t=(zh:string,eng:string)=>en?eng:zh;
  const index=view==='overview'||view==='research', toolsView=tools||view==='system';
  const study=studies.find(s=>s.id===selected);
  const title=view==='research-agent'?t('研究助手','Research assistant'):label(view,t);
  useEffect(()=>{if(study&&!historical&&!toolsView)recordVisit(study.id,view);},[study,historical,toolsView,view]);
  function resetForm(){
    ++formEpoch.current;lock.current=false;setShowForm(false);setPosting(false);setFormError(null);
    setName('');setTarget('');setSpecies('');setObjective('');setDuplicates([]);pending.current={body:'',key:''};
  }
  function move(id:string){
    const url=new URL(location.href);
    for(const key of ['study','research','run','agentRun','task','source','version','view','candidate','derivative','construct','pose','reference','parent','generation','proposal','mode','tab'])url.searchParams.delete(key);
    for(const key of Array.from(url.searchParams.keys()))if(/^bp[A-Z]/.test(key))url.searchParams.delete(key);
    if(id)url.searchParams.set('study',id);
    history.pushState(null,'',url);window.dispatchEvent(new Event(contextEvent));
  }
  const refresh=useCallback(async()=>{
    const n=++epoch.current;setBusy(!cached('/researches'));setFailure(null);setCapError(null);
    try{
      const [health,result]=await Promise.all([
        get<{status:string;mode:string;revision:string}>('/health/local-review'),get<{items:Study[]}>('/researches')
      ]);
      if(health.status!=='READY'||health.mode!=='local-review'||health.revision!=='0034_research_management'||!Array.isArray(result.items))throw Error('LOCAL_RUNTIME_INCOMPATIBLE');
      if(n!==epoch.current)return;
      setStudies(result.items);
      void get<{items:Capability[]}>('/capabilities').then(res=>{
        if(n===epoch.current)setCaps(res.items);
      }).catch(e=>{if(n===epoch.current)setCapError(e);});
    }catch(e){if(n===epoch.current){setStudies([]);setFailure(e);}}
    finally{if(n===epoch.current)setBusy(false);}
  },[]);
  useEffect(()=>{
    const update=()=>{
      const r=currentContext();resetForm();setSelected(r.study);setTools(r.tools);
      setHistorical(r.invalid||view==='historical-record');setScope(JSON.stringify([r.source,r.version]));
    };
    const saved=localStorage.getItem('assign-m1-language');
    setEn(saved==='en');document.documentElement.lang=saved==='en'?'en':'zh-CN';
    update();void refresh();window.addEventListener('popstate',update);window.addEventListener(contextEvent,update);
    return ()=>{epoch.current++;formEpoch.current++;window.removeEventListener('popstate',update);window.removeEventListener(contextEvent,update);};
  },[refresh,view]);
  function language(){localStorage.setItem('assign-m1-language',en?'zh':'en');document.documentElement.lang=en?'zh-CN':'en';setEn(!en);}
  async function create(event:FormEvent|undefined,action?:'create_separate'|'continue',existing?:string){
    event?.preventDefault();if(lock.current)return;
    const gen=formEpoch.current;lock.current=true;setPosting(true);setFormError(null);
    const body={name:name.trim(),target_accession:target.trim(),species:species.trim(),objective:objective.trim(),
      ...(action?{duplicate_action:action}:{}),...(existing?{existing_research_id:existing}:{})};
    const signature=JSON.stringify(body);
    if(signature!==pending.current.body)pending.current={body:signature,key:crypto.randomUUID()};
    try{
      const saved=await post<Study>('/researches',body,pending.current.key);
      if(gen!==formEpoch.current)return;
      if(!saved.id||existing&&saved.id!==existing)throw Error('Missing research identity');
      setStudies(prev=>[saved,...prev.filter(s=>s.id!==saved.id)]);
      move(saved.id);await refresh();
    }catch(e){
      if(gen!==formEpoch.current)return;
      if(e instanceof ApiError&&e.status===409&&typeof e.detail==='object'&&e.detail&&'matches' in e.detail&&Array.isArray(e.detail.matches)&&e.detail.matches.length)setDuplicates(e.detail.matches);
      else setFormError(e);
    }finally{if(gen===formEpoch.current){lock.current=false;setPosting(false);}}
  }
  const router=useRouter();
  const back=()=>router.push(study&&!index?'/?'+new URLSearchParams({study:study.id}):'/');
  const citedBy=typeof location==='undefined'?null:new URLSearchParams(location.search).get('fromAssistantRun');
  const backToRun=study&&citedBy&&/^[a-f0-9-]{36}$/.test(citedBy)?'/research-agent?'+new URLSearchParams({study:study.id,assistantRun:citedBy}):null;
  const activity=view==='tasks'||view==='history';
  const external=view==='approvals'||view==='replay';
  const displayName=study?.display_name||study?.name;
  const guardScope=(children:ReactNode)=>study&&scope&&scope!=='["",""]'?<ScienceWorkspace key={study.id+view+scope} study={study.id} view={view} en={en} admetAvailable={false}>{children}</ScienceWorkspace>:children;
  return <Navigation studies={studies} view={toolsView?'system':view} resolvingStudy={busy&&!study} study={!historical&&study?study.id:''} studyName={!historical?displayName:undefined} en={en} t={t} onStudies={back} onLanguage={language}>
    <div className="title research-page-heading"><div>{study&&!historical&&!toolsView&&<button className="back" onClick={back}>← {index?t('全部研究','All studies'):t('返回研究主页','Return to study home')}</button>}
      <h1>{toolsView?t('本地科学工具','Local scientific tools'):index&&!historical?(study?displayName:t('全部研究','All studies')):title}</h1></div>
      
      {index&&!toolsView&&!selected&&!showForm&&!historical&&!failure&&!busy&&<button className="primary" onClick={()=>setShowForm(true)}>{t('新建研究','Create study')}</button>}
    </div>
    {study&&!toolsView&&!historical&&<StudyPipeline key={study.id} study={study.id} view={view} t={t}/>}
    {backToRun&&!historical&&<Link href={backToRun}>← {t('返回引用此证据的研究助手记录','Return to the assistant run citing this evidence')}</Link>}
    {historical?<section className="panel" role="alert"><h2>{t('研究上下文无法确认','Study context could not be verified')}</h2><p>{t('该地址含有旧版、重复或不一致的记录编号。请重新选择本机研究。','This address contains historical, repeated or inconsistent identifiers. Choose a saved local study.')}</p><Link href="/research">{t('查看本地研究','Open saved studies')}</Link></section>:
    failure!=null?<p role="alert" className="error">{explain(failure,en)} <button onClick={()=>void refresh()}>{t('重新载入','Reload')}</button></p>:
    busy?<p role="status">{t('正在读取本地研究…','Loading local research…')}</p>:
    selected&&!study?<section className="panel" role="alert">{t('未找到当前研究。','Study not found.')} <Link href="/research">{t('返回研究列表','Back to studies')}</Link></section>:
    toolsView?guardScope(<section><button disabled={posting} onClick={async()=>{
      setPosting(true); setCapError(null);
      try {const result=await post<{items:Capability[]}>('/capabilities/refresh',{},crypto.randomUUID()); setCaps(result.items);}
      catch(err){setCapError(err);} finally{setPosting(false);}
    }}>{t('重新检测本机工具环境','Recheck local tools')}</button><CloudServerPanel en={en} onChange={()=>void refresh()}/>{capError!=null?<p role="alert">{explain(capError,en)} <button onClick={()=>void refresh()}>{t('刷新','Reload')}</button></p>:caps.length===0?<p role="status">{t('正在检查本地工具…','Checking local tools…')}</p>:caps.map(cap=><article key={cap.id} className="row"><div><strong>{capabilityName(cap.id,en)}</strong>{cap.reason&&<small>{capabilityReason(cap,en)}</small>}</div><div className="end"><span>{statusName(cap.status,en)}</span>{cap.version&&<small>{cap.version}</small>}</div></article>)}</section>):
    showForm?<section className="panel"><h2>{t('新建研究','Create study')}</h2><form onSubmit={e=>void create(e)}><fieldset disabled={posting}>
      <label>{t('研究名称','Study name')}<input autoFocus required maxLength={160} value={name} onChange={e=>{setName(e.target.value);setDuplicates([]);}}/></label>
      <label>{t('靶点蛋白编号','Target accession')}<input required maxLength={40} pattern="[A-Za-z0-9_\-]+" value={target} placeholder="UniProt accession" onChange={e=>{setTarget(e.target.value);setDuplicates([]);}}/></label>
      <label>{t('物种（选填）','Species (optional)')}<input maxLength={160} value={species} onChange={e=>setSpecies(e.target.value)}/></label>
      <label>{t('研究目标（选填）','Objective (optional)')}<textarea maxLength={2000} rows={2} value={objective} onChange={e=>setObjective(e.target.value)}/></label>
      {formError!=null&&<p role="alert" className="error">{explain(formError,en)}</p>}
      {duplicates.length>0&&<div className="panel"><p>{t('存在名称相近且靶点相同的研究。请选择已有研究，或保存为独立研究。','An existing study has a similar name and the same target. Continue an existing study or save separately.')}</p>{duplicates.map(s=><button type="button" key={s.id} onClick={()=>void create(undefined,'continue',s.id)}>{s.display_name||s.name} · {s.id.slice(0,8)}</button>)}<button type="button" onClick={()=>void create(undefined,'create_separate')}>{t('另建独立研究','Create separate study')}</button></div>}
      <div className="actions"><button type="submit" className="primary" disabled={!name.trim()||!target.trim()}>{t('保存研究','Save study')}</button><button type="button" onClick={resetForm}>{t('取消','Cancel')}</button></div>
    </fieldset></form></section>:
    study?<section><div className="study-meta">{!index&&<><strong>{displayName}</strong> · </>}{t('靶点','Target')} <strong>{study.target_accession}</strong>{study.species&&' · '+study.species} · {t('创建于','Created')} {scopedDate(study.created_at,en)}{study.objective&&index&&<p>{study.objective}</p>}</div>
      {(secondary[view]||view==='reports')&&<nav className="ux-secondary" aria-label={t('相关研究入口','Related study views')}>{view==='reports'&&<Link href={destination('binding-predictions',study.id,{bpTab:'outputs'})}>{t('结合预测 · 图件与已保存报告','Binding prediction · figures and saved reports')}</Link>}
        {secondary[view]?.map(([key,zh,eng])=><Link key={key} href={destination(key,study.id)}>{t(zh,eng)}</Link>)}</nav>}
      {view==='research-agent'?<UnifiedAssistant key={study.id} study={study.id} en={en}/>:activity?guardScope(<Activity mode={view==='tasks'?'tasks':'history'} key={study.id} study={study.id} en={en} t={t}/>):
       external?guardScope(<section className="panel"><h2>{t('当前可用范围','Current availability')}</h2><p>{view==='replay'?t('已完成的外部预测可在结合预测工作台导入。','Import completed external predictions in Binding prediction.'):t('此 CPU 实例的外部计算授权和机构审核尚未配置。','External compute authorization and institutional review are unconfigured in this CPU instance.')}</p><Link href={destination(view==='approvals'?'system':view==='replay'?'binding-predictions':'evidence',study.id)}>{view==='approvals'?t('查看工具状态','View tool status'):view==='replay'?t('结合预测','Binding prediction'):t('查看科学证据','View scientific evidence')}</Link></section>):
       <ScienceWorkspace key={study.id+view+scope} view={view} study={study.id} en={en} admetAvailable={caps.some(c=>c.id==='admet'&&c.status==='AVAILABLE')}/>}</section>:
    <StudyDirectory studies={studies} t={t} en={en} view={view}/>}
  </Navigation>;
}
