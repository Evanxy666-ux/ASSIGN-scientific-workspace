'use client';
import {useEffect,useMemo,useState} from 'react';
import {api,ApiError,mutate,type Research} from '@/lib/platform-api';
import {type Decision,type Mode,type Objective,type Parent,type ParentCollection,type Recommendation,type Source,type Stage,
  canSelect,groupParents,metricLabel,objectives,reasonLabel,registeredDrawing,restoreSelectedIds,sameSelectionSource,selectionTab,validCount} from '@/lib/candidate-prioritization';
import {useWorkspaceLanguage} from './workspace-language';
import {ResearchWorkspace} from './research-workspace';
import {ParentEditReview} from './parent-edit-review';
import {uploadCsv} from './research-actions';
import {studyName} from '@/lib/task-navigation';
import {MappedScreeningImport} from './screening-import';
import type {Workflow} from '@/lib/task-status';
import type {LabelKey} from '@/lib/workspace-language';

function changeQuery(values:Record<string,string>){
  const url=new URL(location.href);
  for(const [key,value] of Object.entries(values)){if(value)url.searchParams.set(key,value);else url.searchParams.delete(key);}
  window.history.pushState(history.state,'',url);
  window.dispatchEvent(new Event('research-state'));
}
const researchBase=(id:string)=>'/researches/'+encodeURIComponent(id);
function errorKey(e:unknown):LabelKey{
  if(e instanceof ApiError&&e.status===409)return 'conflict';
  if(e instanceof ApiError&&e.status===412)return 'change';
  return 'error';
}

