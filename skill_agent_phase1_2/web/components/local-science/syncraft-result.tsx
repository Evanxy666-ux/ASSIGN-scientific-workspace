'use client';
import {useRef,useState} from 'react';
import {ApiError,post} from './api-client';
import type {Generation,Proposal} from './ai-editing';
import type {Candidate,Translate,Report} from './science-types';
import {ReportDownload} from './report-download';
import {useRecord} from './syncraft-data';
import {AdmetComparison} from './syncraft-admet';

type Value=string|number|null;
type Property={key:string;label:string;unit:string;parent:Value;derivative:Value;delta:Value};
type Edit={before:Value;after:Value;kind:string};
type Detail={research_id:string;version_id:string;generation_id:string;proposal_id:string;parent_identity_hash:string;child_inchikey:string;artifact_sha256:string;candidate_registered:boolean;
 alignment:{status:string;reason?:string;mapped_atoms?:number;parent_svg:string;child_svg:string};properties:Property[];
 edits:{atoms:(Edit&{map_id:number})[];bonds:(Edit&{maps:number[]})[]};validation:{check:string;status:string;source:string}[];
 interpretation:{objective:string;goal:{status:string;descriptor?:string};affinity:string;experimental_activity:string};
 evidence:{response_model:string;rdkit_version:string;proposal_provenance:string;execution_method:string;raw_http_response:string;usage?:{total_tokens?:number}}};
