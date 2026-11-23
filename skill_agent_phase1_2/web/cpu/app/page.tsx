'use client';

import {useCallback, useEffect, useRef, useState} from 'react';
import type {FormEvent} from 'react';
import {ApiError, explain, get, post} from './api-client';
import ScienceWorkspace from './science-workspace';

type Study = {id:string; name:string; display_name?:string; target_accession:string; created_at?:string};
type Capability = {id:string; status:string; version?:string|null; reason?:string|null; verified?:boolean};
const names:Record<string,[string,string]> = {
  rdkit:['分子身份与性质','Molecular identity and properties'],
  plip:['PLIP 接触分析','PLIP contact analysis'], admet:['ADMET 预测','ADMET prediction'],
  admet_read:['读取已有 ADMET 结果','Read existing ADMET results'], ai:['模型辅助研判','Model-assisted assessment'], syncraft:['SynCraft 化学编辑','SynCraft chemical editing'],
  remote_gpu:['远端 GPU','Remote GPU'], local_gpu:['本地 GPU','Local GPU']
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
    LOCAL_RDKIT_ENVIRONMENT_REQUIRED:['请配置本地 RDKit 解释器。','Configure the local RDKit interpreter.'],
    RDKIT_IMPORT_FAILED:['已配置环境无法载入 RDKit。','The configured environment could not import RDKit.'],
    RDKIT_ENVIRONMENT_VERSION_DRIFT:['请核对已配置的 RDKit 版本。','Check the configured RDKit version.'],
    LOCAL_TOOL_PROBE:['根据已配置的本地工具环境检查。','Probed the configured local runtime.'],
    SAVED_MODEL_RESULTS:['可读取已登记的模型结果并保留来源。','Reads existing model results with source records.'],
    LOCAL_DETERMINISTIC_RULES:['本地 RDKit 可执行已登记的化学编辑规则。','Local RDKit can execute the registered editing rules.'],
    LOCAL_ADMET_MODEL:['本地 CPU 模型与权重已配置。','The local CPU model and weights are configured.'],
    NOT_ENABLED_IN_CPU_PROFILE:['当前 CPU 配置未启用此项。','This tool is not enabled in the current CPU profile.']
  };
  return cap.reason ? (reasons[cap.reason]?.[en?1:0] ?? (en?'See the local environment setup guide.':'请查看本地环境配置说明。')) : '';
}
function route() {
  const url=new URL(window.location.href);
  return {study:url.searchParams.get('study')||'',tools:url.searchParams.get('view')==='tools'};
}

