'use client';
import {useEffect,useRef,useState} from 'react';
import Link from 'next/link';
import {useSearch} from './research-context';
import {fishingSelection} from './fishing-selection';
import {explain,get,getFile,post} from './api-client';
import {filePayload,metric} from './science-types';
import {contextToken,destination} from './navigation';
import type {Translate,Workspace,Submit} from './science-types';
type Returned={id:string;handoff_id:string;version_id:string;source_sha256:string;provenance:string;binding_status:string;row_count:number;records:{source_ordinal:number;source_rank?:string|number|null;model_pocket_identifier:string;score:number;target_accession_hint?:string;accession_status:string}[];issues:string[]};
type Subject={id:string;name:string;role:'CANDIDATE'|'PARENT'|'DERIVATIVE';version_id:string;identity_hash:string;full_inchikey:string};
type Handoff={id:string;research_id:string;mol_id:string;identity_hash:string;version_id:string;full_inchikey:string;sdf_sha256:string;manifest_sha256:string;state:string;returns:Returned[]};
function PocketChart({result,t}:{result:Returned;t:Translate}){
  const rows=[...result.records].filter(r=>Number.isFinite(r.score)).sort((a,b)=>b.score-a.score||a.source_ordinal-b.source_ordinal).slice(0,20);
  if(!rows.length)return null;
  const low=Math.min(0,...rows.map(r=>r.score)),high=Math.max(0,...rows.map(r=>r.score));
  const x=(score:number)=>310+280*(score-low)/(high-low||1);
  const title=t('Top-20 预测口袋 · DrugCLIP 得分','Top 20 predicted pockets · DrugCLIP score');
  return <figure><svg data-research-figure="" role="img" aria-label={title} viewBox={'0 0 720 '+(50+rows.length*25)}>
    <title>{title}</title><text x="8" y="20">{title}</text>
    {rows.map((r,i)=><g key={r.source_ordinal} transform={'translate(0 '+(35+i*25)+')'}><title>{r.model_pocket_identifier}</title><text x="8" y="13" fontSize="12" fontFamily="Consolas, monospace">{i+1}. {Array.from(r.model_pocket_identifier).length>22?Array.from(r.model_pocket_identifier).slice(0,21).join('')+'…':r.model_pocket_identifier}</text><rect x={Math.min(x(0),x(r.score))} y="0" width={Math.max(1,Math.abs(x(r.score)-x(0)))} height="15" fill="#176c70"/><text x="600" y="13" fontSize="12">{metric(r.score)} · {r.target_accession_hint||'—'}</text></g>)}</svg>
    <figcaption>{result.provenance==='WORKFLOW_FIXTURE'?'WORKFLOW_FIXTURE · Workflow Validation Fixture · Not Live Off-Target Evidence':'TARGET_HYPOTHESES_ONLY'}</figcaption></figure>;
}
const binding:Record<string,[string,string]>={WORKFLOW_FIXTURE_BOUND:['已绑定流程验证示例（非实测脱靶证据）','Workflow fixture linked · no live off-target evidence'],MATCHED_USER_SUPPLIED:['已核验用户上传结果','Verified user upload'],UNKNOWN:['查询归属未知','Unknown query attribution'],CONFLICT:['查询归属冲突','Conflicting query attribution']};
async function limited(file:File,limit:number){if(file.size===0||file.size>limit)throw Error('INVALID_FILE_SIZE');return filePayload(file);}
async function download(path:string,hash:string|null,name:string,active:()=>boolean){
  const response=await getFile(path),bytes=await response.arrayBuffer();
  const digest=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),v=>v.toString(16).padStart(2,'0')).join('');
  if(digest!==(hash??response.headers.get('X-Content-SHA256'))?.toLowerCase())throw Error('CHECKSUM_MISMATCH');
  if(!active())return;
  const url=URL.createObjectURL(new Blob([bytes]));const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
import {FishingPanel} from './full-loop';

