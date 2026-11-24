'use client';
import {useEffect,useRef,useState} from 'react';
import {explain,get,getFile,post} from './api-client';
import {filePayload,metric} from './science-types';
import {contextToken} from './navigation';
import type {Translate,Workspace} from './science-types';
type Returned={id:string;handoff_id:string;version_id:string;source_sha256:string;provenance:string;binding_status:string;row_count:number;records:{source_ordinal:number;source_rank?:string|number|null;model_pocket_identifier:string;score:number;target_accession_hint?:string;accession_status:string}[];issues:string[]};
type Handoff={id:string;research_id:string;mol_id:string;identity_hash:string;version_id:string;full_inchikey:string;sdf_sha256:string;manifest_sha256:string;state:string;returns:Returned[]};
const binding:Record<string,[string,string]>={MATCHED_USER_SUPPLIED:['已匹配用户提供的查询材料','Matched user-supplied query materials'],UNKNOWN:['查询归属未知','Unknown query attribution'],CONFLICT:['查询归属冲突','Conflicting query attribution']};
async function limited(file:File,limit:number){if(file.size===0||file.size>limit)throw Error('INVALID_FILE_SIZE');return filePayload(file);}
async function download(path:string,hash:string,name:string,active:()=>boolean){
  const response=await getFile(path),bytes=await response.arrayBuffer();
  const digest=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),v=>v.toString(16).padStart(2,'0')).join('');
  if(digest!==hash.toLowerCase())throw Error('CHECKSUM_MISMATCH');
  if(!active())return;
  const url=URL.createObjectURL(new Blob([bytes]));const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
