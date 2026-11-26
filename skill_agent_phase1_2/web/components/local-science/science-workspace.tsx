'use client';
import {useCallback,useEffect,useRef,useState} from 'react';
import type {ReactNode} from 'react';
import {ApiError,explain,get,guidedText,post} from './api-client';
import {SynCraft} from './syncraft-view';
import {DiscoveryWorkspace,ResearchReports} from './discovery-workspace';
import {BindingWorkspace} from './binding-workspace';
import {StudyOverview} from './binding-overview';
import {HistoricalEvidence,historicalPage} from './historical-evidence';
import type {HistoricalAssets} from './historical-evidence';
import {PublicStructures} from './public-structures';
import {MoleculeLibrary} from './molecule-library';
import {LiteratureWorkspace} from './literature-workspace';
import {AdmetWorkspace} from './admet-workspace';
import {PoseWorkspace} from './pose-workspace';
import {scopeKeys,useScopedSelection,useSearch,updateLocation} from './research-context';
import {Chemistry,Rows} from './chemistry-view';
import {columns,fileKind,filePayload,matchedColumns,metric} from './science-types';
import type {Columns,SourceKind,Workspace,Translate} from './science-types';
import {Contacts} from './structure-view';
import {Fishing} from './fishing-view';
import type {View} from './navigation';
import {contextEvent,contextToken,currentContext,destination,label} from './navigation';
import {ReportDownload} from './report-download';
const htmlId=(s:string)=>encodeURIComponent(s);
function fieldError(e:unknown,en:boolean) {
  if(e instanceof ApiError && guidedText(e.guidance,en))return guidedText(e.guidance,en);
  if(e instanceof ApiError && e.code){
    const t:Translate=(z,a)=>en?a:z;
    if(/^ADMET_/.test(e.code))return t('ADMET 来源、身份、单位或模型元数据未通过检查。','The ADMET source, identity, units or model metadata failed validation.');
    if(/CSV|HEADER|COLUMN/.test(e.code))return t('无法识别文件或列。请检查表头、编码和列对应关系。','Check the file encoding, headers and column mapping.');
    if(/RECORD|ROW_LIMIT|BATCH_SIZE/.test(e.code))return t('请将输入限制在每文件 500 条记录以内。','Use at most 500 input records per file.');
    if(/STEREO|ATOM|POCKET|CHAIN|CANONICAL|MAPPING/.test(e.code))return t('结构或编号与已登记来源不符。请核对所选输入。','Check the selected inputs, structure and numbering against their source.');
    if(/CAPABIL|TOOL|PLIP|ENVIRONMENT|DEPENDENCY/.test(e.code))return t('该工具尚未就绪，请核对本地科学工具页面。','This tool is unavailable. See Local tools for its environment requirements.');
    if(/COMPARAB|COVERAGE/.test(e.code))return t('两项分析缺少可比的映射或覆盖范围。','The two analyses have insufficient comparable mapping or coverage.');
  }
  return explain(e,en);
}
type StudyData=Workspace & {historical_assets?:HistoricalAssets;research_id:string;contact_comparisons:unknown[];
  fishing_handoffs:{id:string;version_id:string;state:string}[];
  fishing_returns:{id:string;version_id:string;mol_id?:string;provenance:string;source_sha256:string;binding_status:string}[]};
