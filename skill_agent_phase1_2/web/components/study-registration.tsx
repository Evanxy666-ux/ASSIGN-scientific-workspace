'use client';
import {useEffect,useRef,useState} from 'react';
import {api,ApiError,mutate,type Research} from '@/lib/platform-api';
import {importUrl,studyName,taskUrl} from '@/lib/task-navigation';
import {useWorkspaceLanguage} from './workspace-language';

const storageKey='assign.study-registration.v1';
type Draft = {key:string;digest:string;research?:string;batch?:string;profile?:string;literature?:string;inputPending?:boolean;inputHash?:string;choice?:'create_separate'|'continue';match?:string};
function readDraft():Draft|null {
  try {
    const data=JSON.parse(sessionStorage.getItem(storageKey)||'null');
    return data && typeof data.key==='string' && /^[0-9a-f-]{36}$/i.test(data.key) ? data : null;
  } catch {return null;}
}
async function digest(value: unknown) {
  const bytes = await crypto.subtle.digest('SHA-256',new TextEncoder().encode(JSON.stringify(value)));
  return Array.from(new Uint8Array(bytes),b=>b.toString(16).padStart(2,'0')).join('');
}
async function fileBody(file:File) {
  if(!file.size||file.size>1_000_000)throw new Error();
  const bytes=new Uint8Array(await file.arrayBuffer());
  let binary='';
  for(let i=0;i<bytes.length;i+=32768) binary+=String.fromCharCode(...bytes.subarray(i,i+32768));
  return {filename:file.name,media_type:'chemical/x-mdl-sdfile',content_base64:btoa(binary)};
}
export function NewResearchWizard({onCreated}:{onCreated:(research:Research)=>void}) {
  const en=useWorkspaceLanguage().language==='en';
  const label=(zh:string,english:string)=>en?english:zh;
  const [open,setOpen]=useState(false),[step,setStep]=useState(0),[name,setName]=useState(''),[target,setTarget]=useState('');
  const [targetName,setTargetName]=useState(''),[species,setSpecies]=useState(''),[objective,setObjective]=useState('');
  const [external,setExternal]=useState(''),[smiles,setSmiles]=useState(''),[sdf,setSdf]=useState<File|null>(null);
  const [study,setStudy]=useState<Research|null>(null),[draft,setDraft]=useState<Draft|null>(null);
  const [matches,setMatches]=useState<Research[]>([]),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const [uncertain,setUncertain]=useState(false),[hadInputError,setHadInputError]=useState(false);
  const notify=useRef(onCreated);notify.current=onCreated;
  const lock=useRef(false);
  const later=useRef<Draft|null>(null);
  const local=process.env.NEXT_PUBLIC_ASSIGN_ACCEPTANCE_PROFILE==='local-review';

  function persist(data:Draft|null) {
    // Save only opaque keys, hashes and receipts. SMILES, SDF and free-text fields stay in memory.
    if(data)sessionStorage.setItem(storageKey,JSON.stringify(data));else sessionStorage.removeItem(storageKey);
    setDraft(data);
  }
  useEffect(()=>{
    const saved=readDraft();
    if(!saved)return;
    const selected=new URLSearchParams(location.search).get('research');
    if(saved.research && ((selected && saved.research!==selected)||(!selected && !saved.inputPending))){later.current=saved;return;}
    const controller=new AbortController();
    setDraft(saved);setOpen(true);setBusy(true);
    (async()=>{
      const receipt=await api<{research_id:string}>('/researches/creation-receipt?key='+encodeURIComponent(saved.key),{signal:controller.signal});
      const studies=await api<{items:Research[]}>('/researches?view=summary&include_archived=true',{signal:controller.signal});
      const restored=studies.items.find(r=>r.id===receipt.research_id);
      if(!controller.signal.aborted&&restored){setStudy(restored);persist({...saved,research:restored.id});setStep(saved.inputPending&&!saved.batch?1:2);if(!saved.research&&selected!==restored.id)notify.current(restored);}
    })().catch(e=>{if(!controller.signal.aborted)setUncertain(!(e instanceof ApiError && e.status===404));})
      .finally(()=>{if(!controller.signal.aborted)setBusy(false);});
    return ()=>controller.abort();
  },[]);
  function clear() {
    persist(null);setStudy(null);setStep(0);setMatches([]);setName('');setTarget('');
    setSpecies('');setObjective('');setTargetName('');setSdf(null);setExternal('');setSmiles('');setHadInputError(false);
    setError('');setUncertain(false);
  }
  async function save(choice?:Draft['choice'],match?:string) {
    if(lock.current)return;
    lock.current=true;setBusy(true);setError('');
    let saved=readDraft(), registered=study;
    if(saved?.key===later.current?.key)saved=null;
    try{
      // A deliberate choice after a conflict gets a new key. A lost response reuses its original body and key.
      if(!registered){
        const action=choice??saved?.choice;
        const matched=match??saved?.match;
        const body={name:name.trim(),target_accession:target.trim().toUpperCase(),
          ...(targetName.trim()?{target_name:targetName.trim()}:{}),...(species.trim()?{species:species.trim()}:{}),
          ...(objective.trim()?{objective:objective.trim()}:{}),...(action?{duplicate_action:action}:{}),
          ...(action==='continue'&&matched?{existing_research_id:matched}:{})};
        const hash=await digest(body);
        if(saved && !choice && saved.digest!==hash && (uncertain || saved.research)){
          setError(label('此浏览器已有待核对的创建请求，请恢复原输入或核对回执后开始新的登记。','A registration is pending. Restore its original input or check its receipt before starting another.'));return;
        }
        saved=!saved||saved.digest!==hash?{key:crypto.randomUUID(),digest:hash,choice:action,match:matched}:saved;
        saved={...saved,inputPending:!!(smiles.trim()||sdf)||saved.inputPending};persist(saved);
        registered=await mutate<Research>('/researches',body,saved.key);
        saved={...saved,research:registered.id};persist(saved);setStudy(registered);setMatches([]);setUncertain(false);
        onCreated(registered);
      }
      if(!saved || saved.research!==registered.id)throw Error();
      if(!saved.batch && (smiles.trim()||sdf)){
        const body=sdf?{research_id:registered.id,...await fileBody(sdf)}:{research_id:registered.id,kind:'MOLECULES',records:[{external_id:external.trim(),smiles:smiles.trim(),role:'CANDIDATE'}]};
        const hash=await digest(body);
        if(saved.inputHash && saved.inputHash!==hash){setError(label('请重新选择上次提交的相同输入以恢复回执。可在此研究的导入页面登记其它输入。','Reselect the same input to recover its receipt. Use the study import page for another input.'));return;}
        saved={...saved,inputPending:true,inputHash:hash};persist(saved);
        const input=await mutate<{id:string}>('/inputs',body,saved.key+'-input');
        saved={...saved,inputPending:false,batch:input.id};persist(saved);
      }else if(saved.inputPending && !saved.batch){setHadInputError(true);setStep(1);return;}
      setHadInputError(false);setStep(2);
    }catch(e){
      if(e instanceof ApiError && e.detailCode==='RESEARCH_NAME_TARGET_MATCH'){setMatches(e.studyMatches);setStep(1);}
      else if(registered){setHadInputError(true);setError(label('研究已登记。分子输入的登记尚未确认，可重试该输入或打开研究查看。','Study registered. Molecular input has not been confirmed. Retry the input or open the study.'));}
      else{setUncertain(true);setError(label('创建回执尚未确认。请核对或用原输入重试。','Registration has not been confirmed. Check the receipt or retry with the original input.'));}
    }finally{lock.current=false;setBusy(false);}
  }
  async function releaseDraft(){
    if(!draft||lock.current)return;lock.current=true;setBusy(true);setError('');
    try{
      const receipt=await api<{research_id:string}>('/researches/creation-receipt?key='+encodeURIComponent(draft.key));
      location.assign(taskUrl(receipt.research_id));
    }catch(e){if(e instanceof ApiError&&e.status===404){setUncertain(true);setError(label('尚无已提交的回执。请使用原输入和原登记请求重试。','No committed receipt yet. Retry with the original input and registration request.'));}else setError(label('暂时无法核实原请求，请稍后重试。','Cannot check the registration yet. Try again later.'));}
    finally{lock.current=false;setBusy(false);}
  }
  async function startRun(kind:'profile'|'literature') {
    if(!study||!draft||draft[kind]||lock.current)return;
    lock.current=true;setBusy(true);setError('');
    try{
      const body=kind==='profile'?{research_id:study.id,recipe:'LOCAL_PROFILE',input_batch_id:draft.batch}
        :{research_id:study.id,recipe:'LITERATURE_SEARCH',target_policy_id:'public-literature-'+study.target_accession+'-v2'};
      const run=await mutate<{id:string}>('/runs',body,draft.key+'-'+kind);
      persist({...draft,[kind]:run.id});
    }catch{setError(label('任务回执尚未确认。可用同一请求重试。','The task receipt has not been confirmed. Retry the same request.'));}
    finally{lock.current=false;setBusy(false);}
  }
  const title=label('新建研究','New study');
  return <div className="research-new"><button className="research-button research-primary" onClick={()=>setOpen(!open)} disabled={busy} aria-expanded={open}>{title}</button>
    {open&&<section className="research-native-form" aria-label={title}>
    <h2>{step===0?label('研究与目标','Study and target'):step===1?label('分子输入','Molecular input'):label('研究已登记','Study registered')}</h2>
    {error&&<p role="alert" className="research-error">{error}</p>}
    {draft&&!study&&<p role="status">{label('本浏览器已保留本次创建请求。','This browser has retained the registration request.')} <button className="research-button" disabled={busy} onClick={releaseDraft}>{label('核对登记回执','Check registration receipt')}</button></p>}
    {study&&<p role="status"><strong>{study.display_name||study.name}</strong> · {study.target_accession} · {label('研究已登记','Study registered')} <a href={taskUrl(study.id)}>{label('研究任务','Study tasks')}</a></p>}
    {step===0?<><label>{label('研究名称','Study name')}<input aria-label={label('新研究名称','New study name')} value={name} onChange={e=>setName(e.target.value)} maxLength={160}/></label>
      <label>{label('UniProt 标识','UniProt accession')}<input aria-label={label('新研究目标','New study target')} value={target} onChange={e=>setTarget(e.target.value)} maxLength={40}/></label>
      <details><summary>{label('补充研究资料','Optional study details')}</summary>
        <label>{label('靶点名称','Target name')}<input value={targetName} onChange={e=>setTargetName(e.target.value)}/></label>
        <label>{label('物种','Species')}<input value={species} onChange={e=>setSpecies(e.target.value)}/></label>
        <label>{label('研究目的','Study objective')}<textarea value={objective} onChange={e=>setObjective(e.target.value)}/></label></details>
      <button className="research-button" disabled={busy||!name.trim()||!/^[A-Za-z0-9_-]+$/.test(target.trim())} onClick={()=>setStep(1)}>{label('下一步：分子输入','Continue to molecules')}</button></>:
    step===1?<><p>{hadInputError?label('请重新选择待登记的分子输入。','Reselect the molecular input to register.'):label('可先建立空研究，稍后在筛选页导入。','You can create an empty study and import screening data later.')}</p>
      <label>{label('分子 ID','Molecule ID')}<input value={external} onChange={e=>setExternal(e.target.value)} maxLength={100}/></label>
      <label>SMILES<textarea disabled={!!sdf} value={smiles} onChange={e=>setSmiles(e.target.value)} maxLength={10000}/></label>
      <label>{label('本机 SDF 文件（最大 1 MB）','Local SDF file (up to 1 MB)')}<input type="file" accept=".sdf,chemical/x-mdl-sdfile" disabled={!!smiles.trim()||busy} onChange={e=>setSdf(e.target.files?.[0]??null)}/></label>
      {matches.length>0?<div><h3>{label('已有相似研究','Matching studies')}</h3>{matches.map(r=><p key={r.id}>{studyName(r,matches)} {r.match_reason==='SIMILAR'&&label(' · 名称相近',' · Similar name')} {r.archived&&label('已归档','Archived')} <button className="research-button" disabled={busy} onClick={()=>save('continue',r.id)}>{label('继续此研究','Continue this study')}</button></p>)}
        <button className="research-button" disabled={busy} onClick={()=>save('create_separate')}>{label('明确另建独立研究','Create a separate study')}</button></div>:
      <div className="research-actions"><button className="research-button" disabled={busy||!!study} onClick={()=>setStep(0)}>{label('上一步','Back')}</button>
      <button className="research-button research-primary" disabled={busy||(!external.trim()&&!!smiles.trim())||!!sdf&&(!sdf.size||sdf.size>1_000_000)} onClick={()=>save()}>{uncertain?label('重试原请求','Retry original request'):label('保存本机研究与输入','Register study and inputs')}</button></div>}</>:
    study&&<><p>{draft?.batch?label('输入已保存，等待身份与性质核验。','Input registered. Identity and property checks are pending.'):label('尚无分子输入。','No molecular input registered.')}</p>
      <div className="research-actions"><a className="research-button" href={importUrl(study.id)}>{label('导入初筛数据','Import screening data')}</a>
      <button className="research-button" onClick={()=>{persist(null);location.assign('/?'+new URLSearchParams({research:study.id}));}}>{label('进入此研究','Open study')}</button>
      {draft?.profile?<a href={taskUrl(study.id,draft.profile)}>{label('查看本地分析任务','View local analysis task')}</a>:<button className="research-button" disabled={busy||!draft?.batch||local} onClick={()=>startRun('profile')}>{label('运行本地身份与性质分析','Run local identity and property analysis')}</button>}
      {draft?.literature?<a href={taskUrl(study.id,draft.literature)}>{label('查看文献任务','View literature task')}</a>:<button className="research-button" disabled={busy||local} onClick={()=>startRun('literature')}>{label('检索靶点公开文献','Search public target literature')}</button>}</div>
      <p className="research-muted">{local?label('此审阅环境仅开放本地登记。','This review environment supports local registration.'):label('公开文献检索仅发送公开的靶点标识。','Literature queries send public target identifiers only.')}</p>
      <button className="research-button" disabled={busy} onClick={clear}>{label('开始另一项研究','Start another study')}</button></>}
    </section>}</div>;
}