export function Fishing({base,data,versionId,en,t,submit}:{submit:Submit;base:string;data:Workspace;versionId?:string;en:boolean;t:Translate}){
  const [items,setItems]=useState<Handoff[]|null>(null),[selected,setSelected]=useState(''),[input,setInput]=useState<File|null>(null),[receipt,setReceipt]=useState<File|null>(null),[source,setSource]=useState('USER_SUPPLIED'),[parent,setParent]=useState(''),[busy,setBusy]=useState(false),[error,setError]=useState<unknown>(null);
  const [filter,setFilter]=useState(''),[order,setOrder]=useState('source');
  const [subjects,setSubjects]=useState<Subject[]>([]);
  const [generation,reload]=useState(0),lock=useRef(false),pending=useRef({signature:'',key:''});
  const [declared,declare]=useState(false);
  const endpoint=base+'/fishing/handoffs';
  const scope=useRef<string|null>(null);
  useEffect(()=>{scope.current=contextToken();return()=>{scope.current=null;};},[base,versionId]);
  const [reason,setReason]=useState('');
  const current=()=>scope.current!==null&&scope.current===contextToken();
  useEffect(()=>{let live=true;setItems(null);setSubjects([]);
    Promise.all([
      get<Subject[]>(endpoint+'/subjects'),
      get<{items:Handoff[]}>(endpoint+(versionId?'?version_id='+encodeURIComponent(versionId):'')),
    ]).then(([rows,result])=>{if(live){setSubjects(rows);setItems(result.items);}})
      .catch(e=>{if(live)setError(e);});
    return()=>{live=false;};},[endpoint,generation,versionId]);
  const query=new URLSearchParams(useSearch());
  const {available,subject:choice,scoped,active}=fishingSelection(
    subjects,items??[],data.research_id,versionId,query,parent,selected,
  );
  function resetFiles(){setInput(null);setReceipt(null);setSource('USER_SUPPLIED');}
  async function perform(fn:()=>Promise<void>){if(lock.current||!current())return;lock.current=true;setBusy(true);setError(null);try{await fn();}catch(e){if(current())setError(e);}finally{lock.current=false;if(current())setBusy(false);}}
  async function write<T>(path:string,body:Record<string,string|boolean>){
    if(!current())throw Error('FISHING_CONTEXT_CHANGED');
    const signature=path+JSON.stringify(body);if(signature!==pending.current.signature)pending.current={signature,key:crypto.randomUUID()};
    const result=await post<T>(path,body,pending.current.key);if(!current())throw Error('FISHING_CONTEXT_CHANGED');pending.current={signature:'',key:''};reload(x=>x+1);return result;
  }
  const feedback=error instanceof Error&&error.message==='CHECKSUM_MISMATCH'?t('下载的原件与登记哈希不一致。','The download did not match its registered checksum.'):error instanceof Error&&error.message==='INVALID_FILE_SIZE'?t('CSV 需为非空文件。结果上限 1 MB，回执上限 16 KiB。','Select a nonempty CSV. The result limit is 1 MB and the receipt limit is 16 KiB.'):explain(error,en);
  return <section className="panel" data-testid="fishing-handoff" data-version={choice?.version_id} data-identity={choice?.identity_hash}><h2>{t('第一步：生成查询分子 3D 构象（供 DrugCLIP 反钓）','1 · Prepare a 3D query for DrugCLIP')}</h2>
    <p>{t('选择初筛合格分子、已保存母体或衍生物生成 3D 查询文件，再登记返回数据及来源。','Choose a screened molecule, parent or derivative to generate a 3D query, then register the returned data and its source.')}</p>
    {error!=null&&<p role="alert" className="error">{feedback} <button onClick={()=>{setError(null);reload(n=>n+1);}}>{t('重新读取','Reload')}</button></p>}
    {choice?<><label>{t('查询分子','Query molecule')}<select value={choice.id} disabled={busy} onChange={e=>{setParent(e.target.value);setSelected('');resetFiles();}}>{(['CANDIDATE','PARENT','DERIVATIVE'] as const).map(role=><optgroup key={role} label={{CANDIDATE:t('初筛候选','Screened candidates'),PARENT:t('母体','Parents'),DERIVATIVE:t('衍生物','Derivatives')}[role]}>{available.filter(p=>p.role===role).map(p=><option key={p.id} value={p.id}>{p.name}（{({CANDIDATE:t('初筛候选','Candidate'),PARENT:t('母体','Parent'),DERIVATIVE:t('衍生物','Derivative')})[p.role]}）</option>)}</optgroup>)}</select></label>
    <button className="primary" disabled={busy} onClick={()=>void perform(async()=>{const result=await write<Handoff>(endpoint,{version_id:choice.version_id,identity_hash:choice.identity_hash,...(choice.role==='DERIVATIVE'?{derivative_id:choice.id}:{})});setParent(choice.id);setSelected(result.id);await download(endpoint+'/'+result.id+'/sdf',result.sdf_sha256,'query.sdf',current);})}>{t('生成并下载 3D 查询文件 (.sdf)','Generate and download 3D query (.sdf)')}</button></>:items&&<p>{t('请先运行筛选以登记合格分子。','Run screening to register an eligible molecule.')}</p>}
    {items===null&&error===null&&<p role="status">{t('正在读取交接记录…','Loading handoffs…')}</p>}
    {choice&&items&&!active&&<p>{t('当前分子尚无交接记录。','No handoff registered for this molecule.')}</p>}
    {active&&<><label>{t('已登记交接','Saved handoff')}<select value={active.id} disabled={busy} onChange={e=>{setSelected(e.target.value);resetFiles();}}>{scoped.map(h=><option value={h.id} key={h.id}>{h.mol_id} · {h.id.slice(0,8)}</option>)}</select></label>
    <div className="actions"><button disabled={busy} onClick={()=>void perform(()=>download(endpoint+'/'+active.id+'/sdf',active.sdf_sha256,'query.sdf',current))}>{t('下载查询 SDF','Download query SDF')}</button><button disabled={busy} onClick={()=>void perform(()=>download(endpoint+'/'+active.id+'/manifest',active.manifest_sha256,'manifest.json',current))}>{t('下载交接清单','Download handoff manifest')}</button><button disabled={busy} onClick={()=>void perform(()=>download(endpoint+'/'+active.id+'/package',null,'drugclip-handoff.zip',current))}>{t('下载 DrugCLIP 交接包','Download DrugCLIP handoff package')}</button></div>
    <details className="provenance-drawer"><summary>{t('数据溯源与校验哈希（点击展开）','Provenance and checksums')}</summary><code>{active.full_inchikey} · {active.sdf_sha256} · {active.manifest_sha256}</code></details>
    <h2 className="wizard-step">{t('第二步：上传 DrugCLIP 靶点反钓结果 (.csv)','2 · Upload DrugCLIP results (.csv)')}</h2>
    <form key={active.id} onSubmit={e=>{e.preventDefault();if(!input)return;void perform(async()=>{await write(endpoint+'/'+active.id+'/returns',{filename:input.name,content_base64:await limited(input,1000000),source_kind:source,declared_query:source==="USER_SUPPLIED"&&declared,...(receipt?{receipt_base64:await limited(receipt,16384)}:{})});resetFiles();});}}>
    <label>{t('返回的原始 CSV','Returned original CSV')}<input required type="file" accept=".csv" onChange={e=>{declare(false);setInput(e.target.files?.[0]??null)}}/></label>
    <details><summary>{t('高级选项 · 归属回执','Advanced · attribution')}</summary><label>{t('查询归属回执（可选 CSV）','Query attribution receipt (optional CSV)')}<input type="file" accept=".csv" onChange={e=>setReceipt(e.target.files?.[0]??null)}/></label></details>
    <label>{t('结果来源','Return source')}<select value={source} onChange={e=>setSource(e.target.value)}><option value="USER_SUPPLIED">{t('用户提供的外部结果','User-supplied external result')}</option><option value="WORKFLOW_FIXTURE">{t('流程验证示例 · WORKFLOW_FIXTURE','Workflow validation fixture · WORKFLOW_FIXTURE')}</option><option value="SIMULATED">{t('合成示例','Simulated example')}</option></select></label>
    {input&&source==='USER_SUPPLIED'&&<label><input type="checkbox" checked={declared} onChange={e=>declare(e.target.checked)}/>{t('我确认此文件对应所选查询分子。仅记录用户声明，不作服务商认证。','I confirm this result belongs to this query. User attribution only.')}</label>}
    <button disabled={!input||busy}>{t('登记返回结果','Register returned result')}</button></form>
    <FishingPanel key={active.id+generation} path={endpoint} t={t}/>
    {active.returns.filter(r=>r.version_id===active.version_id&&r.handoff_id===active.id).map(r=><article className="report" key={r.id} data-testid="fishing-return" data-provenance={r.provenance}><h3>{r.provenance==='WORKFLOW_FIXTURE'?'WORKFLOW_FIXTURE · '+t('流程验证示例','Workflow validation fixture'):r.provenance==='SIMULATED'?t('合成示例','Synthetic example'):t('导入的外部结果','Imported external result')} · {r.row_count} {t('条记录','records')}</h3>
    <p>{String(r.binding_status)==='USER_DECLARED_QUERY'?t('用户声明查询归属，未经服务商验签','User-declared attribution only'):binding[r.binding_status]?t(...binding[r.binding_status]):t('需核查结果归属','Check attribution')}</p>
    {!!r.issues.length&&<small>{r.issues.join(' · ')}</small>}
    <PocketChart result={r} t={t}/><div className="actions"><label>{t('过滤口袋或靶点','Filter pocket or target')}<input type="search" value={filter} onChange={e=>setFilter(e.target.value)}/></label><label>{t('排序','Order')}<select value={order} onChange={e=>setOrder(e.target.value)}><option value="source">{t('原始顺序','Source order')}</option><option value="score">{t('得分降序','Descending score')}</option></select></label></div><div className="table-wrap"><table><thead><tr><th>{t('来源排名','Source rank')}</th><th>{t('原始顺序','Source order')}</th><th>{t('结构或口袋','Structure or pocket')}</th><th>DrugCLIP score</th><th>{t('靶点线索','Target hint')}</th></tr></thead><tbody>{r.records.filter(row=>(row.model_pocket_identifier+' '+(row.target_accession_hint||'')).toLowerCase().includes(filter.trim().toLowerCase())).sort((a,b)=>order==='score'?b.score-a.score||a.source_ordinal-b.source_ordinal:a.source_ordinal-b.source_ordinal).map(row=><tr key={row.source_ordinal}><td>{metric(row.source_rank)}</td><td>{row.source_ordinal}</td><td>{row.model_pocket_identifier}</td><td>{metric(row.score)}</td><td>{row.target_accession_hint||'—'}</td></tr>)}</tbody></table></div>
    <button disabled={busy} onClick={()=>void perform(()=>download(endpoint+'/'+active.id+'/returns/'+r.id+'/source',r.source_sha256,'returned.csv',current))}>{t('下载原始返回 CSV','Download original return CSV')}</button></article>)}
    </>}
    {active&&choice?.role!=='DERIVATIVE'&&<form className="parent-decision" onSubmit={e=>{
      e.preventDefault();if(reason.trim())void submit('/selection',{version_id:active.version_id,identity_hash:active.identity_hash,reason:reason.trim()},t('已保存母体选择。','Parent selection saved.'));
    }}><h3>{t('综合本步结果，锁定最终母体','Select a parent for molecular design')} · {active.mol_id}</h3>
    <label>{t('选择依据','Rationale')}<textarea value={reason} maxLength={2000} onChange={e=>setReason(e.target.value)}/></label>
    <button disabled={busy||!reason.trim()}>{t('锁定最终母体','Save parent')}</button>
    {data.selections.some(row=>row.identity_hash===active.identity_hash&&row.version_id===active.version_id)&&<Link href={destination('syncraft',data.research_id,{version:active.version_id,parent:active.identity_hash,candidate:null,derivative:null})}>{t('已选定 · 去改构','Selected · Edit molecule')} →</Link>}</form>}
    <p>{t('靶点反查提供待验证的靶点线索。','Target fishing produces target hypotheses for follow-up.')}</p>
  </section>;
}
