'use client';
import {useEffect,useRef,useState} from 'react';
import {api,mutate,ApiError} from '@/lib/platform-api';
import {uploadCsv} from './research-actions';
import {ScientificPreflight} from './scientific-preflight';

type Options={headers:string[];row_count:number;structures:{id:string;external_id:string;filename:string|null;ordinal:number;title:string|null}[]};
type Result={row_count:number;unique_count:number;preview_sha256:string;batch_id?:string;scope_revision?:string|null;excluded_row_count?:number;original_source?:{original_rows:number;matched_rows:number}|null;rows:{row:number;line:number;molecule_id:string;errors:string[];representative_row?:number}[]};
type Source={id:string;filename:string;created_at:string};
type Saved=Options&{scope_revision?:string|null;request:null|{start_row:number;end_row:number|null;columns:{molecule_id:string;smiles?:string;target?:string};structures:Record<number,string>;vina_below?:string;original_source_id?:string};result:Result|null};
const errors:Record<string,[string,string]>={
  PREPARATION_REVISION_CHANGED:['本研究选区已更新，请重新打开原件并核对筛选条件。','The study scope changed. Reopen the source and check its filter.'],
  ROW_SHAPE:['列数不符','Unexpected column count'],MOLECULE_ID:['缺少或超长分子编号','Invalid molecule ID'],
  STRUCTURE_NEEDED:['请选择对应的结构记录','Select the matching structure record'],
  TARGET_MISMATCH:['靶点不符','Target mismatch'],UNDEFINED_STEREO:['立体化学未确定','Unspecified stereochemistry'],
  INVALID_SMILES:['SMILES 无法解析','Invalid SMILES'],STRUCTURE_CONFLICT:['提供的结构不一致','Conflicting structures'],
  AMBIGUOUS_SOURCE_ID:['同一来源编号对应不同身份','Conflicting structures for one source ID'],
  INVALID_SOURCE_SCORE:['原始分值不是有限数值','Invalid source score'],
  SUBSET_SOURCE_ROWS_DIFFER:['与原始表按此阈值筛出的行不一致，请核查原件。','Rows differ from the original filtered at this threshold.'],
  SUBSET_SOURCE_COLUMNS_DIFFER:['原始表与子集列不一致。','The original and subset columns differ.'],
  SUBSET_ORIGINAL_ROW_UNVERIFIABLE:['原始表含无法验证的行或分值。','An original row or score cannot be verified.'],
  SUBSET_NEEDS_DISTINCT_ORIGINAL_AND_FILTER:['请选择独立原始表并填写本研究阈值。','Choose a separate original and enter the study threshold.'],
  VINA_COLUMN_REQUIRED:['筛选需要 vina_docking_score 列。','Filtering requires a vina_docking_score column.'],
  TARGET_FISHING_USE_HANDOFF:['这是靶点探索返回表，请在靶点探索页回传。','Import this Target Fishing return on the target fishing page.'],
  SELECTION_REQUIRES_ORIGINAL_SCREEN_FILES:['这是已保存的筛选名单，请用多文件导入同时提供原始初筛表。','Import this saved selection with its original screening files using the multi-file importer.'],
  SCREENING_BATCH_LIMIT_1000:['每次最多核验 1,000 行，请分批导入。','Review up to 1,000 source rows per batch.']
};