export function CandidatePage(){
  const {t,language}=useWorkspaceLanguage();
  const [query,setQuery]=useState<string|null>(null);
  const [defaultTab,setDefaultTab]=useState<{study:string;tab:'selection'|'evidence'|'import'|'error'}|null>(null);
  const [retry,refresh]=useState(0);
  const params=new URLSearchParams(query||''),requested=selectionTab(params),research=params.get('research')||'';
  useEffect(()=>{
    const update=()=>setQuery(location.search);
    update();
    window.addEventListener('popstate',update);
    window.addEventListener('research-state',update);
    return()=>{window.removeEventListener('popstate',update);window.removeEventListener('research-state',update);};
  },[]);
  useEffect(()=>{
    if(requested!=='auto'||!research)return;
    const c=new AbortController();
    setDefaultTab(null);
    api<Workflow>('/researches/'+encodeURIComponent(research)+'/workflow',{signal:c.signal}).then(flow=>{
      if(c.signal.aborted)return;
      if(flow.research_id!==research)throw Error('SCOPE');
      const count=(key:string)=>flow.stages.find(s=>s.key===key)?.completed??0;
      setDefaultTab({study:research,tab:count('candidate_screening')>0?'selection':count('on_target')>0?'evidence':'import'});
    }).catch(()=>{if(!c.signal.aborted)setDefaultTab({study:research,tab:'error'});});
    return ()=>c.abort();
  },[requested,research,retry]);
  if(query===null||requested==='auto'&&defaultTab?.study!==research)return <p role="status">{t('loading')}</p>;
  const tab=requested==='auto'?defaultTab?.tab:requested;
  if(tab==='error')return <p role="alert">{t('loadIssue')} <button onClick={()=>refresh(n=>n+1)}>{t('retry')}</button></p>;
  function navigate(next:'selection'|'evidence'|'import'){
    changeQuery({candidateView:next});
  }
  return <div className="candidate-page">
    <nav className="selection-tabs" aria-label={t('candidates')}>
      <button type="button" aria-current={tab==='import'?'page':undefined} onClick={()=>navigate('import')}>{language==='en'?'Import screening data':'导入初筛数据'}</button>
      <button type="button" aria-current={tab==='selection'?'page':undefined} onClick={()=>navigate('selection')}>{t('selectionTab')}</button>
      <button type="button" aria-current={tab==='evidence'?'page':undefined} onClick={()=>navigate('evidence')}>{t('evidenceTab')}</button>
    </nav>
    {tab==='evidence'?<ResearchWorkspace view="candidates"/>:<CandidateResearch importOnly={tab==='import'} study={params.get('research')??''}
      artifact={params.get('screening')??''} stage={params.get('selectionStage')==='EVIDENCE_INFORMED'?'EVIDENCE_INFORMED':'EARLY'}/>}
  </div>;
}
function CandidateResearch({study,artifact,stage,importOnly}:{study:string;artifact:string;stage:Stage;importOnly:boolean}){
  const {t,language}=useWorkspaceLanguage();
  const [studies,setStudies]=useState<Research[]|null>(null),[failure,setFailure]=useState(false),[revision,reload]=useState(0);
  useEffect(()=>{
    const controller=new AbortController();
    setFailure(false);
    api<{items:Research[]}>('/researches',{signal:controller.signal}).then(result=>{
      if(controller.signal.aborted)return;
      setStudies(result.items);
      if(!study&&result.items.length===1)changeQuery({research:result.items[0].id,candidateView:importOnly?'import':'selection'});
    }).catch(()=>{if(!controller.signal.aborted)setFailure(true);});
    return()=>controller.abort();
  },[study,revision,importOnly]);
  return <section className="parent-selection">
    <header className="selection-header"><h1>{importOnly?(language==='en'?'Screening input':'初筛输入'):t('choose')}</h1>{!importOnly&&<p>{t('candidatesIntro')}</p>}</header>
    <div className="selection-filters"><label>{t('research')}<select value={study} onChange={e=>changeQuery({research:e.target.value,screening:'',run:'',snapshot:'',molecule:'',seed:'',scope:'',candidateView:importOnly?'import':'selection'})}>
      <option value="">{t('selectStudy')}</option>{studies?.map(r=><option key={r.id} value={r.id}>{studyName(r,studies||[])}</option>)}</select></label>
      {!importOnly&&<label>{t('stage')}<select value={stage} onChange={e=>changeQuery({selectionStage:e.target.value,candidateView:'selection'})}>
        <option value="EARLY">{t('early')}</option><option value="EVIDENCE_INFORMED">{t('informed')}</option></select></label>}</div>
    {failure?<p role="alert">{t('loadIssue')} <button onClick={()=>reload(revision+1)}>{t('retry')}</button></p>:
      !studies?<p role="status">{t('loading')}</p>:!studies.length?<p>{t('emptyStudy')} <a className="research-link" href="/">{t('workspace')} →</a></p>:
      study&&studies.some(r=>r.id===study)?<><ScreeningImport key={study} study={study} target={studies.find(r=>r.id===study)!.target_accession} expanded={importOnly}/>{!importOnly&&<Collection key={[study,artifact,stage].join('|')} {...{study,artifact,stage}}/>}</>:<p>{t('selectStudy')}</p>}
  </section>;
}
function ScreeningImport({study,target,expanded}:{study:string;target:string;expanded:boolean}) {
  const en=useWorkspaceLanguage().language==='en';
  const [sources,setSources]=useState<File[]>([]),[selected,setSelected]=useState<File|null>(null);
  const [open,setOpen]=useState(false);
  useEffect(()=>{if(expanded||location.hash==='#screening-import')setOpen(true);},[expanded]);
  const [busy,setBusy]=useState(false),[failed,setFailed]=useState(false);
  const [receipt,setReceipt]=useState<{rows:number;molecules:number}|null>(null);
  const files=selected?[...sources,selected]:sources;
  const valid=sources.length>0&&sources.length<=20&&files.every(f=>f.size>0&&f.size<=2_000_000)
    &&new Set(files.map(f=>f.name)).size===files.length;
  async function register(){
    if(!valid||busy)return;
    setBusy(true);setFailed(false);setReceipt(null);
    try{
      const ids=[];
      for(const file of sources)ids.push((await uploadCsv(study,file)).id);
      const selection=selected?(await uploadCsv(study,selected)).id:null;
      const value=await mutate<{research_id:string;kind:string;metadata:{source_row_count:number;selected_row_count:number}}>('/imports/drugclip',{
        research_id:study,source_input_ids:ids,selection_input_id:selection,
      });
      if(value.research_id!==study||value.kind!=='DRUGCLIP'||!Number.isInteger(value.metadata.source_row_count)||!Number.isInteger(value.metadata.selected_row_count))throw Error();
      setReceipt({rows:value.metadata.source_row_count,molecules:value.metadata.selected_row_count});
    }catch{setFailed(true);}finally{setBusy(false);}
  }
  return <details id="screening-import" className="research-limitations" open={open} onToggle={e=>setOpen(e.currentTarget.open)}><summary>{en?'Import DrugCLIP screening CSV':'导入 DrugCLIP 初筛 CSV'}</summary>
    <MappedScreeningImport study={study} target={target} en={en}/>
    <details><summary>{en?'Import a saved multi-file selection':'导入已有多文件选择集合'}</summary>
    <fieldset className="selection-settings" disabled={busy}><legend>{en?'Local source files':'本地原始文件'}</legend>
      <label>{en?'Screening CSV files':'初筛 CSV 文件'}<input type="file" multiple accept=".csv,text/csv" onChange={e=>{setSources(Array.from(e.target.files??[]));setReceipt(null);setFailed(false);}}/></label>
      <label>{en?'Selection CSV (optional)':'选择集合 CSV（可选）'}<input type="file" accept=".csv,text/csv" onChange={e=>{setSelected(e.target.files?.[0]??null);setReceipt(null);setFailed(false);}}/></label>
      <p>{en?'Choose up to 20 source files, each up to 2 MB. An optional selection file identifies candidate molecules for subsequent identity review.':'最多 20 个来源文件，每个不超过 2 MB。选择集合文件用于标识后续需核验身份的候选分子。'}</p>
      {sources.length>0&&!valid&&<p role="alert">{en?'Check file sizes and use distinct filenames.':'请检查文件大小、数量及重名文件。'}</p>}
      <button className="research-button" disabled={!valid||!!receipt} onClick={()=>void register()}>{busy?(en?'Importing…':'正在导入…'):(en?'Register screening inputs':'登记初筛输入')}</button>
    </fieldset>
    {failed&&<p role="alert">{en?'Import failed. Check CSV columns and matching selection rows.':'导入未完成，请核对 CSV 列名和选择集合的关联行。'}</p>}
    {receipt&&<p role="status">{en?'Registered source rows':'已登记来源行'} · {receipt.rows}　{en?'Selected molecules awaiting identity review':'待身份核验的入选分子'} · {receipt.molecules}</p>}
  </details></details>;
}
function Collection({study,artifact,stage}:{study:string;artifact:string;stage:Stage}){
  const {t,language}=useWorkspaceLanguage();
  const [data,setData]=useState<ParentCollection|null>(null),[rec,setRec]=useState<Recommendation|null>(null),[baseId,setBaseId]=useState<string|null>(null);
  const [failure,setFailure]=useState(false),[version,reload]=useState(0);
  useEffect(()=>{
    const controller=new AbortController();
    setFailure(false);setData(null);setRec(null);
    async function load(){
      const opts={signal:controller.signal};
      const query=new URLSearchParams({stage});
      if(artifact)query.set('screening_artifact_id',artifact);
      const next=await api<ParentCollection>(researchBase(study)+'/eligible-parents?'+query,opts);
      const decision=next.latest_decision;
      const bound=decision?.payload.stage===stage&&sameSelectionSource(next.source,decision.payload.source);
      if(!bound)next.latest_decision=null;
      let recommendation:Recommendation|null=null;
      if(bound&&decision?.payload.recommendation_id){
        const item=await api<Recommendation>(researchBase(study)+'/candidate-recommendations/'+encodeURIComponent(decision.payload.recommendation_id),opts);
        if(item.payload.stage===stage&&sameSelectionSource(next.source,item.payload.source))recommendation=item;
      }
      if(!controller.signal.aborted){setBaseId(decision?.id??null);setRec(recommendation);setData(next);}
    }
    load().catch(()=>{if(!controller.signal.aborted)setFailure(true);});
    return()=>controller.abort();
  },[study,artifact,stage,version]);
  if(failure)return <div role="alert">{t('loadIssue')} <button onClick={()=>reload(version+1)}>{t('retry')}</button></div>;
  if(!data)return <p role="status">{t('loading')}</p>;
  return <>
    {data.collections.length>0&&<label className="selection-source">{t('collected')}<select value={data.source?.artifact_id??artifact} onChange={e=>changeQuery({screening:e.target.value,candidateView:'selection'})}>
      <option value="">{t('selectSource')}</option>{data.collections.map((c,i)=><option key={c.artifact_id} value={c.artifact_id}>
        {t('index')} {i+1} · {new Date(c.created_at).toLocaleString(language)}
      </option>)}</select></label>}
    {data.source?<SelectionEditor study={study} stage={stage} data={data} source={data.source} restored={rec} baseId={baseId} refresh={()=>reload(version+1)}/>:
      <div className="selection-empty"><p>{data.collections.length?t('selectSource'):t('emptySource')}</p>
        <button onClick={()=>changeQuery({candidateView:'evidence'})}>{t('historic')}</button></div>}
  </>;
}
function SelectionEditor({study,stage,data,source,restored,baseId,refresh}:{study:string;stage:Stage;data:ParentCollection;source:Source;restored:Recommendation|null;baseId:string|null;refresh:()=>void}){
  const {t,language}=useWorkspaceLanguage();
  const candidates=useMemo(()=>groupParents(data.candidates),[data.candidates]);
  const last=data.latest_decision;
  const [mode,setMode]=useState<Mode>(last?.payload.mode??'MANUAL');
  const [objective,setObjective]=useState<Objective>(restored?.payload.objective??'BALANCED_OPTIMIZATION');
  const [k,setK]=useState(String(restored?.payload.k??Math.min(1,candidates.filter(p=>p.screening_eligible&&p.optimization_editable).length)));
  const [selected,setSelected]=useState<string[]>(()=>restoreSelectedIds(last?.payload.selected_ids??[],candidates));
  const [locked,setLocked]=useState<string[]>(()=>restoreSelectedIds(restored?.payload.locked_ids??[],candidates));
  const [reason,setReason]=useState(last?.payload.reason??'');
  const [recommendation,setRecommendation]=useState(restored),[decision,setDecision]=useState(last);
  const [busy,setBusy]=useState(false),[error,setError]=useState<LabelKey|null>(null);
  const [dirty,setDirty]=useState(!last);
  const total=candidates.filter(p=>canSelect(p,stage)).length;
  const countOK=validCount(k,total)&&locked.length<=Number(k);
  const rankings=useMemo(()=>new Map(recommendation?.payload.candidates.map(r=>[r.molecule_id,r])),[recommendation]);
  function invalidate(){
    setRecommendation(null);setDirty(true);setError(null);
  }
  function changeMode(next:Mode){
    invalidate();setMode(next);setLocked([]);
  }
  function toggleLock(id:string){
    invalidate();setLocked(previous=>previous.includes(id)?previous.filter(p=>p!==id):[...previous,id]);
    setSelected(previous=>previous.includes(id)?previous:[...previous,id]);
  }
  async function recommend(){
    setBusy(true);setError(null);
    try{
      const result=await mutate<Recommendation>(researchBase(study)+'/candidate-recommendations',{
        screening_artifact_id:source.artifact_id,snapshot_id:source.snapshot_id,objective,stage,k:Number(k),locked_ids:mode==='HYBRID'?locked:[],
      });
      if(!sameSelectionSource(source,result.payload.source))throw new Error('UNBOUND_RECOMMENDATION');
      setRecommendation(result);setSelected(restoreSelectedIds(result.payload.recommended_ids,candidates));setDirty(true);
    }catch(e){setError(errorKey(e));}finally{setBusy(false);}
  }
  async function save(){
    setBusy(true);setError(null);
    try{
      const result=await mutate<Decision>(researchBase(study)+'/selection-decisions',{
        screening_artifact_id:source.artifact_id,snapshot_id:source.snapshot_id,stage,mode,selected_ids:selected,
        ...(recommendation?{recommendation_id:recommendation.id}:{}),...(decision||baseId?{previous_decision_id:decision?.id??baseId}:{}),reason:reason.trim(),
      });
      if(!sameSelectionSource(source,result.payload.source))throw new Error('UNBOUND_DECISION');
      setDecision(result);setSelected(restoreSelectedIds(result.payload.selected_ids,candidates));setDirty(false);
    }catch(e){setError(errorKey(e));}finally{setBusy(false);}
  }
  function toggleSelected(id:string){
    if(recommendation&&mode==='RECOMMENDED')setMode('HYBRID');
    setSelected(previous=>previous.includes(id)?previous.filter(p=>p!==id):[...previous,id]);setDirty(true);
  }
  const override=!!recommendation&&(selected.length!==recommendation.payload.recommended_ids.length||selected.some(id=>!recommendation.payload.recommended_ids.includes(id)));
  const saveReady=mode==='MANUAL'||(countOK&&recommendation?.payload.status==='READY'&&selected.length<=Number(k)&&(!override||!!reason.trim()));
  return <div className="selection-editor">
    <dl className="selection-counts">
      <div><dt>{t('eligible')}</dt><dd>{candidates.filter(p=>p.screening_eligible).length}</dd></div>
      <div><dt>{t('editable')}</dt><dd>{candidates.filter(p=>p.screening_eligible&&p.optimization_editable).length}</dd></div><div><dt>{t('selected')}</dt><dd>{selected.length}</dd></div>
    </dl>
    <p className="selection-scope">{t(stage==='EARLY'?'earlyLimit':'lateLimit')}</p>
    <fieldset disabled={busy} className="selection-settings"><legend>{t('setup')}</legend>
      <label>{t('mode')}<select value={mode} onChange={e=>changeMode(e.target.value as Mode)}>
        <option value="MANUAL">{t('manual')}</option><option value="RECOMMENDED">{t('recommended')}</option><option value="HYBRID">{t('hybrid')}</option></select></label>
      {mode!=='MANUAL'&&<><label>{t('objective')}<select value={objective} onChange={e=>{invalidate();setObjective(e.target.value as Objective);}}>
        {Object.entries(objectives).map(([id,title])=><option key={id} value={id}>{t(title)}</option>)}</select></label>
        <label>{t('count')}<input type="number" min={0} max={total} step={1} value={k} onChange={e=>{invalidate();setK(e.target.value);}} aria-invalid={!countOK}/></label>
        <button className="selection-primary" disabled={!countOK} onClick={recommend}>{t(busy?'working':'recommend')}</button></>}
    </fieldset>
    {mode!=='MANUAL'&&!countOK&&<p role="alert">{t(locked.length>Number(k)?'invalidLocks':'invalidCount')}</p>}
    {recommendation?.payload.shortfall? <p role="status">{t('insufficient')} ({recommendation.payload.shortfall})</p>:null}
    <div className="selection-rows" aria-busy={busy}><h2>{t('results')}</h2>
      {candidates.length===0&&<p>{t('none')}</p>}
      {candidates.map(p=>{
        const id=p.molecule_id,selectable=canSelect(p,stage);
        const ranking=rankings.get(id),sensitivity=recommendation?.payload.robustness?.candidates.find(c=>c.molecule_id===id);
        const image=registeredDrawing(p.structure_2d_url);
        return <article className={'selection-row'+(selected.includes(id)?' is-selected':'')} key={id}>
          <div className="selection-row-main"><label className="parent-choice"><input type="checkbox" checked={selected.includes(id)} disabled={busy||!selectable||locked.includes(id)} aria-label={t('chooseRow')+' '+p.display_name} onChange={()=>toggleSelected(id)}/>
            <strong>{p.display_name}</strong></label>
            {image&&<img className="selection-structure" src={image} alt={t('structure')+' · '+p.display_name}/>}
            <span className={'selection-qual '+(selectable?'qualified':'')}>{t(!p.screening_eligible?'ineligible':p.optimization_editable?'editable':'unverified')}</span>
            {stage==='EVIDENCE_INFORMED'&&p.off_target_evidence?.status!=='QUALIFIED'&&<small>{reasonLabel('OFF_TARGET_EVIDENCE_UNQUALIFIED',language)}</small>}
            {mode==='HYBRID'&&<label className="selection-lock"><input type="checkbox" checked={locked.includes(id)} disabled={busy||!selectable} onChange={()=>toggleLock(id)}/>{t('lock')}</label>}
          </div>
          {ranking&&<p className="selection-reasons">{ranking.reason_codes.map(r=>reasonLabel(r,language)).join(' · ')}</p>}
          {!!p.scientific_limits?.length&&<p className="selection-reasons">{p.scientific_limits.map(code=>reasonLabel(code,language)).join(' · ')}</p>}
          <details><summary>{t('evidenceDetails')}</summary><p><b>InChIKey</b> <code>{p.full_inchikey}</code></p>
            <p><b>SMILES</b> <code>{p.canonical_isomeric_smiles}</code></p>
            {p.screening_eligible&&!p.optimization_editable&&<ParentEditReview study={study} molecule={id} inchikey={p.full_inchikey} onRegistered={refresh}/>}
            {!!p.aliases?.length&&<p>{language==='en'?'Aliases':'别名'} · {p.aliases.join(' · ')}</p>}
            {!!p.invalid_admet_endpoints?.length&&<p>{language==='en'?'Invalid ADMET endpoints':'无效 ADMET 端点'} · {p.invalid_admet_endpoints.join(' · ')}</p>}
            {Object.keys(p.metrics??{}).length?<ul>{Object.entries(p.metrics).map(([key,fact])=><li key={key}>
              {metricLabel(key,language)} · {fact.value!==null&&Number.isFinite(fact.value)?String(fact.value)+' '+fact.unit:t('notAvailable')}
              {fact.status&&fact.status!=='VALID'&&fact.status!=='QUALIFIED'&&<small> · {fact.status==='OUTSIDE_REPORTED_MODEL_DOMAIN'?(language==='en'?'Outside model domain':'超出模型适用范围'):fact.status==='MODEL_DOMAIN_UNVERIFIED'?reasonLabel(fact.status,language):t('notAvailable')}</small>}
            </li>)}</ul>:<p>{t('noMetrics')}</p>}
            {ranking?.front!=null&&<p>{t('pareto')} {ranking.front}</p>}
            {ranking?.nearest_selected&&<p>{t('neighbour')} {ranking.nearest_selected.tanimoto.toFixed(3)}</p>}
            {!!sensitivity&&!!recommendation?.payload.robustness?.scenario_count&&<p>{t('stableCount')} {sensitivity.selected_count}/{recommendation.payload.robustness.scenario_count}</p>}
            <details><summary>{t('provenance')}</summary><p>{t('scientificId')} <code>{id}</code></p>
              {[...(p.eligibility_reasons??[]),...(p.editability_reasons??[])].map((r,i)=><code key={i}>{r} </code>)}</details>
          </details>
        </article>;
      })}
    </div>
    <div className="selection-decision"><label>{t('selectReason')}<textarea rows={2} value={reason} disabled={busy} onChange={e=>{setReason(e.target.value);setDirty(true);}}/></label>
      <p>{t(selected.length?'noInference':'zero')}</p>
      {mode!=='MANUAL'&&!recommendation&&<p>{t('saveRequired')}</p>}
      {override&&!reason.trim()&&<p>{t('selectReason')}</p>}
      <button className="selection-primary" disabled={busy||!dirty||!saveReady} onClick={save}>{t(busy?'working':'save')}</button>
      <span role="status">{!dirty&&decision?t('saved'):t('pending')}</span>
      {!dirty&&decision&&selected.length>0&&<p><a className="research-link" href={'/syncraft/?'+new URLSearchParams({research:study,portfolioView:'portfolio',decision:decision.id}).toString()}>{language==='en'?'Open in optimization portfolio':'进入优化组合'} →</a></p>}
      {error&&<p role="alert">{t(error)} <button onClick={refresh}>{t('retry')}</button></p>}
      <details><summary>{t('provenance')}</summary><p>{t('snapshot')} <code>{source.snapshot_id}</code></p>
        {decision&&<p>{t('index')} <code>{decision.id}</code></p>}{recommendation&&<p>{t('recommended')} <code>{recommendation.id}</code></p>}</details>
    </div>
  </div>;
}