const display=(v:Value,digits=6)=>typeof v==='number'?Intl.NumberFormat('en',{useGrouping:false,maximumFractionDigits:digits}).format(v):v??'—';
function delta(v:Value,digits=6){return (typeof v==='number'&&v>0?'+':'')+display(v,digits);}
const short:Record<string,string>={MW:'MW',cLogP:'cLogP',TPSA:'TPSA',QED:'QED'};
function editLabel(kind:string,t:Translate){return ({ADDED:t('新增','Added'),MODIFIED:t('修改','Modified'),DELETED:t('删除','Deleted')} as Record<string,string>)[kind]??kind;}
function EditList({d,t}:{d:Detail;t:Translate}){
  const atoms=d.edits.atoms.filter(a=>a.kind!=='NEIGHBOR');
  return <div className="sc-edit-list">{atoms.map(a=><span key={a.map_id} className={a.kind}><b>{t('原子','Atom')} {a.map_id}</b> {display(a.before)} → {display(a.after)}</span>)}{d.edits.bonds.map(b=><span key={b.maps.join('-')} className={b.kind}><b>{t('键','Bond')} {b.maps.join('–')}</b> {display(b.before)} → {display(b.after)}</span>)}</div>;
}
function Properties({d,t}:{d:Detail;t:Translate}){
  return <div className="table-wrap" data-testid="descriptor-comparison"><table><thead><tr>{[t('描述符','Descriptor'),t('母体','Parent'),t('衍生物','Derivative'),'Δ',t('单位','Unit')].map(n=><th key={n}>{n}</th>)}</tr></thead>
  <tbody>{d.properties.map(r=><tr key={r.key}><th scope="row">{r.label}</th><td>{display(r.parent)}</td><td>{display(r.derivative)}</td><td>{delta(r.delta)}</td><td>{r.unit||'—'}</td></tr>)}</tbody></table></div>;
}
function Comparison({d,parent,t}:{d:Detail;parent:Candidate;t:Translate}){
  const valid=d.alignment.status==='VERIFIED',formula=d.properties.find(p=>p.key==='Formula');
  return <section className="sc-result" data-testid="molecule-comparison"><header className="sc-title"><div><h2>{t('母体与衍生物','Parent–derivative comparison')}</h2><span>{d.evidence.response_model} · {t('本地重构','Local reconstruction')} · RDKit {d.evidence.rdkit_version}</span></div><span className="sc-source">{d.evidence.proposal_provenance}</span></header>
  {!valid&&<p role="status">{t('独立二维结构。映射对齐未核验。','Individual 2D structures. Mapped alignment is unavailable.')} {d.alignment.reason}</p>}
  <div className="sc-molecules">{([{name:t('母体','Parent'),id:parent.mol_id,formula:formula?.parent,svg:d.alignment.parent_svg},{name:t('已登记衍生物','Registered derivative'),id:d.child_inchikey,formula:formula?.derivative,svg:d.alignment.child_svg}]).map(m=><figure key={m.name}><figcaption><div><small>{m.name}</small><strong>{m.id}</strong></div><span>{m.formula}</span></figcaption>{m.svg&&<img src={'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(m.svg)} alt={m.name+' · '+m.id}/>}</figure>)}</div>
  <div className="sc-legend">{valid&&<span>{d.alignment.mapped_atoms} {t('个共有映射原子','shared mapped atoms')}</span>}{['ADDED','DELETED','MODIFIED'].map((k,i)=><span key={k} className={k}><b>{['+','−','~'][i]}</b> {editLabel(k,t)}</span>)}</div>
  <EditList d={d} t={t}/>
  <div className="sc-metrics">{d.properties.filter(r=>r.key in short).map(r=><div key={r.key}><span>{short[r.key]} {r.unit}</span><strong>Δ {delta(r.delta,5)}</strong><small>{display(r.parent,5)} → {display(r.derivative,5)}</small></div>)}</div>
  <p className="sc-qc">{t('化学验证','Chemical QC')} · {d.validation.filter(v=>['Valence','Connectivity','Stereochemistry'].includes(v.check)).map(v=>v.check+' '+v.status).join(' · ')}</p>
  <details><summary>{t('全部分子描述符','All molecular descriptors')} ({d.properties.length})</summary><p>Δ = {t('衍生物减母体','derivative minus parent')}</p><Properties d={d} t={t}/></details></section>;
}
type Props={path:string;base:string;tab:string;parent:Candidate;generation:Generation;proposal:Proposal;versionId:string;admetAvailable:boolean;en:boolean;t:Translate};
export function ResultPanel({path,base,tab,parent,generation,proposal,versionId,admetAvailable,en,t}:Props){
  const [revision,refresh]=useState(0),[working,setWorking]=useState(false),[failure,setFailure]=useState('');
  const lock=useRef(false),keys=useRef<Record<string,string>>({});
  const record=useRecord<Detail>(path,revision),reports=useRecord<{items:Report[]}>(tab==='exports'?path+'/reports':'',revision);
  const d=record.data;
  async function save(action:string){
    if(lock.current)return;lock.current=true;setWorking(true);setFailure('');
    try{keys.current[action]??=crypto.randomUUID();await post(path+'/'+action,{},keys.current[action]);delete keys.current[action];refresh(n=>n+1);}
    catch(e){setFailure(e instanceof ApiError?e.code:'LOCAL_SERVICE_UNAVAILABLE');}
    finally{lock.current=false;setWorking(false);}
  }
  if(!d)return <div role={record.error?'alert':'status'}>{record.error??t('读取科学结果…','Loading scientific results…')}{record.error&&<button onClick={()=>refresh(n=>n+1)}>{t('重新读取','Reload')}</button>}</div>;
  if(d.version_id!==versionId||d.generation_id!==generation.id||d.proposal_id!==proposal.proposal_id||d.parent_identity_hash!==parent.identity_hash||d.research_id!==base.split('/')[2]||d.child_inchikey!==proposal.receipt?.child?.identity?.full_inchikey)return <p role="alert">RESULT_CONTEXT_MISMATCH</p>;
  if(tab==='comparison')return <Comparison d={d} parent={parent} t={t}/>;
  if(tab==='admet')return <AdmetComparison path={path} available={admetAvailable} t={t}/>;
  if(tab==='validation')return <section className="panel" data-testid="edit-validation"><h2>{t('编辑摘要','Editing summary')}</h2><EditList d={d} t={t}/><h3>{t('化学验证','Chemical validation')}</h3><div className="table-wrap"><table><thead><tr><th>{t('检查','Check')}</th><th>{t('结果','Result')}</th><th>{t('来源','Evidence')}</th></tr></thead><tbody>{d.validation.map(v=><tr key={v.check}><th>{v.check}</th><td>{v.status}</td><td>{v.source}</td></tr>)}</tbody></table></div><h3>{t('科研解释','Scientific interpretation')}</h3><p>{d.interpretation.objective}</p><p>{d.interpretation.goal.descriptor} · {d.interpretation.goal.status}</p>
  <p>Predicted IC50-like · {d.interpretation.affinity}　{t('实验活性','Experimental activity')} · {d.interpretation.experimental_activity}</p><p>{t('大环化合物的口服适用性需结合构象和实验数据评估。','Macrocycle developability requires conformational and experimental evidence beyond conventional Rule of Five thresholds.')}</p><Properties d={d} t={t}/></section>;
  if(tab==='evidence')return <section className="panel"><h2>{t('技术证据','Technical evidence')}</h2><p>{d.evidence.response_model} · RDKit {d.evidence.rdkit_version} · {d.evidence.usage?.total_tokens} tokens</p><p>{t('冻结的提案与执行回执可以下载。完整 HTTP 响应字节未留存。','The retained proposal and execution receipt are available. Full HTTP response bytes were not retained.')}</p><div className="actions"><a download href={'/api/v1'+path+'/export/frozen-edit.json'}>{t('原始登记 Artifact','Original registered artifact')}</a><a download href={'/api/v1'+path+'/export/evidence.json'}>{t('证据清单','Evidence manifest')}</a></div><details><summary>{t('结构化提案和校验值','Structured proposal and checksums')}</summary><pre className="sc-json">{JSON.stringify(d.evidence,null,2)}</pre></details></section>;
  if(tab!=='exports')return <p role="alert">{t('未知结果视图。请选择上方工作区。','Unknown result view. Select a workspace tab above.')}</p>;
  return <section className="panel"><h2>{t('导出与后续候选','Exports and derived candidates')}</h2><p>{parent.mol_id} → {d.child_inchikey}</p>
    <div className="sc-downloads">{[['derivative.smi','Isomeric SMILES'],['derivative.sdf','2D SDF'],['comparison.svg','Comparison SVG'],['comparison.png','High-resolution PNG'],['descriptors.csv','Descriptors CSV'],['evidence.json','Evidence manifest']].map(([file,label])=><a key={file} download href={'/api/v1'+path+'/export/'+file}>{label}</a>)}<a download href={'/api/v1'+path+'/admet.csv'}>ADMET CSV</a></div>
    <button disabled={working||d.candidate_registered} onClick={()=>void save('candidate')}>{d.candidate_registered?t('已登记为衍生候选','Added to derived candidates'):t('加入后续候选','Add to candidates')}</button>
    <h3>{t('双语科研报告','Bilingual scientific report')}</h3><button disabled={working} onClick={()=>void save('reports')}>{t('生成双语报告','Generate bilingual report')}</button>{reports.data?.items.map(r=><ReportDownload key={r.snapshot_id} row={r} base={base} en={en} t={t}/>)}{(failure||reports.error)&&<p role="alert">{failure||reports.error}</p>}</section>;
}