export function MappedScreeningImport({study,target,en}:{study:string;target:string;en:boolean}){
  const [source,setSource]=useState(''),[opts,setOpts]=useState<Options|null>(null);
  const [id,setId]=useState(''),[smiles,setSmiles]=useState(''),[targetCol,setTargetCol]=useState('');
  const [links,setLinks]=useState<Record<number,string>>({}),[result,setResult]=useState<Result|null>(null);
  const [startRow,setStartRow]=useState(1),[endRow,setEndRow]=useState(1);
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[page,setPage]=useState(0);
  const [sources,setSources]=useState<Source[]>([]),[vina,setVina]=useState(''),[original,setOriginal]=useState('');
  const sequence=useRef(0);
  const scopeRevision=useRef<string|null>(null);
  const label=(code:string)=>errors[code]?.[en?1:0]??(en?'Review the source and field mapping.':'请核对原始文件、字段与结构。');
  async function perform(action:()=>Promise<void>){setBusy(true);setError('');try{await action();}catch(e){setError(label(e instanceof ApiError?e.detailCode??'':''));}finally{setBusy(false);}}
  function readOptions(key:string){return api<Options>('/researches/'+study+'/screening-sources/'+key);}
  const indexPath='/researches/'+encodeURIComponent(study)+'/screening-sources';
  function applySource(key:string,data:Saved){
    const mapping=data.request?.columns;
    scopeRevision.current=data.scope_revision??null;
    setSource(key);setOpts(data);setLinks(data.request?.structures??{});setResult(data.result);
    setStartRow(data.request?.start_row??1);setEndRow(data.request?.end_row??Math.min(data.row_count,1000));
    setId(mapping?.molecule_id??data.headers.find(h=>h.toLowerCase()==='mol_id')??'');
    setSmiles(mapping?mapping.smiles??'':data.headers.find(h=>h.toLowerCase()==='smiles')??'');
    setTargetCol(mapping?mapping.target??'':data.headers.find(h=>['target_accession','uniprot_accession'].includes(h.toLowerCase()))??'');
    setVina(data.request?.vina_below??'');setOriginal(data.request?.original_source_id??'');setPage(0);
  }
  async function openSource(key:string){
    const n=++sequence.current;
    const url=new URL(location.href);
    if(key)url.searchParams.set('source',key);else url.searchParams.delete('source');
    history.replaceState(history.state,'',url);
    setSource(key);setOpts(null);setResult(null);
    if(!key)return;
    const data=await api<Saved>(indexPath+'/'+encodeURIComponent(key)+'/review');
    if(sequence.current===n)applySource(key,data);
  }
  useEffect(()=>{
    const controller=new AbortController();const n=++sequence.current;
    setSource('');setSources([]);setOpts(null);setResult(null);setError('');
    api<{items:Source[]}>(indexPath,{signal:controller.signal}).then(async data=>{
      if(controller.signal.aborted||sequence.current!==n)return;
      setSources(data.items);
      const requested=new URLSearchParams(location.search).get('source');
      const item=requested?data.items.find(s=>s.id===requested):data.items.length===1?data.items[0]:null;
      if(item)await openSource(item.id);
    }).catch(()=>{if(!controller.signal.aborted)setError(en?'Could not restore the saved source.':'未能恢复已保存的初筛文件。');});
    return ()=>{controller.abort();sequence.current++;};
  // Preserve in-progress field edits when switching the interface language.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  },[indexPath]);
  async function load(file:File){
    const {id:key}=await uploadCsv(study,file);
    const list=await api<{items:Source[]}>(indexPath);
    setSources(list.items);await openSource(key);
  }
  async function addSdf(file:File){
    if(!file.size||file.size>1000000)throw Error();
    let bin='';const bytes=new Uint8Array(await file.arrayBuffer());
    for(let i=0;i<bytes.length;i+=32768)bin+=String.fromCharCode(...bytes.subarray(i,i+32768));
    const body={research_id:study,filename:file.name,media_type:'chemical/x-mdl-sdfile',content_base64:btoa(bin)};
    const pin=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(JSON.stringify(body)));
    await mutate('/inputs',body,'sdf-'+Array.from(new Uint8Array(pin),v=>v.toString(16).padStart(2,'0')).join(''));
    setOpts(await readOptions(source));
  }
  async function review(confirm=false){
    if(!id||!source||(vina.trim()&&!Number.isFinite(Number(vina))))return;
    const automatic=Boolean(vina.trim());
    const r=await mutate<Result>(automatic?'/researches/'+study+'/screening-versions':'/imports/drugclip/screening',{research_id:study,source_input_id:source,target_accession:target,
      columns:{molecule_id:id,smiles:smiles||null,target:targetCol||null},structures:links,start_row:startRow,end_row:endRow,
      ...(vina.trim()?{vina_below:vina.trim()}:{}),...(original?{original_source_id:original}:{}),
      ...(automatic?{expected_revision:scopeRevision.current}:confirm?{confirm_preview_sha256:result?.preview_sha256}:{})});
    if(automatic)scopeRevision.current=r.scope_revision??null;setResult(r);setPage(0);
    if(r.batch_id)window.dispatchEvent(new Event('research-workflow-updated'));
  }
  function col(label:string,value:string,change:(s:string)=>void){return <label>{label}<select value={value}
    onChange={e=>{change(e.target.value);setResult(null);}}><option value="">—</option>{opts?.headers.map(h=><option key={h}>{h}</option>)}</select></label>;}
  return <fieldset className="selection-settings" disabled={busy}><legend>{en?'Screening and structure review':'初筛文件与结构核验'}</legend>
    {sources.length>0&&<label>{en?'Saved screening files':'已上传的初筛文件'}<select value={source} onChange={e=>void perform(()=>openSource(e.target.value))}>
      <option value="">{en?'Select a source':'选择原件'}</option>{sources.map(s=><option key={s.id} value={s.id}>{s.filename} · {new Date(s.created_at).toLocaleString(en?'en':'zh-CN')}</option>)}</select></label>}
    <label>{en?'Initial screening CSV':'初筛 CSV'}<input type="file" accept=".csv,text/csv" onChange={e=>{const f=e.target.files?.[0];if(f)void perform(()=>load(f));}}/></label>
    {opts&&<><p>{target} · {opts.row_count} {en?'source rows':'行来源数据'}</p>
      {opts.row_count>1000&&<><label>{en?'First source record':'起始记录'}<input type="number" value={startRow} min={1} max={opts.row_count} onChange={e=>{setStartRow(+e.target.value);setLinks({});setResult(null);setPage(0);}}/></label>
        <label>{en?'Last source record (up to 1,000 per review)':'末条记录（每批最多 1,000 条）'}<input type="number" value={endRow} min={startRow} max={opts.row_count} onChange={e=>{setEndRow(+e.target.value);setLinks({});setResult(null);setPage(0);}}/></label></>}
      {col(en?'Molecule ID column':'分子编号列',id,setId)}{col(en?'SMILES column':'SMILES 列',smiles,setSmiles)}
      {col(en?'Target accession column (if supplied)':'靶点 accession 列（如有）',targetCol,setTargetCol)}
      {opts.headers.some(h=>h.trim().toLowerCase()==='vina_docking_score')&&<label>{en?'Vina score strictly below':'Vina 分值严格小于'}<input type="number" step="any" value={vina} onChange={e=>{setVina(e.target.value);setResult(null);}} onBlur={()=>{if(vina.trim()&&!result?.batch_id)void perform(review);}} onKeyDown={e=>{if(e.key==='Enter')e.currentTarget.blur();}}/></label>}
      {sources.length>1&&<label>{en?'Verify against an uploaded original (optional)':'关联核验另一份原始表（可选）'}<select value={original} onChange={e=>{setOriginal(e.target.value);setResult(null);}}>
        <option value="">{en?'Use this source alone':'仅使用当前原件'}</option>{sources.filter(s=>s.id!==source).map(s=><option key={s.id} value={s.id}>{s.filename}</option>)}</select></label>}
      <label>{en?'Add SDF for explicit row matching':'补充 SDF，按来源行关联结构'}<input type="file" accept=".sdf" onChange={e=>{const f=e.target.files?.[0];if(f)void perform(()=>addSdf(f));}}/></label>
      {vina.trim()&&id&&!result?.preview_sha256&&<button type="button" onClick={()=>void perform(review)}>{en?'Apply screening settings':'应用筛选条件'}</button>}
      {!vina.trim()&&id&&<details><summary>{en?'Import without a Vina filter':'无 Vina 阈值的导入'}</summary>
        <button type="button" onClick={()=>void perform(review)}>{en?'Check identities':'核验分子身份'}</button>
        {result?.preview_sha256&&result.unique_count>0&&!result.batch_id&&
          <button type="button" onClick={()=>void perform(()=>review(true))}>{en?'Register qualified identities':'登记合格身份'}</button>}
      </details>}</>}
    {result&&<><p role="status">{result.unique_count} {en?'distinct qualified molecular identities':'个不同的合格结构身份'} · {result.rows.filter(r=>r.errors.length).length} {en?'rows on hold':'行待处理'}</p>
      {Boolean(result.excluded_row_count)&&<p>{en?'Excluded by this filter':'本次条件排除'} · {result.excluded_row_count}</p>}
      {result.original_source&&<p>{en?'Verified subset':'已核验子集'} · {result.original_source.matched_rows} / {result.original_source.original_rows}</p>}
      <table><thead><tr><th>{en?'CSV line':'文件行'}</th><th>{en?'Molecule':'分子'}</th><th>{en?'Review':'核验'}</th></tr></thead>
        <tbody>{result.rows.slice(page*20,(page+1)*20).map(r=><tr key={r.row}><td>{r.line}</td><td>{r.molecule_id}</td><td>
          {r.errors.length?r.errors.map(label).join(' · '):r.representative_row===r.row?(en?'Qualified':'合格'):(en?'Duplicate identity':'重复身份')}
          {r.errors.includes('STRUCTURE_NEEDED')&&<select aria-label={en?'Matching structure':'对应结构'} value={links[r.row]??''} onChange={e=>{
            const next={...links};if(e.target.value)next[r.row]=e.target.value;else delete next[r.row];setLinks(next);setResult({...result,batch_id:undefined,preview_sha256:''});
          }}><option value="">—</option>{opts?.structures.map(s=><option value={s.id} key={s.id}>{s.filename??s.external_id} · {s.ordinal} {s.title}</option>)}</select>}
        </td></tr>)}</tbody></table>
      {result.rows.length>20&&<div><button disabled={!page} onClick={()=>setPage(page-1)}>←</button> {page+1}/{Math.ceil(result.rows.length/20)} <button disabled={(page+1)*20>=result.rows.length} onClick={()=>setPage(page+1)}>→</button></div>}
      {result.batch_id&&<ScientificPreflight study={study} batch={result.batch_id} en={en} onRevision={r=>{scopeRevision.current=r;}}/>}</>}
    {error&&<p role="alert">{error}</p>}
  </fieldset>;
}
