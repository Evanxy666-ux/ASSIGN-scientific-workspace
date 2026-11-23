'use client';
import {useCallback,useEffect,useRef,useState} from 'react';
import {explain,get,getFile,post} from './api-client';
import {filePayload} from './science-types';
import type {Translate,Workspace} from './science-types';
type Returned={id:string;source_sha256:string;provenance:string;binding_status:string;row_count:number;records:{source_ordinal:number;source_rank?:string|number|null;model_pocket_identifier:string;score:number;target_accession_hint?:string;accession_status:string}[];issues:unknown[]};
type Handoff={id:string;mol_id:string;identity_hash:string;version_id:string;full_inchikey:string;sdf_sha256:string;manifest_sha256:string;state:string;returns:Returned[]};
const binding:Record<string,[string,string]>={MATCHED_USER_SUPPLIED:['已匹配用户提供的查询材料','Matched user-supplied query materials'],UNKNOWN:['归属未知','Unknown query attribution'],CONFLICT:['归属冲突','Conflicting query attribution']};
export function Fishing({base,data,en,t}:{base:string;data:Workspace;en:boolean;t:Translate}){
  const [items,setItems]=useState<Handoff[]|null>(null),[selected,setSelected]=useState(''),[input,setInput]=useState<File|null>(null),[receipt,setReceipt]=useState<File|null>(null),[source,setSource]=useState('USER_SUPPLIED'),[parent,setParent]=useState(''),[busy,setBusy]=useState(false),[error,setError]=useState<unknown>(null);
  const [generation,reload]=useState(0),lock=useRef(false),pending=useRef({signature:'',key:''});
  const endpoint=base+'/fishing/handoffs';
  useEffect(()=>{let live=true;get<{items:Handoff[]}>(endpoint).then(r=>{if(live)setItems(r.items);}).catch(e=>{if(live)setError(e);});return()=>{live=false;};},[endpoint,generation]);
  const parents=data.selections.flatMap(s=>{const v=data.versions.find(x=>x.id===s.version_id),c=v?.candidates.find(x=>x.identity_hash===s.identity_hash);return c&&v?[{value:v.id+':'+c.identity_hash,name:c.mol_id,version:v.id,identity:c.identity_hash,threshold:v.threshold}]:[];});
  const choice=parents.find(p=>p.value===parent)??parents[0];
  const active=items?.find(h=>h.id===selected)??items?.[0];
  async function perform(fn:()=>Promise<void>){if(lock.current)return;lock.current=true;setBusy(true);setError(null);try{await fn();}catch(e){setError(e);}finally{lock.current=false;setBusy(false);}}
  async function write<T>(path:string,body:Record<string,string>){
    const signature=path+JSON.stringify(body);if(signature!==pending.current.signature)pending.current={signature,key:crypto.randomUUID()};
    const result=await post<T>(path,body,pending.current.key);pending.current={signature:'',key:''};reload(x=>x+1);return result;
  }
  async function download(path:string,hash:string,name:string){
    const response=await getFile(path),bytes=await response.arrayBuffer();
    const digest=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),v=>v.toString(16).padStart(2,'0')).join('');
    if(digest!==hash.toLowerCase())throw Error('CHECKSUM_MISMATCH');
    const url=URL.createObjectURL(new Blob([bytes]));const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  const limited=useCallback(async(f:File)=>{if(f.size===0||f.size>1000000)throw Error('INVALID_FILE_SIZE');return filePayload(f);},[]);
  const feedback=error instanceof Error&&error.message==='CHECKSUM_MISMATCH'?t('下载的原件与登记哈希不一致。','The download did not match its registered checksum.'):error instanceof Error&&error.message==='INVALID_FILE_SIZE'?t('文件须为 1–1,000,000 字节。','Use a file between 1 and 1,000,000 bytes.'):explain(error,en);
  return <section className="panel"><h2>{t('DrugCLIP 本地交接','Local DrugCLIP handoff')}</h2>
    <p>{t('从已保存的母体生成查询文件。自行在外部服务完成查询后，将原始结果带回本研究。','Generate query files from a saved parent. Run the query at the external service and return the original results here.')}</p>
    {error!=null&&<p role="alert" className="error">{feedback} <button onClick={()=>{setError(null);reload(n=>n+1);}}>{t('重新读取','Reload')}</button></p>}
    {choice?<><label>{t('已保存的母体','Saved parent')}<select value={choice.value} onChange={e=>setParent(e.target.value)}>{parents.map(p=><option key={p.value} value={p.value}>{p.name} · {p.threshold===null?t('全部记录','All records'):'Vina < '+p.threshold}</option>)}</select></label>
    <button className="primary" disabled={busy} onClick={()=>void perform(async()=>{const result=await write<Handoff>(endpoint,{version_id:choice.version,identity_hash:choice.identity});setSelected(result.id);})}>{t('准备交接文件','Prepare handoff files')}</button></>:<p>{t('请先在“母体优选”中保存母体。','Save a parent in Parent prioritization first.')}</p>}
    {items===null&&error===null&&<p role="status">{t('正在读取交接记录…','Loading handoffs…')}</p>}
    {active&&<><label>{t('已登记交接','Saved handoff')}<select value={active.id} onChange={e=>{setSelected(e.target.value);setInput(null);setReceipt(null);}}>{items?.map(h=><option value={h.id} key={h.id}>{h.mol_id} · {h.full_inchikey}</option>)}</select></label>
    <div className="actions"><button disabled={busy} onClick={()=>void perform(()=>download(endpoint+'/'+active.id+'/sdf',active.sdf_sha256,'query.sdf'))}>{t('下载查询 SDF','Download query SDF')}</button><button disabled={busy} onClick={()=>void perform(()=>download(endpoint+'/'+active.id+'/manifest',active.manifest_sha256,'manifest.json'))}>{t('下载交接清单','Download handoff manifest')}</button></div>
    <form key={active.id} onSubmit={e=>{e.preventDefault();if(!input)return;void perform(async()=>{await write(endpoint+'/'+active.id+'/returns',{filename:input.name,content_base64:await limited(input),source_kind:source,...(receipt?{receipt_base64:await limited(receipt)}:{})});});}}>
    <label>{t('返回的原始 CSV','Returned original CSV')}<input required type="file" accept=".csv" onChange={e=>setInput(e.target.files?.[0]??null)}/></label>
    <label>{t('查询归属回执（可选 CSV）','Query attribution receipt (optional CSV)')}<input type="file" accept=".csv" onChange={e=>setReceipt(e.target.files?.[0]??null)}/></label>
    <label>{t('结果来源','Return source')}<select value={source} onChange={e=>setSource(e.target.value)}><option value="USER_SUPPLIED">{t('用户提供的外部结果','User-supplied external result')}</option><option value="SIMULATED">{t('合成示例','Simulated example')}</option></select></label>
    <button disabled={!input||busy}>{t('登记返回结果','Register returned result')}</button></form>
    {active.returns.map(r=><article className="report" key={r.id}><h3>{binding[r.binding_status]?t(...binding[r.binding_status]):r.binding_status}</h3><p>{r.row_count} {t('条记录','records')} · {r.provenance}</p>
    <button disabled={busy} onClick={()=>void perform(()=>download(endpoint+'/'+active.id+'/returns/'+r.id+'/source',r.source_sha256,'returned.csv'))}>{t('下载原始返回 CSV','Download original return CSV')}</button>
    <div className="table-wrap"><table><thead><tr><th>{t('来源排名','Source rank')}</th><th>{t('原始顺序','Source order')}</th><th>{t('结构或口袋','Structure or pocket')}</th><th>{t('分数','Score')}</th><th>{t('靶点线索','Target hint')}</th></tr></thead><tbody>{r.records.map(row=><tr key={row.source_ordinal}><td>{row.source_rank??"—"}</td><td>{row.source_ordinal}</td><td>{row.model_pocket_identifier}</td><td>{row.score??'—'}</td><td>{row.target_accession_hint||'—'}</td></tr>)}</tbody></table></div></article>)}
    </>}
    <p>{t('靶点反钓提供候选靶点线索。脱靶预测和通路注释需要相应的科学证据与计算环境。','Target fishing identifies target hypotheses. Off-target predictions and pathway annotations require separate evidence and configured tools.')}</p>
  </section>;
}