export default function Workspace(){
  const [en,setEn]=useState(false),[selected,setSelected]=useState(''),[tools,setTools]=useState(false);
  const [studies,setStudies]=useState<Study[]>([]),[caps,setCaps]=useState<Capability[]>([]);
  const [busy,setBusy]=useState(true),[failure,setFailure]=useState<unknown>(null),[posting,setPosting]=useState(false);
  const [name,setName]=useState(''),[target,setTarget]=useState(''),[formError,setFormError]=useState<unknown>(null);
  const [duplicates,setDuplicates]=useState<Study[]>([]),[showForm,setShowForm]=useState(false);
  const pending=useRef({body:'',key:''}), lock=useRef(false),epoch=useRef(0);
  const t=(zh:string,eng:string)=>en?eng:zh;
  function move(id:string,showTools=false){
    const url=new URL(location.href);
    if(url.searchParams.get('study')!==id){url.searchParams.delete('source');url.searchParams.delete('version');}
    if(id) url.searchParams.set('study',id); else url.searchParams.delete('study');
    if(showTools) url.searchParams.set('view','tools'); else url.searchParams.delete('view');
    history.pushState(null,'',url);setSelected(id);setTools(showTools);setShowForm(false);setFormError(null);
  }
  const refresh=useCallback(async()=>{
    const n=++epoch.current;setBusy(true);setFailure(null);
    try {
      const [a,b]=await Promise.all([get<{items:Study[]}>('/researches'), get<{items:Capability[]}>('/capabilities')]);
      if(n!==epoch.current)return;
      setStudies(a.items);setCaps(b.items);
    } catch(e){if(n===epoch.current)setFailure(e);}
    finally{if(n===epoch.current)setBusy(false);}
  },[]);
  useEffect(()=>{
    const update=()=>{const r=route();setSelected(r.study);setTools(r.tools);setShowForm(false);};
    const saved=localStorage.getItem('assign-m1-language');setEn(saved==='en');document.documentElement.lang=saved==='en'?'en':'zh-CN';
    update();void refresh();window.addEventListener('popstate',update);return ()=>window.removeEventListener('popstate',update);
  },[refresh]);
  function language(){localStorage.setItem('assign-m1-language',en?'zh':'en');document.documentElement.lang=en?'zh-CN':'en';setEn(!en);}
  async function create(event:FormEvent|undefined,separate=false){
    event?.preventDefault();
    if(lock.current)return;
    lock.current=true;setPosting(true);setFormError(null);
    const body={name:name.trim(),target_accession:target.trim(),...(separate?{duplicate_action:'create_separate'}:{})};
    const signature=JSON.stringify(body);if(signature!==pending.current.body)pending.current={body:signature,key:crypto.randomUUID()};
    try{
      const s=await post<Study>('/researches',body,pending.current.key);
      if(!s.id)throw Error('Missing research identity');
      pending.current={body:'',key:''};setName('');setTarget('');setDuplicates([]);
      move(s.id);await refresh();
    }catch(e){
      if(e instanceof ApiError && e.status===409 && typeof e.detail==='object' && e.detail &&
         'matches' in e.detail && Array.isArray(e.detail.matches) && e.detail.matches.length) setDuplicates(e.detail.matches);
      else setFormError(e);
    }finally{lock.current=false;setPosting(false);}
  }
  const study=studies.find(s=>s.id===selected);
  return <div className="shell">
    <header><a className="brand" href="./">ASSIGN<span>Scientific Workspace</span></a><button className="quiet" onClick={language} lang={en?'zh-CN':'en'}>{en?'中文':'English'}</button></header>
    <div className="frame"><nav aria-label={t('工作台导航','Workspace navigation')}>
      <button aria-current={!tools?'page':undefined} onClick={()=>move('')}>{t('研究工作台','Studies')}</button>
      <button aria-current={tools?'page':undefined} onClick={()=>move(selected,true)}>{t('本地科学工具','Local tools')}</button>
    </nav><main>
      <div className="title"><div>{study&&!tools&&<button className="back" onClick={()=>move('')}>← {t('全部研究','All studies')}</button>}
      <h1>{tools?t('本地科学工具','Local scientific tools'):study?study.name:t('研究工作台','Research workspace')}</h1></div>
      {!tools&&!selected&&!showForm&&<button className="primary" onClick={()=>{setShowForm(true);setDuplicates([]);setFormError(null);}}>{t('新建研究','Create study')}</button>}</div>
      {failure!=null&&<div role="alert" className="error">{explain(failure,en)} <button className="quiet" onClick={()=>void refresh()}>{t('重新载入','Reload')}</button></div>}
      {busy&&<p role="status">{t('正在读取本地研究…','Loading local research…')}</p>}
      {tools?<section>{caps.map(cap=><article key={cap.id} className="row"><div><strong>{capabilityName(cap.id,en)}</strong>{cap.reason&&<small>{capabilityReason(cap,en)}</small>}</div><div className="end"><span>{statusName(cap.status,en)}</span>{cap.version&&<small>{cap.version}</small>}</div></article>)}</section>:
      showForm?<section className="panel"><h2>{t('新建研究','Create study')}</h2><form onSubmit={e=>void create(e)}>
        <label>{t('研究名称','Study name')}<input autoFocus required maxLength={120} value={name} onChange={e=>{setName(e.target.value);setDuplicates([]);}}/></label>
        <label>{t('靶点蛋白编号','Target accession')}<input required maxLength={80} value={target} placeholder="UniProt accession" onChange={e=>{setTarget(e.target.value);setDuplicates([]);}}/></label>
        {formError!=null&&<p role="alert" className="error">{explain(formError,en)}</p>}
        {duplicates.length>0&&<div className="panel"><p>{t('存在同名同靶点研究。可打开已有记录或另建独立研究。','A study already uses this name and target. Open it, or create a separate study.')}</p>{duplicates.map(s=><button type="button" className="quiet" key={s.id} onClick={()=>move(s.id)}>{s.name} · {s.created_at?.slice(0,16)}</button>)}<button type="button" disabled={posting} onClick={()=>void create(undefined,true)}>{t('另建独立研究','Create separate study')}</button></div>}
        <div className="actions"><button type="submit" className="primary" disabled={posting||!name.trim()||!target.trim()}>{t('保存研究','Save study')}</button>
        <button type="button" className="quiet" onClick={()=>setShowForm(false)}>{t('取消','Cancel')}</button></div>
      </form></section>:selected?<section>{study?<><div className="study-meta">{t('靶点','Target')} <strong>{study.target_accession}</strong></div><ScienceWorkspace key={study.id} study={study.id} en={en} admetAvailable={caps.some(c=>c.id==='admet'&&c.status==='AVAILABLE')}/></>:
        !busy&&!failure&&<p role="status">{t('未找到当前研究。','Study not found.')} <button className="quiet" onClick={()=>move('')}>{t('返回研究列表','Back to studies')}</button></p>}</section>:
      <section><h2>{t('已保存的研究','Saved studies')}</h2>{studies.length===0&&!busy&&!failure&&<p className="empty">{t('暂无研究。选择“新建研究”开始。','No studies yet. Select Create study to begin.')}</p>}
        {studies.map(s=><button className="row study" key={s.id} onClick={()=>move(s.id)}><div><strong>{s.name}</strong><small>{s.target_accession}</small></div><span>{s.created_at?new Date(s.created_at).toLocaleString(en?'en':'zh-CN'):''}　→</span></button>)}</section>}
    </main></div></div>;
}
