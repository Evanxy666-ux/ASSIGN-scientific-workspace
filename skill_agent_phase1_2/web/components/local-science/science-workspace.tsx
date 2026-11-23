'use client';
import {useCallback,useEffect,useRef,useState} from 'react';
import {ApiError,explain,get,guidedText,post} from './api-client';
import {Chemistry,Rows} from './chemistry-view';
import {columns,fileKind,filePayload,matchedColumns,metric} from './science-types';
import type {Columns,SourceKind,Workspace,Translate} from './science-types';
import {Contacts} from './structure-view';
import {Fishing} from './fishing-view';
import type {View} from './navigation';
import {destination} from './navigation';
import {ReportDownload} from './report-download';
const htmlId=(s:string)=>encodeURIComponent(s);
function getPreference(key:string){return new URL(location.href).searchParams.get(key)||'';}
function preference(key:string,value:string){const url=new URL(location.href);if(value)url.searchParams.set(key,value);else url.searchParams.delete(key);history.replaceState(null,'',url);}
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
export default function ScienceWorkspace({study,en,admetAvailable,view}:{view:View;study:string;en:boolean;admetAvailable:boolean}){
  const base='/researches/'+htmlId(study)+'/cpu';
  const t:Translate=(z,a)=>en?a:z;
  const [data,setData]=useState<Workspace|null>(null),[error,setError]=useState<unknown>(null),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false);
  const [file,setFile]=useState<File|null>(null),[kind,setKind]=useState<SourceKind>('CSV'),[sourceId,setSource]=useState(''),[versionId,setVersion]=useState('');
  const [threshold,setThreshold]=useState('-5'),[mapping,setMapping]=useState<Columns>(matchedColumns([]));
  const running=useRef(false),seq=useRef(0),pending=useRef({signature:'',key:''});
  const reload=useCallback(async()=>{const n=++seq.current;const doc=await get<Workspace>(base+'/workspace');if(n===seq.current)setData(doc);return doc;},[base]);
  useEffect(()=>{setSource(getPreference('source'));setVersion(getPreference('version'));void reload().catch(setError);return ()=>{seq.current++;};},[reload]);
  const source=data?.sources.find(s=>s.id===sourceId)??data?.sources[0];
  const availableVersions=(data?.versions||[]).filter(v=>v.source_id===source?.id);
  const version=availableVersions.find(v=>v.id===versionId)??availableVersions[0];
  useEffect(()=>{if(source)setMapping(matchedColumns(source.headers||[]));},[source?.id]);
  function selectSource(id:string){setSource(id);setVersion('');preference('source',id);preference('version','');setNotice('');}
  function selectVersion(id:string){setVersion(id);preference('version',id);}
  async function submit(path:string,body:Record<string,unknown>,message:string):Promise<unknown> {
    if(running.current)return;
    running.current=true;setBusy(true);setNotice('');setError(null);
    const signature=path+JSON.stringify(body);
    if(signature!==pending.current.signature)pending.current={signature,key:crypto.randomUUID()};
    try{
      const result=await post<Record<string,unknown>>(base+path,body,pending.current.key);
      if(path==='/sources'&&typeof result.id==='string')selectSource(result.id);
      if(path==='/screenings'&&typeof result.id==='string')selectVersion(result.id);
      await reload();setNotice(message);pending.current={signature:'',key:''};return result;
    }catch(e){setError(e);try{await reload();}catch{/* Preserve the original action failure. */}}
    finally{setBusy(false);running.current=false;}
  }
  async function upload(){if(!file)return;setError(null);
    if(!file.size||file.size>1000000){setNotice(t('文件须为 1–1,000,000 字节。','Use a file between 1 and 1,000,000 bytes.'));return;}
    try{await submit('/sources',{filename:file.name,kind,content_base64:await filePayload(file)},t('原始文件已保存，可开始筛选。','Original file saved. Continue with screening.'));}catch(e){setError(e);}
  }
  function screen(){if(!source)return;
    const fields:Record<string,string|null>={};
    if(source.kind==='CSV')for(const c of columns){fields[c]=mapping[c]||null;}
    void submit('/screenings',{source_id:source.id,threshold:source.kind==='CSV'&&threshold.trim()?threshold.trim():null,columns:fields},t('筛选版本已保存。','Screening version saved.'));
  }
  const all=view==='overview'||view==='research';
  const screening=all||['candidates','nominations','syncraft','admet','reports'].includes(view);
  const intake=all||view==='candidates';
  const structural=all||view==='constructs'||view==='interactions';
  return <div className="science">
    {notice&&<p role="status" className="notice">{notice}</p>}
    {error!=null&&<p role="alert" className="error">{fieldError(error,en)} <button className="quiet" onClick={()=>{setError(null);void reload().catch(setError);}}>{t('刷新研究','Reload study')}</button></p>}
    {!data&&!error&&<p role="status">{t('正在读取科研记录…','Loading research records…')}</p>}
    {data&&<>
      {intake&&<section className="panel"><h2>{t('分子输入','Molecular inputs')}</h2>
        <form onSubmit={e=>{e.preventDefault();void upload();}}><label>{t('选择本地文件','Select local file')}<input type="file" accept=".csv,.smi,.smiles,.txt,.sdf" onChange={e=>{const f=e.target.files?.[0]??null;setFile(f);if(f)setKind(fileKind(f.name));}}/></label>
        <div className="inline"><label>{t('文件格式','File format')}<select value={kind} onChange={e=>setKind(e.target.value as SourceKind)}><option>CSV</option><option>SMILES</option><option>SDF</option></select></label>
        <button type="submit" disabled={!file||busy}>{t('保存原始文件','Save original file')}</button></div>
        <small>{kind==='SMILES'?t('每行 SMILES 和可选 Mol ID，以空白分隔。','One SMILES and optional whitespace-separated Mol ID per line.'):t('每个文件上限 1 MB、500 条记录。','Up to 1 MB and 500 records per file.')}</small></form>
        {source&&<><label>{t('已保存文件','Saved input')}<select value={source.id} onChange={e=>selectSource(e.target.value)}>{data.sources.map(s=><option key={s.id} value={s.id}>{s.filename} · {s.kind}</option>)}</select></label>
        <details><summary>{t('原件校验值','Original file checksum')}</summary><code>{source.sha256}</code></details>
        <form onSubmit={e=>{e.preventDefault();screen();}}><h3>{t('化学身份与筛选','Chemical identity and screening')}</h3>
        {source.kind==='CSV'&&<><div className="fields">{columns.map(c=><label key={c}>{({mol_id:'Mol ID',smiles:'SMILES',vina_docking_score:'Vina docking score',drugclip_score:'DrugCLIP score'})[c]}<select required={c==='mol_id'||c==='smiles'} value={mapping[c]} onChange={e=>setMapping({...mapping,[c]:e.target.value})}><option value="">{t('未指定','Unassigned')}</option>{source.headers.map(h=><option key={h} value={h}>{h}</option>)}</select></label>)}</div>
        <label>{t('严格 Vina 阈值','Strict Vina threshold')} <span className="sub">Vina docking score &lt;</span><input type="number" step="any" value={threshold} onChange={e=>setThreshold(e.target.value)} placeholder={t('留空保留全部','Leave blank for all records')}/></label></>}
        <button className="primary" disabled={busy||(source.kind==='CSV'&&(!mapping.smiles||!mapping.mol_id||!!threshold.trim()&&!mapping.vina_docking_score))}>{t('运行身份 QC 并保存筛选','Run identity QC and save screening')}</button></form></>}
      </section>}
      {screening&&!intake&&!version&&<p>{t('请先保存分子输入和筛选版本。','Save molecular input and a screening version first.')} <a href={destination('candidates',study)}>{t('打开筛选','Open screening')}</a></p>}
      {screening&&version&&<section className="panel"><h2>{t('筛选结果','Screening results')}</h2><label>{t('筛选版本','Screening version')}<select value={version.id} onChange={e=>selectVersion(e.target.value)}>{availableVersions.map((v,i)=><option key={v.id} value={v.id}>{v.threshold!=null?'Vina < '+v.threshold:t('全部记录','All records')} · {v.hit_count}/{v.row_count} · {v.id.slice(0,8)}</option>)}</select></label>
      <dl className="metrics">{[[t('原始行','Source rows'),version.row_count],[t('阈值命中','Threshold hits'),version.hit_count],[t('合格身份','Qualified identities'),version.unique_count],[t('异常行','Invalid rows'),version.error_count]].map(([k,v])=><div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
      {view!=='reports'&&<><Rows version={version} t={t}/><Chemistry view={view} key={version.id} admetAvailable={admetAvailable} base={base} admetResults={data.admet_results||[]} version={version} selections={data.selections} derivatives={data.derivatives} submit={submit} busy={busy} t={t}/></>}</section>}
      {(all||view==='evidence')&&<section className="panel"><h2>{t('合成示例证据','Synthetic example evidence')}</h2>{data.demo?<><p><strong>{t('合成示例','Simulated example')} · SIMULATED</strong></p><dl className="metrics"><div><dt>Predicted IC50-like (nM)</dt><dd>{metric(data.demo.predicted_ic50_like_nm)}</dd></div><div><dt>Binder probability</dt><dd>{metric(data.demo.binder_probability)}</dd></div></dl><small>{t('示例与本研究的候选分子分开保存。','The example is stored separately from study candidates.')}</small></>:<button disabled={busy} onClick={()=>void submit('/demo',{},t('已登记合成示例。','Synthetic example registered.'))}>{t('载入有来源的合成示例','Load verified synthetic example')}</button>}</section>}
      {structural&&<Contacts studyBase={base} data={data.contacts} submit={submit} busy={busy} t={t}/>}
      {!!data.failures?.length&&<section className="panel"><details><summary>{t('历史失败操作','Previous failed operations')} ({data.failures.length})</summary>
      <ul>{data.failures.map((f,i)=><li key={f.operation+':'+f.reason+':'+i} data-testid="saved-operation-failure"><strong>{({sources:t('导入原件','Import source'),screenings:t('保存筛选','Save screening'),selection:t('母体选择','Parent selection'),edits:t('编辑衍生物','Edit derivative'),contacts:t('结构接触','Structure contacts'),compare:t('接触比较','Compare contacts'),reports:t('保存报告','Save report'),'admet-results':t('读取 ADMET','Read ADMET'),'admet-predictions':t('计算 ADMET','Compute ADMET')} as Record<string,string>)[f.operation]||t('研究操作','Study action')}</strong> · {f.status==='FAILED'?t('失败','Failed'):f.status}
      <p>{guidedText(f.guidance,en)||fieldError(new ApiError(422,f.reason,undefined),en)}</p><code>{f.reason}</code></li>)}</ul></details></section>}
      {view==='target-fishing'&&<Fishing base={base} data={data} en={en} t={t}/>}
      {(all||view==='reports'||view==='evidence')&&<section className="panel"><h2>{t('科研报告','Research reports')}</h2><p>{t('按当前筛选版本保存研究快照。下载包内含逐文件 SHA-256 清单。','Save a research snapshot for the current screening version. The ZIP includes per-file SHA-256 hashes.')}</p>
      <button disabled={!version||busy} onClick={()=>version&&void submit('/reports',{version_id:version.id},t('报告快照已保存。','Report snapshot saved.'))}>{t('生成并保存报告','Generate and save report')}</button>
      {data.reports.map(r=><ReportDownload key={r.snapshot_id} row={r} base={base} en={en} t={t}/>)}
      </section>}
    </>}
  </div>;
}
