'use client';
import Link from 'next/link';
import {useEffect,useRef,useState} from 'react';
import {ApiError,post} from './api-client';
import {useRecord} from './syncraft-data';
import {destination} from './navigation';
import {updateLocation} from './research-context';
import {metric} from './science-types';
import type {Translate,Version,Workspace} from './science-types';

type Literature={pmid?:string;pmcid?:string;doi?:string;title:string;authors?:string|string[];journal?:string;date?:string;url:string;evidence_level:string;source:string};
type Search={id:string;version_id:string;status:string;details?:unknown};
type Findings={items:Search[];literature:Literature[];sentinels:{id:string;status:string}[]};
type Assay={endpoint:string;value:number|string|null;units:string;relation?:string;species:string;system:string;assay_type:string;source_url:string;source_id:string;document_id?:string;primary_publication?:{pmid?:string|number;title?:string}};
export type Reference={id:string;name:string;mechanism:string;role:string;identity:{canonical_isomeric_smiles:string;full_inchikey:string};assays:Assay[];svg:string;properties:Record<string,unknown>;admet?:{model?:string;model_version?:string;provenance?:string;endpoints:Endpoint[]}|null};
export type Endpoint={endpoint_id:string;value:number|null;units:string;status:string;task_type?:string;group?:string};
type Comparisons={items:{reference_id:string;reference_name:string;identity_hash:string;subject_name:string;similarity:number|null;scaffold_match:boolean|null;properties:{key:string;label:string;unit:string;reference:number|string|null;subject:number|string|null;delta:number|null}[];admet:{endpoint_id:string;units:string;reference:number|null;subject:number|null;delta:number|null;status:string;task_type:string}[]}[]};
type Props={base:string;study:string;version:Version;edits:NonNullable<Workspace['ai_derivatives']>;search:URLSearchParams;t:Translate};
const running=(status:string)=>['PENDING','QUEUED','STARTED','RUNNING','IN_PROGRESS','CANCELLING'].includes(status);
function Source({url,text}:{url:string;text:string}){
  try{const u=new URL(url);if(u.protocol==='https:'&&!u.username&&!u.password)return <a href={u.href} target="_blank" rel="noopener noreferrer">{text}</a>;}catch{}
  return <span>{text}</span>;
}
export function LiteratureWorkspace({base,study,version,edits,search,t}:Props){
  const [revision,refresh]=useState(0),[actionError,setError]=useState(''),[sending,setSending]=useState(false),lock=useRef(false);
  const [objective,setObjective]=useState('ANTAGONIST');
  const suffix='?version_id='+encodeURIComponent(version.id);
  const papers=useRecord<Findings>(base+'/literature/searches'+suffix,revision);
  const references=useRecord<{items:Reference[];limitations:string[];provisional_evidence?:{name:string;reported_endpoint:string;reported_value:string;units:string;source_url:string;pmid:string}[];mechanism_controls?:{id:string;name:string;mechanism:string;source_url:string}[]}>(base+'/references'+suffix,revision);
  const candidates=version.candidates.map(c=>({hash:c.identity_hash,name:c.mol_id,svg:c.svg}));
  const subjects=[...candidates,...edits.map(d=>({hash:d.child_identity_hash,name:d.child?.identity?.full_inchikey||d.child_identity_hash,svg:d.child?.svg}))];
  const requestedSubject=search.get('derivative')||search.get('candidate')||search.get('parent');
  const subject=requestedSubject?subjects.find(c=>c.hash===requestedSubject):subjects[0];
  const referenceId=search.get('reference');
  const ref=referenceId?references.data?.items.find(r=>r.id===referenceId):references.data?.items[0];
  const tab=search.get('tab')==='references'||search.get('tab')==='comparison'?search.get('tab'):'publications';
  const comparisons=useRecord<Comparisons>(ref&&subject&&tab==='comparison'?base+'/reference-comparisons'+suffix+'&identity_hash='+encodeURIComponent(subject.hash)+'&reference_id='+encodeURIComponent(ref.id):'',revision);
  const pair=comparisons.data?.items.find(r=>r.reference_id===ref?.id&&r.identity_hash===subject?.hash);
  const jobs=(papers.data?.items||[]).filter(j=>j.version_id===version.id);
  const active=jobs.find(j=>running(j.status));
  useEffect(()=>{if(!active)return;const timer=setInterval(()=>refresh(n=>n+1),3000);return()=>clearInterval(timer);},[active?.id]);
  async function request(cancel=false){
    if(lock.current)return;lock.current=true;setSending(true);setError('');
    try{
      if(cancel&&active)await post(base+'/literature/searches/'+encodeURIComponent(active.id)+'/cancel',{},crypto.randomUUID());
      else await post(base+'/literature/searches',{version_id:version.id,objective},crypto.randomUUID());
      refresh(n=>n+1);
    }catch(e){setError(e instanceof ApiError?e.code:'LOCAL_SERVICE_UNAVAILABLE');}
    finally{lock.current=false;setSending(false);}
  }
  const pickSubject=(hash:string)=>{
    const edit=edits.find(d=>d.child_identity_hash===hash);
    updateLocation({version:version.id,source:version.source_id,candidate:edit?null:hash,derivative:edit?hash:null,parent:edit?.parent_identity_hash??null,pose:null,construct:null,generation:edit?.generation_id??null,proposal:edit?.proposal_id??null});
  };
  return <section className="panel literature-workspace">
    <nav className="sc-tabs" aria-label={t('科研证据','Research evidence')}>{[['publications','文献检索','Publications'],['references','参考化合物','Reference compounds'],['comparison','分子比较','Molecular comparison']].map(([key,zh,en])=><button key={key} aria-pressed={tab===key} onClick={()=>updateLocation({tab:key})}>{t(zh,en)}</button>)}</nav>
    {tab==='publications'?<>
      <div className="fields"><label>{t('药理机制','Mechanism of interest')}<select value={objective} onChange={e=>setObjective(e.target.value)}>{[['ANTAGONIST','拮抗剂','Antagonists'],['AGONIST','激动剂','Agonists'],['GENERAL','一般药理','General pharmacology']].map(([k,z,en])=><option value={k} key={k}>{t(z,en)}</option>)}</select></label>
      <button disabled={sending||!!active} onClick={()=>void request()}>{t('检索公开证据','Search public evidence')}</button>{active&&<button disabled={sending} onClick={()=>void request(true)}>{t('取消检索','Cancel search')}</button>}</div>
      {actionError&&<p role="alert">{actionError}</p>}{jobs.length>0&&<p role="status">{t('最近检索','Latest search')} · {jobs[0].status}</p>}
      {papers.error?<p role="alert">{papers.error}</p>:!papers.data?<p role="status">{t('读取检索记录…','Loading search records…')}</p>:!papers.data.literature.length?<p>{t('当前范围没有已登记的文献证据。','No publications registered in this scope.')}</p>:
      <ol className="evidence-list">{papers.data.literature.map((p,i)=><li key={[p.pmid,p.doi,i].join('.')}><strong><Source url={p.url} text={p.title}/></strong><span>{[Array.isArray(p.authors)?p.authors.join(', '):p.authors,p.journal,p.date].filter(Boolean).join(' · ')}</span><small>{[p.pmid?'PMID '+p.pmid:null,p.doi,p.source,p.evidence_level].filter(Boolean).join(' · ')}</small></li>)}</ol>}
      {papers.data?.sentinels?.length? <details><summary>{t('检索覆盖','Retrieval coverage')}</summary><ul>{papers.data.sentinels.map(s=><li key={s.id}>{s.id} · {s.status}</li>)}</ul></details>:null}
    </>:<>
      {references.error?<p role="alert">{references.error}</p>:!references.data?<p role="status">{t('读取参考物…','Loading references…')}</p>:!ref?<p>{t('尚无通过科学身份和来源审核的参考化合物。','No reference compounds have qualified for this scope.')}</p>:
       <><div className="fields"><label>{t('参考化合物','Reference compound')}<select value={ref.id} onChange={e=>updateLocation({reference:e.target.value,pose:null,construct:null})}>{references.data.items.map(r=><option key={r.id} value={r.id}>{r.name} · {r.mechanism}</option>)}</select></label>
       {tab==='comparison'&&<label>{t('研究分子','Study molecule')}<select value={subject?.hash||''} onChange={e=>pickSubject(e.target.value)}>{subjects.map(s=><option key={s.hash} value={s.hash}>{s.name}</option>)}</select></label>}</div>
       <div className="evidence-molecules"><figure>{ref.svg&&<img src={'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(ref.svg)} alt={ref.name+' · 2D'}/>}<figcaption><strong>{ref.name}</strong> · {ref.role} · {ref.mechanism}</figcaption></figure>
       {tab==='comparison'&&subject&&<figure>{subject.svg&&<img src={'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(subject.svg)} alt={subject.name+' · 2D'}/>}<figcaption>{subject.name}</figcaption></figure>}</div>
       {tab==='references'?<><details className="provenance-drawer"><summary>{t('数据溯源与校验哈希（点击展开）','Provenance and checksums')}</summary>{ref.identity?.full_inchikey}</details>
        <h3>{t('实验药理记录','Experimental pharmacology')}</h3>{!ref.assays?.length?<p>{t('暂无合格测定。','No eligible assays.')}</p>:<div className="table-wrap"><table><thead><tr>{['Endpoint','Value','Unit','Species',t('测定体系','Assay system'),t('原文','Source')].map(v=><th key={v}>{v}</th>)}</tr></thead><tbody>{ref.assays.map((a,i)=><tr key={i}><th>{a.endpoint}</th><td>{a.relation} {metric(a.value)}</td><td>{a.units}</td><td>{a.species}</td><td>{a.system||a.assay_type}</td><td><Source url={a.source_url} text={t('测定记录','Assay record')+' '+a.source_id}/>{a.document_id&&/^CHEMBL[0-9]+$/.test(a.document_id)&&<><br/><Source url={'https://www.ebi.ac.uk/chembl/explore/document/'+a.document_id} text={t('文献来源','Source document')+' · '+a.document_id}/></>}{a.primary_publication?.pmid&&/^[0-9]+$/.test(String(a.primary_publication.pmid))&&<><br/><Source url={'https://pubmed.ncbi.nlm.nih.gov/'+a.primary_publication.pmid+'/'} text={'PMID '+a.primary_publication.pmid}/></>}</td></tr>)}</tbody></table></div>}
        <div className="actions"><button onClick={()=>updateLocation({reference:ref.id,tab:'comparison'})}>{t('与研究分子比较','Compare study molecule')}</button>{ref.admet&&<Link href={destination('admet',study,{reference:ref.id,candidate:null,derivative:null,pose:null,construct:null})}>{ref.name} · ADMET</Link>}<Link href={destination('constructs',study,{reference:ref.id,candidate:null,derivative:null,pose:null,construct:null})}>{t('参考物结构','Reference structures')}</Link></div></>:
        !subject?<p role="status">{t('所选分子不在此筛选版本中。','Selected molecule is unavailable in this screening version.')}</p>:comparisons.error?<p role="alert">{comparisons.error}</p>:!comparisons.data?<p role="status">{t('读取比较…','Loading comparison…')}</p>:!pair?<p>{t('此配对暂无合格比较。','No eligible comparison for this pair.')}</p>:<>
        <dl className="metrics"><div><dt>Tanimoto · Morgan r=2, 2048 bits, chiral</dt><dd>{metric(pair.similarity)}</dd></div><div><dt>Bemis–Murcko scaffold</dt><dd>{pair.scaffold_match==null?'—':pair.scaffold_match?t('相同','Match'):t('不同','Different')}</dd></div></dl>
        <p>{t('结构相似度仅描述指纹重叠，不能推断活性或机制。','Fingerprint overlap does not establish activity or mechanism.')}</p>
        <div className="table-wrap"><table><thead><tr>{[t('性质','Property'),ref.name,subject?.name,'Δ',t('单位','Unit')].map((v,i)=><th key={i}>{v}</th>)}</tr></thead><tbody>{pair.properties.map(v=><tr key={v.key}><th>{v.label||v.key}</th><td>{metric(v.reference)}</td><td>{metric(v.subject)}</td><td>{metric(v.delta)}</td><td>{v.unit}</td></tr>)}</tbody></table></div>
        <div className="actions">{ref.admet&&<Link href={destination('admet',study,{reference:ref.id,candidate:null,derivative:null,pose:null,construct:null})}>{ref.name} · ADMET</Link>}<Link href={destination('admet',study,{reference:null,candidate:edits.some(d=>d.child_identity_hash===subject.hash)?null:subject.hash,derivative:edits.some(d=>d.child_identity_hash===subject.hash)?subject.hash:null,pose:null,construct:null})}>{subject.name} · ADMET</Link><button onClick={()=>updateLocation({tab:'references',reference:ref.id})}>{t('查看实验及文献','View assays and sources')}</button></div></>}
       </>}
       {!!references.data?.provisional_evidence?.length&&<details><summary>{t('仅有文献证据的化合物','Literature-only compounds')}</summary><ul>{references.data.provisional_evidence.map(r=><li key={r.name}><strong>{r.name}</strong> · {r.reported_endpoint} {r.reported_value} {r.units} · <Source url={r.source_url} text={'PMID '+r.pmid}/> · {t('摘要报告，化学身份待独立核验','Abstract evidence; chemical identity unverified')}</li>)}</ul></details>}
       {!!references.data?.mechanism_controls?.length&&<details><summary>{t('机制对照','Mechanism controls')}</summary><ul>{references.data.mechanism_controls.map(r=><li key={r.id}><Source url={r.source_url} text={r.name}/> · {r.mechanism} · {t('未通过化学比较准入','Chemical comparison on hold')}</li>)}</ul></details>}
       {references.data?.limitations?.length? <ul>{references.data.limitations.map(s=><li key={s}>{s}</li>)}</ul>:null}
    </>}
  </section>;
}