export function Fishing({base,data,versionId,en,t}:{base:string;data:Workspace;versionId?:string;en:boolean;t:Translate}){
  const [items,setItems]=useState<Handoff[]|null>(null),[selected,setSelected]=useState(''),[input,setInput]=useState<File|null>(null),[receipt,setReceipt]=useState<File|null>(null),[source,setSource]=useState('USER_SUPPLIED'),[parent,setParent]=useState(''),[busy,setBusy]=useState(false),[error,setError]=useState<unknown>(null);
  const [generation,reload]=useState(0),lock=useRef(false),pending=useRef({signature:'',key:''});
  const endpoint=base+'/fishing/handoffs';
  const scope=useRef<string|null>(null);
  useEffect(()=>{scope.current=contextToken();return()=>{scope.current=null;};},[base,versionId]);
  const current=()=>scope.current!==null&&scope.current===contextToken();
  useEffect(()=>{let live=true;setItems(null);
    get<{items:Handoff[]}>(endpoint+(versionId?'?version_id='+encodeURIComponent(versionId):'')).then(r=>{if(live)setItems(r.items);}).catch(e=>{if(live)setError(e);});
    return()=>{live=false;};},[endpoint,generation,versionId]);
  const parents=data.versions.filter(v=>!versionId||v.id===versionId).flatMap(v=>v.candidates.filter(c=>data.selections.some(s=>s.version_id===v.id&&s.identity_hash===c.identity_hash)).map(c=>({value:v.id+':'+c.identity_hash,version:v.id,c})));
  const choice=parents.find(p=>p.value===parent)??parents[0];
  const scoped=(items??[]).filter(h=>h.research_id===data.research_id&&h.version_id===choice?.version&&h.identity_hash===choice?.c.identity_hash&&h.full_inchikey===choice?.c.identity.full_inchikey);
  const active=scoped.find(h=>h.id===selected)??scoped[0];
  function resetFiles(){setInput(null);setReceipt(null);setSource('USER_SUPPLIED');}
  async function perform(fn:()=>Promise<void>){if(lock.current||!current())return;lock.current=true;setBusy(true);setError(null);try{await fn();}catch(e){if(current())setError(e);}finally{lock.current=false;if(current())setBusy(false);}}
  async function write<T>(path:string,body:Record<string,string>){
    if(!current())throw Error('FISHING_CONTEXT_CHANGED');
    const signature=path+JSON.stringify(body);if(signature!==pending.current.signature)pending.current={signature,key:crypto.randomUUID()};
    const result=await post<T>(path,body,pending.current.key);if(!current())throw Error('FISHING_CONTEXT_CHANGED');pending.current={signature:'',key:''};reload(x=>x+1);return result;
  }
  const feedback=error instanceof Error&&error.message==='CHECKSUM_MISMATCH'?t('下载的原件与登记哈希不一致。','The download did not match its registered checksum.'):error instanceof Error&&error.message==='INVALID_FILE_SIZE'?t('CSV 需为非空文件。结果上限 1 MB，回执上限 16 KiB。','Select a nonempty CSV. The result limit is 1 MB and the receipt limit is 16 KiB.'):explain(error,en);
  return <section className="panel" data-testid="fishing-handoff" data-version={choice?.version} data-identity={choice?.c.identity_hash}><h2>{t('DrugCLIP 本地交接','Local DrugCLIP handoff')}</h2>
    <p>{t('从已保存的母体生成查询文件。在外部服务完成查询后，可在此登记原始返回文件。','Generate query files from a saved parent. After running the query externally, register the original return here.')}</p>
    {error!=null&&<p role="alert" className="error">{feedback} <button onClick={()=>{setError(null);reload(n=>n+1);}}>{t('重新读取','Reload')}</button></p>}
    {choice?<><label>{t('已保存的母体','Saved parent')}<select value={choice.value} disabled={busy} onChange={e=>{setParent(e.target.value);setSelected('');resetFiles();}}>{parents.map(p=><option key={p.value} value={p.value}>{p.c.mol_id} · {p.version.slice(0,8)} · {p.c.identity.full_inchikey}</option>)}</select></label>
    <button className="primary" disabled={busy} onClick={()=>void perform(async()=>{const result=await write<Handoff>(endpoint,{version_id:choice.version,identity_hash:choice.c.identity_hash});setSelected(result.id);})}>{t('准备交接文件','Prepare handoff files')}</button></>:<p>{t('请先在当前版本中保存母体。','Save a parent in the current screening version first.')}</p>}
    {items===null&&error===null&&<p role="status">{t('正在读取交接记录…','Loading handoffs…')}</p>}
    {choice&&items&&!active&&<p>{t('该版本的当前母体暂无交接记录。','No registered handoff for this parent in this version.')}</p>}
    {active&&<><label>{t('已登记交接','Saved handoff')}<select value={active.id} disabled={busy} onChange={e=>{setSelected(e.target.value);resetFiles();}}>{scoped.map(h=><option value={h.id} key={h.id}>{h.mol_id} · {h.id.slice(0,8)}</option>)}</select></label>
    <div className="actions"><button disabled={busy} onClick={()=>void perform(()=>download(endpoint+'/'+active.id+'/sdf',active.sdf_sha256,'query.sdf',current))}>{t('下载查询 SDF','Download query SDF')}</button><button disabled={busy} onClick={()=>void perform(()=>download(endpoint+'/'+active.id+'/manifest',active.manifest_sha256,'manifest.json',current))}>{t('下载交接清单','Download handoff manifest')}</button></div>
    <form key={active.id} onSubmit={e=>{e.preventDefault();if(!input)return;void perform(async()=>{await write(endpoint+'/'+active.id+'/returns',{filename:input.name,content_base64:await limited(input,1000000),source_kind:source,...(receipt?{receipt_base64:await limited(receipt,16384)}:{})});resetFiles();});}}>
    <label>{t('返回的原始 CSV','Returned original CSV')}<input required type="file" accept=".csv" onChange={e=>setInput(e.target.files?.[0]??null)}/></label>
    <label>{t('查询归属回执（可选 CSV）','Query attribution receipt (optional CSV)')}<input type="file" accept=".csv" onChange={e=>setReceipt(e.target.files?.[0]??null)}/></label>
    <label>{t('结果来源','Return source')}<select value={source} onChange={e=>setSource(e.target.value)}><option value="USER_SUPPLIED">{t('用户提供的外部结果','User-supplied external result')}</option><option value="SIMULATED">{t('合成示例','Simulated example')}</option></select></label>
    <button disabled={!input||busy}>{t('登记返回结果','Register returned result')}</button></form>
    {active.returns.filter(r=>r.version_id===active.version_id&&r.handoff_id===active.id).map(r=><article className="report" key={r.id} data-testid="fishing-return" data-provenance={r.provenance}><h3>{r.provenance==='SIMULATED'?t('合成示例','Synthetic example'):t('导入的外部结果','Imported external result')} · {r.row_count} {t('条记录','records')}</h3>
    <p>{binding[r.binding_status]?t(...binding[r.binding_status]):r.binding_status}</p>
    {!!r.issues.length&&<small>{r.issues.join(' · ')}</small>}
    <div className="table-wrap"><table><thead><tr><th>{t('来源排名','Source rank')}</th><th>{t('原始顺序','Source order')}</th><th>{t('结构或口袋','Structure or pocket')}</th><th>DrugCLIP score</th><th>{t('靶点线索','Target hint')}</th></tr></thead><tbody>{r.records.map(row=><tr key={row.source_ordinal}><td>{metric(row.source_rank)}</td><td>{row.source_ordinal}</td><td>{row.model_pocket_identifier}</td><td>{metric(row.score)}</td><td>{row.target_accession_hint||'—'}</td></tr>)}</tbody></table></div>
    <button disabled={busy} onClick={()=>void perform(()=>download(endpoint+'/'+active.id+'/returns/'+r.id+'/source',r.source_sha256,'returned.csv',current))}>{t('下载原始返回 CSV','Download original return CSV')}</button></article>)}
    </>}
    <p>{t('靶点反查提供待验证的靶点线索。','Target fishing produces target hypotheses for follow-up.')}</p>
  </section>;
}