type Step={view:View;count:number;unit:string};
function Workflow({steps,study,t}:{steps:Step[];study:string;t:Translate}){
  return <section className="panel"><h2>{t('科研阶段与记录','Scientific stages and records')}</h2><ol className="workflow-list">{steps.map(step=><li key={step.view}><a href={destination(step.view,study)}>{label(step.view,t)}</a><span>{step.count} {step.unit}</span></li>)}</ol></section>;
}
function scopeChoice(source:string,version:string){
  const url=new URL(location.href);
  for(const [key,value] of [['source',source],['version',version]]){if(value)url.searchParams.set(key,value);else url.searchParams.delete(key);}
  for(const key of ['candidate','parent','derivative','reference','pose','construct','generation','proposal','mode','tab'])url.searchParams.delete(key);
  history.pushState(null,'',url);window.dispatchEvent(new Event(contextEvent));
}
export default function ScienceWorkspace({study,en,admetAvailable,view,children}:{view:View;study:string;en:boolean;admetAvailable:boolean;children?:ReactNode}){
  const base='/researches/'+htmlId(study)+'/cpu';
  const t:Translate=(z,a)=>en?a:z;
  const [data,setData]=useState<StudyData|null>(null),[error,setError]=useState<unknown>(null),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false);
  const [file,setFile]=useState<File|null>(null),[kind,setKind]=useState<SourceKind>('CSV');
  const [threshold,setThreshold]=useState('-5'),[mapping,setMapping]=useState<Columns>(matchedColumns([]));
  const running=useRef(false),seq=useRef(0),live=useRef(false),pending=useRef({signature:'',key:''});
  const search=useSearch(),query=new URLSearchParams(search),checked=useScopedSelection(study,base,search);
  const route=currentContext(),token=contextToken();
  useEffect(()=>{
    const onError=()=>setNotice(en?'Selection retained in this tab. Saving for reopening failed.':'当前标签页已保留选择，跨会话保存失败。');
    window.addEventListener('assign-context-write-error',onError);
    return ()=>window.removeEventListener('assign-context-write-error',onError);
  },[en]);
  const valid=useCallback(()=>live.current&&token===contextToken()&&currentContext().study===study,[study,token]);
  const reload=useCallback(async()=>{
    const n=++seq.current;
    try{
      const doc=await get<StudyData>(base+'/workspace');
      if(!valid()||n!==seq.current)return false;
      if(doc.research_id!==study)throw Error('WORKSPACE_CONTEXT_MISMATCH');
      setData(doc);return true;
    }catch(e){if(valid()&&n===seq.current){setData(null);setError(e);}return false;}
  },[base,study,valid]);
  useEffect(()=>{live.current=true;void reload();return()=>{live.current=false;seq.current++;};},[reload]);
  const linkedVersion=route.version?data?.versions.find(v=>v.id===route.version):undefined;
  const recentSelection=data?.selections.find(s=>data.versions.some(v=>v.id===s.version_id&&(!route.source||v.source_id===route.source)));
  const recentVersion=!route.source?data?.versions.find(v=>v.id===recentSelection?.version_id):undefined;
  const source=route.source?data?.sources.find(s=>s.id===route.source):
    route.version?data?.sources.find(s=>s.id===linkedVersion?.source_id):
    recentVersion?data?.sources.find(s=>s.id===recentVersion.source_id):data?.sources.length===1?data.sources[0]:undefined;
  const availableVersions=(data?.versions||[]).filter(v=>v.source_id===source?.id);
  const version=route.version?availableVersions.find(v=>v.id===route.version):(recentVersion??(availableVersions.length===1?availableVersions[0]:undefined));
  useEffect(()=>{
    if(!checked.ready||checked.issue||!version||!source||route.version||
       !['candidates','nominations','admet','literature','syncraft','constructs','interactions','reports','evidence','target-fishing'].includes(view))return;
    updateLocation({source:source.id,version:version.id},true);
  },[checked.ready,checked.issue,source?.id,version?.id,view,route.version]);
  const invalidScope=Boolean((route.source&&!source)||(route.version&&!version));
  useEffect(()=>{setMapping(matchedColumns(source?.headers||[]));},[source?.id]);
  async function submit(path:string,body:Record<string,unknown>,message:string):Promise<unknown>{
    if(running.current||!valid()||!data||invalidScope)return;
    running.current=true;setBusy(true);setNotice('');setError(null);
    const signature=path+JSON.stringify(body);
    if(signature!==pending.current.signature)pending.current={signature,key:crypto.randomUUID()};
    try{
      const result=await post<Record<string,unknown>>(base+path,body,pending.current.key);
      if(!valid())return;
      if(path==='/sources'||path==='/screenings'){
        if(typeof result.id!=='string')throw Error('MISSING_SAVED_RECORD_ID');
        scopeChoice(path==='/sources'?result.id:String(body.source_id),path==='/screenings'?result.id:'');
        return result;
      }
      if(!await reload()||!valid())return;
      setNotice(message);pending.current={signature:'',key:''};return result;
    }catch(e){if(valid()){await reload();if(valid())setError(e);}}
    finally{running.current=false;if(valid())setBusy(false);}
  }
  async function upload(){
    if(!file)return;
    setError(null);
    if(!file.size||file.size>1000000){setError(new ApiError(422,'INVALID_FILE_SIZE',null));return;}
    try{const content=await filePayload(file);if(valid())await submit('/sources',{filename:file.name,kind,content_base64:content},t('原始文件已保存。','Original file saved.'));}
    catch(e){if(valid())setError(e);}
  }
  function screen(){if(!source)return;
    const fields:Record<string,string|null>={};
    if(source.kind==='CSV')for(const c of columns){fields[c]=mapping[c]||null;}
    void submit('/screenings',{source_id:source.id,threshold:source.kind==='CSV'&&threshold.trim()?threshold.trim():null,columns:fields},t('筛选版本已保存。','Screening version saved.'));
  }
  const index=view==='overview'||view==='research';
  const workflow=view==='workflow',intake=view==='candidates',evidence=view==='evidence',reports=view==='reports';
  const chemistry=['candidates','nominations','syncraft','admet'].includes(view);
  const scoped=view==='constructs'||view==='interactions'||view==='literature'||chemistry||reports||evidence||view==='target-fishing';
  if(!data)return error?<p role="alert" className="error">{fieldError(error,en)} <button onClick={()=>{setError(null);void reload();}}>{t('刷新研究','Reload study')}</button></p>:<p role="status">{t('正在读取科研记录…','Loading research records…')}</p>;
  if(invalidScope)return <section className="panel" role="alert"><h2>{t('所选文件或筛选版本不属于此上下文','Input or screening version unavailable in this context')}</h2><p>{t('请重新选择此研究中的原始文件和版本。','Choose an input and version belonging to this study.')}</p><button onClick={()=>scopeChoice('','')}>{t('清除无效选择','Clear invalid selection')}</button></section>;
  if(!checked.ready)return <p role="status">{t('读取研究范围…','Loading research scope…')}</p>;
  if(checked.issue)return <section className="panel" role="alert"><p>{checked.issue==='CONTEXT_UNAVAILABLE'?t('无法核验研究选择。','Research selection could not be verified.'):t('所选身份不属于此研究范围。','Selected identity is unavailable in this research scope.')}</p><button onClick={()=>{if(checked.issue==='CONTEXT_UNAVAILABLE')location.reload();else updateLocation(Object.fromEntries([...scopeKeys,'generation','proposal','tab'].map(k=>[k,null])));}}>{t('重新载入研究','Reload study')}</button></section>;
  if(children!==undefined)return <>{children}</>;
  const steps:Step[]=[
    {view:'candidates',count:data.versions.length,unit:t('个筛选版本','screening versions')},
    {view:'nominations',count:data.selections.length,unit:t('条母体选择记录','parent selections')},
    {view:'interactions',count:data.contacts.length,unit:t('项结构分析','structure analyses')},
    {view:'admet',count:data.admet_results?.length??0,unit:t('份结果','results')},
    {view:'target-fishing',count:data.fishing_handoffs.length,unit:t('次交接','handoffs')},
    {view:'syncraft',count:new Set([...data.derivatives,...(data.ai_derivatives||[])].map(e=>e.child_identity_hash)).size,unit:t('条衍生记录','derivative records')},
    {view:'reports',count:data.reports.length,unit:t('份报告快照','report snapshots')}
  ];
  const selections=data.selections.filter(s=>s.version_id===version?.id),derivatives=data.derivatives.filter(d=>d.version_id===version?.id);
  const aiEdits=(data.ai_derivatives||[]).filter(e=>e.version_id===version?.id);
  const derivedCandidates=(data.derived_candidate_sources||[]).filter(e=>e.version_id===version?.id);
  const acceptedCount=new Set(aiEdits.map(e=>e.child_identity_hash)).size;
  const openEdit=(edit:typeof aiEdits[number])=>'/syncraft?'+new URLSearchParams({study,version:edit.version_id,parent:edit.parent_identity_hash,generation:edit.generation_id,proposal:edit.proposal_id}).toString();
  const models=(data.admet_results||[]).filter(r=>r.version_id===version?.id),savedReports=data.reports.filter(r=>r.version_id===version?.id);
  const returns=data.fishing_returns.filter(r=>r.version_id===version?.id);
  const next=!data.versions.length?'candidates':!data.selections.length?'nominations':!data.reports.length?'reports':'evidence';
  return <div className="science">
    {index&&<StudyOverview key={study} base={base} study={study} t={t} en={en}/>}
    {index&&<nav className="actions" aria-label={t('研究级科研操作','Research actions')}>
      <a href={destination('literature',study)}>{t('检索文献与参考物','Discover literature and references')}</a>
      <a href={destination('constructs',study)}>{t('搜索公开结构','Search public structures')}</a>
      <a href={destination('candidates',study)}>{t('导入研究分子','Import study molecules')}</a></nav>}
    {data.historical_assets&&historicalPage(data.historical_assets,view)&&<HistoricalEvidence data={data.historical_assets} view={view} study={study} t={t}/>}
    {view==='binding-predictions'&&<BindingWorkspace key={base} base={base} study={study} t={t} en={en}/>}
    {view==='literature'&&<DiscoveryWorkspace key={base} base={base} study={study} t={t}
      initialTab={query.get('tab')||undefined} initialRef={query.get('reference')||undefined} initialSubject={query.get('derivative')||query.get('candidate')||query.get('parent')||undefined}/>}
    {(view==='constructs'||(view==='interactions'&&query.has('publicPose')))&&<PublicStructures key={base} base={base} study={study} t={t} contactsOnly={view==='interactions'}/>}
    {view==='interactions'&&!query.has('publicPose')&&<a href={destination('constructs',study)}>{t('公开结构与构建体','Public structures and constructs')}</a>}
    {intake&&<MoleculeLibrary key={base} base={base} t={t} initialSubject={query.get('candidate')||undefined}/>}
    {reports&&<ResearchReports key={base} base={base} t={t}/>}
    {notice&&<p role="status" className="notice">{notice}</p>}
    {error!=null&&<p role="alert" className="error">{fieldError(error,en)}</p>}
    {index&&<details className="panel"><summary>{t('候选筛选工作流','Candidate screening workflow')}</summary><p>{t('原始筛选文件','Screening inputs')} {data.sources.length} · {t('筛选版本','Screening versions')} {data.versions.length} · {t('母体选择','Parent selections')} {data.selections.length}</p><Workflow study={study} steps={steps} t={t}/></details>}
    {workflow&&<><section className="panel"><h2>{t('研究概览','Study overview')}</h2>
      <dl className="metrics">{[[t('保存的原件','Saved inputs'),data.sources.length],[t('筛选版本','Screening versions'),data.versions.length],[t('母体选择','Parent selections'),data.selections.length],[t('报告快照','Report snapshots'),data.reports.length]].map(([name,value])=><div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
      <div className="actions"><a className="primary-link" href={destination(next,study)}>{label(next,t)} →</a>{version&&<><a href={destination('literature',study,{source:version.source_id,version:version.id,tab:'publications'})}>{t('文献结果','Publications')}</a><a href={destination('literature',study,{source:version.source_id,version:version.id,tab:'comparison',candidate:query.get('candidate')||selections[0]?.identity_hash||null,derivative:query.get('derivative')})}>{t('与参考物比较','Compare with references')}</a></>}<a href={destination('history',study)}>{t('查看研究历史','View study history')}</a></div>
    </section><Workflow study={study} steps={steps} t={t}/></>}
    {scoped&&!!data.sources.length&&<details open={!version} className="panel scope-panel"><summary>{t('当前数据范围','Current data scope')}{version&&' · '+(source?.filename||'')+' · '+version.unique_count+' '+t('个合格身份','qualified identities')}</summary><div className="fields">
      <label>{t('已保存文件','Saved input')}<select aria-label={t('已保存文件','Saved input')} disabled={busy} value={source?.id||''} onChange={e=>scopeChoice(e.target.value,'')}><option value="" disabled>{t('选择原始文件','Choose an input')}</option>{data.sources.map(s=><option value={s.id} key={s.id}>{s.filename} · {s.kind} · {s.id.slice(0,8)}</option>)}</select></label>
      {!!availableVersions.length&&<label>{t('筛选版本','Screening version')}<select aria-label={t('筛选版本','Screening version')} disabled={busy} value={version?.id||''} onChange={e=>scopeChoice(source!.id,e.target.value)}><option value="" disabled>{t('选择筛选版本','Choose a screening version')}</option>{availableVersions.map(v=><option key={v.id} value={v.id}>{v.threshold!=null?'Vina < '+v.threshold:t('全部记录','All records')} · {v.hit_count}/{v.row_count} · {v.id.slice(0,8)}</option>)}</select></label>}
    </div></details>}
    {scoped&&!intake&&!reports&&view!=='literature'&&view!=='interactions'&&!historicalPage(data.historical_assets,view)&&!version&&<p className="empty">{source&&availableVersions.length?t('请选择要审阅的筛选版本。','Choose a screening version to review.'):data.sources.length&&!source?t('请选择原始文件。','Choose a saved input.'):t('当前范围尚无筛选版本。','No screening version is available in this scope.')} <a href={destination('candidates',study)}>{t('打开候选筛选','Open candidate screening')}</a></p>}
{intake&&<details className="panel" open={!version}><summary>{t('分子输入与筛选设置','Molecular inputs and screening settings')}</summary>
        <form onSubmit={e=>{e.preventDefault();void upload();}}><label>{t('选择本地文件','Select local file')}<input type="file" accept=".csv,.smi,.smiles,.txt,.sdf" onChange={e=>{const f=e.target.files?.[0]??null;setFile(f);if(f)setKind(fileKind(f.name));}}/></label>
        <div className="inline"><label>{t('文件格式','File format')}<select value={kind} onChange={e=>setKind(e.target.value as SourceKind)}><option>CSV</option><option>SMILES</option><option>SDF</option></select></label>
        <button type="submit" disabled={!file||busy}>{t('保存原始文件','Save original file')}</button></div>
        <small>{kind==='SMILES'?t('每行 SMILES 和可选 Mol ID，以空白分隔。','One SMILES and optional whitespace-separated Mol ID per line.'):t('每个文件上限 1 MB、500 条记录。','Up to 1 MB and 500 records per file.')}</small></form>
        {source&&<>        <details><summary>{t('原件校验值','Original file checksum')}</summary><code>{source.sha256}</code></details>
        <form onSubmit={e=>{e.preventDefault();screen();}}><h3>{t('化学身份与筛选','Chemical identity and screening')}</h3>
        {source.kind==='CSV'&&<><div className="fields">{columns.map(c=><label key={c}>{({mol_id:'Mol ID',smiles:'SMILES',vina_docking_score:'Vina docking score',drugclip_score:'DrugCLIP score'})[c]}<select required={c==='mol_id'||c==='smiles'} value={mapping[c]} onChange={e=>setMapping({...mapping,[c]:e.target.value})}><option value="">{t('未指定','Unassigned')}</option>{source.headers.map(h=><option key={h} value={h}>{h}</option>)}</select></label>)}</div>
        <label>{t('严格 Vina 阈值','Strict Vina threshold')} <span className="sub">Vina docking score &lt;</span><input type="number" step="any" value={threshold} onChange={e=>setThreshold(e.target.value)} placeholder={t('留空保留全部','Leave blank for all records')}/></label></>}
        <button className="primary" disabled={busy||(source.kind==='CSV'&&(!mapping.smiles||!mapping.mol_id||!!threshold.trim()&&!mapping.vina_docking_score))}>{t('运行身份 QC 并保存筛选','Run identity QC and save screening')}</button></form></>}
      </details>}

    {view==='syncraft'&&version&&<SynCraft key={version.id} base={base} edits={aiEdits} version={version} selections={selections} derivatives={derivatives} admetResults={models} admetAvailable={admetAvailable} submit={submit} busy={busy} t={t} en={en}/>}
    {view==='literature'&&version&&<details className="panel"><summary>{t('历史筛选版本证据','Historical screening evidence')}</summary><LiteratureWorkspace key={version.id} base={base} study={study} version={version} edits={aiEdits} search={query} t={t}/></details>}
    {view==='admet'&&version&&<AdmetWorkspace key={version.id} base={base} study={study} version={version} edits={aiEdits} search={query} results={models} available={admetAvailable} submit={submit} busy={busy} t={t}/>}
    {chemistry&&view!=='syncraft'&&view!=='admet'&&version&&<section className="panel"><h2>{intake?t('筛选结果','Screening results'):label(view,t)}</h2>
      {intake&&<dl className="metrics">{[[t('原始行','Source rows'),version.row_count],[t('阈值命中','Threshold hits'),version.hit_count],[t('合格身份','Qualified identities'),version.unique_count],[t('异常行','Invalid rows'),version.error_count]].map(([k,v])=><div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>}
      <Chemistry view={view} key={version.id} admetAvailable={admetAvailable} base={base} admetResults={models} version={version} selections={selections} derivatives={derivatives} submit={submit} busy={busy} t={t}/>
      {intake&&<Rows version={version} t={t}/>}</section>}
    {intake&&version&&derivedCandidates.length>0&&<section className="panel"><h2>{t('衍生候选','Derived candidates')}</h2><p>{t('按母子关系单独登记，原始筛选统计保持冻结。','These lineage records are counted separately from the frozen input screening.')}</p>
      {aiEdits.filter(e=>derivedCandidates.some(d=>d.proposal_id===e.proposal_id)).map(e=><p key={e.proposal_id}><a href={openEdit(e)}>{e.child?.identity?.full_inchikey}</a></p>)}</section>}
    {(view==='constructs'||view==='interactions')&&!query.has('publicPose')&&version&&query.get('version')===version.id&&<PoseWorkspace versionRecord={version} selections={selections} edits={aiEdits} base={base} study={study} view={view} search={query} t={t}/>}
    {view==='interactions'&&!query.has('publicPose')&&<details className="panel"><summary>{t('本地结构文件与接触记录','Local structure files and contact records')}</summary><Contacts studyBase={base} data={data.contacts} comparisons={data.contact_comparisons} submit={submit} busy={busy} t={t}/></details>}
    {view==='target-fishing'&&version&&<Fishing key={version.id} versionId={version.id} base={base} data={data} en={en} t={t}/>}
    {evidence&&<><section className="panel"><h2>{t('所选版本的证据','Evidence for selected version')}</h2>
      {version&&source?<><p>{source.filename} · {t('筛选版本','Screening version')} {version.id.slice(0,8)}</p><ul className="evidence-list">
        <li><a href={destination('candidates',study)}>{t('分子身份与描述符','Molecular identity and descriptors')}</a><span>{version.unique_count} {t('个合格身份','qualified identities')} · RDKit</span><small>{t('原始文件 SHA-256','Source SHA-256')} <code>{source.sha256}</code></small></li>
        {selections.map((r,i)=><li key={'selection'+i}><a href={destination('nominations',study)}>{t('人工母体选择','Manual parent selection')}</a><span>{version.candidates.find(c=>c.identity_hash===r.identity_hash)?.mol_id||r.identity_hash}</span><small>{r.reason}</small></li>)}
        {derivatives.map((d,i)=><li key={'edit'+i}><a href={destination('syncraft',study)}>{t('化学编辑','Chemical edit')}</a><span>{d.rule} · {t('本地计算','Local computation')}</span><small><code>{d.child_identity_hash}</code></small></li>)}
        {aiEdits.map(e=><li key={e.proposal_id}><a href={openEdit(e)}>{t('AI 辅助分子改构','AI-assisted molecular edit')}</a><span>{e.child?.identity?.full_inchikey}</span><small>{e.proposal_provenance}</small></li>)}
        {models.map(m=><li key={m.id}><a href={destination('admet',study)}>ADMET · {m.model} {m.model_version}</a><span>{m.provenance}</span><small><code>{m.source_sha256}</code></small></li>)}
        {returns.map(r=><li key={r.id}><a href={destination('target-fishing',study)}>{t('靶点反钓回传','Target fishing return')} {r.mol_id}</a><span>{r.provenance} · {r.binding_status}</span><small><code>{r.source_sha256}</code></small></li>)}
        {savedReports.map(r=><li key={r.snapshot_id}><a href={destination('reports',study)}>{t('冻结的报告快照','Frozen report snapshot')}</a><small><code>{r.snapshot_id}</code></small></li>)}
      </ul></>:<p>{t('选择筛选版本后可查看其来源。','Select a screening version to inspect its evidence.')}</p>}</section>
      <section className="panel"><h2>{t('研究级结构证据','Study-level structural evidence')}</h2><p>{data.contacts.length} {t('项已登记的上传构象分析','registered uploaded-pose analyses')} · {data.contact_comparisons.length} {t('项比较','comparisons')}</p><a href={destination('interactions',study)}>{t('查看结构、编号映射与原件','Review structures, numbering and source artifacts')}</a></section>
      <section className="panel"><h2>{t('合成示例证据','Synthetic example evidence')}</h2>{data.demo?<><p><strong>{t('合成示例','Simulated example')} · {data.demo.provenance}</strong></p><dl className="metrics"><div><dt>Predicted IC50-like (nM)</dt><dd>{metric(data.demo.predicted_ic50_like_nm)}</dd></div><div><dt>Binder probability</dt><dd>{metric(data.demo.binder_probability)}</dd></div></dl><small>{t('示例与本研究的候选分子分开保存。','The example is stored separately from study candidates.')}</small></>:<button disabled={busy} onClick={()=>void submit('/demo',{},t('已登记合成示例。','Synthetic example registered.'))}>{t('载入有来源的合成示例','Load verified synthetic example')}</button>}</section></>}
    {reports&&version&&source&&<section className="panel"><h2>{t('已保存报告','Saved reports')}</h2>
      <p><strong>{source.filename}</strong> · {version.threshold==null?t('全部记录','All records'):'Vina < '+version.threshold} · {version.unique_count} {t('个合格身份','qualified identities')}</p>
      <dl className="metrics">{[[t('已选母体','Selected parents'),selections.length],[t('AI 衍生物','AI-derived identities'),acceptedCount],[t('ADMET 结果','ADMET results'),models.length]].map(([k,v])=><div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
      <button className="primary" disabled={busy} onClick={()=>void submit('/reports',{version_id:version.id},t('报告快照已保存。','Report snapshot saved.'))}>{t('生成并保存报告','Generate and save report')}</button>
      {!savedReports.length&&<p className="empty">{t('此筛选版本还没有报告快照。','No report snapshots for this screening version.')}</p>}
      {savedReports.map(row=><ReportDownload key={row.snapshot_id+en} row={row} base={base} en={en} t={t}/>)}</section>}
    {((workflow||evidence)&&!!data.failures?.length)&&<section className="panel"><details><summary>{t('研究级失败记录','Study-level failures')} ({data.failures.length})</summary>
      <ul>{data.failures.map((f,i)=><li key={i} data-testid="saved-operation-failure">{f.operation} · <code>{f.reason}</code><p>{guidedText(f.guidance,en)||fieldError(new ApiError(422,f.reason,undefined),en)}</p></li>)}</ul></details></section>}
  </div>;
}
