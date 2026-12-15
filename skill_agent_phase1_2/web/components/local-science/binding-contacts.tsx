'use client';
import {useEffect,useState} from 'react';
import {get,explain} from './api-client';
import {useBindingPreference} from './binding-preferences';
import type {Translate} from './science-types';
import type {BindingRunSource} from './binding-overlay';
import './binding-viewers.css';

type Entry={id:string;job_id:string;method:string;pose_id:string;left_pose:string;right_pose:string;pose_ids:string[];
  threshold:number|null;workflow_version?:string;pose_labels?:Record<string,string>;layer?:string;source_selected_pose_id?:string;processed_pose_proof_sha256?:string;posed_sdf_sha256?:string;result_bundle_sha256?:string;status:string};
type Catalog={jobs:Entry[];pairs:Entry[];groups:Entry[];analyses:Entry[]};
type Change={parent:string;derivative:string;ratio:number|null;lost:number[];gained:number[]};
type Side={pose_id:string;label:string;only:number[];retention_ratio:number|null};
type FingerRow={canonical_position:number;left:string;right:string;left_reason:string;right_reason:string;comparable:boolean};
type PairResult={left:Side;right:Side;method:string;threshold:number|null;jaccard:number|null;reason:string|null;intersection_size:number;union_size:number;
  shared:number[];union:number[];common_coverage:number[];matrix:FingerRow[];parent_change?:Change};
type GroupCell={left_id:string;right_id:string;jaccard:number|null;intersection_size:number;union_size:number;reason?:string;shared:number[];union:number[];parent_change?:Change};
type Layer={threshold:number|null;common:number[];excluded:Record<string,Record<string,string>>;pairs:GroupCell[];fingerprint:Record<string,string[]>};
type GroupResult={members:string[];analyses:string[];layers:Layer[];scope_kind:string};
type Props={base:string;names:Record<string,string>;runs:BindingRunSource[];t:Translate;en:boolean;revision:number;study?:string};
const DIST='HEAVY_ATOM_DISTANCE',PLIP='PLIP_CHEMICAL';
const fmt=(v:number|null|undefined)=>typeof v==='number'?Number(v.toPrecision(5)).toString():'—';
const lists=(v:number[])=>v?.length?v.join(', '):'—';
const keyOf=(left:string,right:string)=>left+'|'+right;
const pos='OBSERVED_CONTACT',neg='CONFIRMED_NON_CONTACT';
function Mark({value,t}:{value:string;t:Translate}){
  const text=value===pos?t('接触','Contact'):value===neg?t('确认无接触','Non-contact'):t('未知','Unknown');
  return <span className={'bp-mark '+(value===pos?'positive':value===neg?'negative':'unknown')} title={text}>{text}</span>;
}
import {SeedConsensus} from './full-loop';
export function BindingContacts(props:Props){
  const study=props.study||props.base.split('/')[2]||'';
  return <><SeedConsensus base={props.base} en={props.en}/><ContactPanel key={study} {...props} study={study}/></>;
}
function ContactPanel({base,names,runs,t,en,revision,study}:{study:string}&Props){
  const [,openTab]=useBindingPreference(study,'bpTab','residues');
  const [,markSite]=useBindingPreference(study,'bpResidue','');
  const root=base+'/binding-predictions/analysis-jobs';
  const [catalog,setCatalog]=useState<Catalog|null>(null),[error,setError]=useState('');
  const [method,setMethod]=useBindingPreference(study,'bpMethod',DIST);
  const [rawThreshold,setThreshold]=useBindingPreference(study,'bpThreshold','4');
  const [seed,chooseSeed]=useBindingPreference(study,'bpSeed','17');
  const [scope,setScope]=useBindingPreference(study,'bpScope','pair');
  const [choice,setChoice]=useBindingPreference(study,'bpPair','');
  const [selection,setSelection]=useBindingPreference(study,'bpMembers','');
  const [jobId,setJobId]=useBindingPreference(study,'bpContactJob','');
  const [filter,setFilter]=useState('contacts'),[search,setSearch]=useState(''),[page,setPage]=useState(0);
  const [xmlChoice,setXmlChoice]=useState(''),[xml,setXml]=useState<{id:string;contacts:{canonical_position:number;interaction_type:string}[]}|null>(null);
  type Data={key:string;pairs:Record<string,PairResult>;group?:GroupResult};
  const [data,setData]=useState<Data|null>(null);
  useEffect(()=>{
    const ctrl=new AbortController();
    get<Catalog>(root,ctrl.signal).then(v=>{if(!ctrl.signal.aborted){setCatalog(v);setError('');}})
      .catch(e=>{if(!ctrl.signal.aborted)setError(explain(e,en));});return ()=>ctrl.abort();
  },[root,revision,en]);
  const jobs=Array.from(new Set([...(catalog?.pairs||[]).map(r=>r.job_id),...(catalog?.analyses||[]).filter(r=>r.method==='NEW_PLIP').map(r=>r.job_id)])).filter(Boolean);
  const job=jobs.includes(jobId)?jobId:jobs[0];
  const selectedJob=catalog?.jobs.find(j=>j.id===job),nativeJob=selectedJob?.workflow_version==='assign.native-method-task.v1';
  const threshold=method===DIST?Number(rawThreshold):null;
  // Use the registered run–pose link, including all imported samples. Ambiguous or unknown Seed has no numeric match.
  const poseSeeds=new Map<string,Set<number|null>>();
  for(const run of runs){
    for(const id of [run.pose_id,...(run.poses||[]).map(p=>p.pose_id)]){
      if(!id)continue;
      const known=poseSeeds.get(id)??new Set<number|null>();
      known.add(Number.isInteger(run.seed)?run.seed!:null);
      poseSeeds.set(id,known);
    }
  }
  const seedOf=(id:string)=>{
    const known=poseSeeds.get(id);
    if(known?.size!==1)return null;
    return known.values().next().value??null;
  };
  const seeds=Array.from(new Set(runs.flatMap(r=>typeof r.seed==='number'&&Number.isInteger(r.seed)?[r.seed]:[]))).sort((a,b)=>a-b);
  const matching=(catalog?.pairs||[]).filter(r=>r.job_id===job&&r.method===method&&r.threshold===threshold);
  const seedMatch=(r:Entry,n:string)=>seedOf(r.left_pose)!==null&&String(seedOf(r.left_pose))===n&&String(seedOf(r.right_pose))===n;
  const rows=nativeJob?matching:matching.filter(r=>seedMatch(r,seed));
  const savedSeeds=seeds.filter(n=>matching.some(r=>seedMatch(r,String(n))));
  const all=Array.from(new Set(rows.flatMap(r=>[r.left_pose,r.right_pose])));
  const requested=new Set(selection.split(',').filter(Boolean));
  const selectedMembers=all.filter(id=>requested.has(id));
  const members=selectedMembers.length>=2?selectedMembers:all;
  const available=rows.filter(r=>members.includes(r.left_pose)&&members.includes(r.right_pose));
  const groupRow=catalog?.groups.find(g=>g.job_id===job&&g.method===method&&g.pose_ids.length===members.length&&g.pose_ids.every(id=>members.includes(id)));
  const grouped=scope==='group'&&!!groupRow;
  const key=[root,job,seed,method,threshold,grouped?groupRow?.id:'pair',...available.map(r=>r.id)].join(':');
  useEffect(()=>{
    const ctrl=new AbortController();
    setError('');setPage(0);
    if(grouped&&groupRow){
      get<GroupResult>(root+'/results/group/'+groupRow.id,ctrl.signal).then(group=>{
        if(!ctrl.signal.aborted)setData({key,pairs:{},group});
      }).catch(e=>{if(!ctrl.signal.aborted)setError(explain(e,en));});
    }else{
      Promise.all(available.map(async r=>[r.id,await get<PairResult>(root+'/results/pair/'+r.id,ctrl.signal)] as const))
        .then(pairs=>{if(!ctrl.signal.aborted)setData({key,pairs:Object.fromEntries(pairs)});})
        .catch(e=>{if(!ctrl.signal.aborted)setError(explain(e,en));});
    }
    return ()=>ctrl.abort();
  },[key,en]);
  useEffect(()=>{
    const c=new AbortController();setXml(null);
    if(xmlChoice)get<{contacts:{canonical_position:number;interaction_type:string}[]}>(root+'/results/analysis/'+xmlChoice,c.signal).then(v=>{if(!c.signal.aborted)setXml({id:xmlChoice,contacts:v.contacts||[]});}).catch(e=>{if(!c.signal.aborted)setError(explain(e,en));});
    return ()=>c.abort();
  },[root,xmlChoice,en]);
  const saved=data?.key===key?data:null;
  const group=saved?.group,layer=group?.layers.find(l=>l.threshold===threshold);
  const name=(id:string)=>names[id]||selectedJob?.pose_labels?.[id]||id.slice(0,8);
  const record=(a:string,b:string)=>available.find(p=>(p.left_pose===a&&p.right_pose===b)||(p.left_pose===b&&p.right_pose===a));
  const cell=(a:string,b:string)=>{
    if(!layer||!group)return;
    const ai=group.analyses[group.members.indexOf(a)],bi=group.analyses[group.members.indexOf(b)];
    return layer.pairs.find(c=>(c.left_id===ai&&c.right_id===bi)||(c.left_id===bi&&c.right_id===ai));
  };
  const [wantedA,wantedB]=choice.split('|');
  const a=record(wantedA,wantedB)?wantedA:available[0]?.left_pose,b=record(wantedA,wantedB)?wantedB:available[0]?.right_pose;
  const row=record(a,b),pair=row?saved?.pairs[row.id]:undefined;
  const selected=grouped?cell(a,b):pair;
  let positions:{n:number;states:string[];why:string}[]=[],labels:string[]=[];
  if(layer&&group){
    labels=group.members;
    positions=Object.entries(layer.fingerprint).map(([n,states])=>({n:Number(n),states,why:Object.values(layer.excluded[n]||{}).join(' · ')}));
  }else if(pair){
    labels=[a,b];const reverse=pair.left.pose_id!==a;
    positions=pair.matrix.map(r=>({n:r.canonical_position,states:reverse?[r.right,r.left]:[r.left,r.right],why:r.comparable?'':[r.left_reason,r.right_reason].filter(Boolean).join(' · ')}));
  }
  const visible=positions.filter(r=>(!search||String(r.n).includes(search))&&(filter==='all'||(filter==='unknown'?r.states.includes('UNKNOWN'):r.states.includes(pos))));
  const perPage=24,pages=Math.max(1,Math.ceil(visible.length/perPage)),index=Math.min(page,pages-1);
  const left=pair&&(pair.left.pose_id===a?pair.left:pair.right);
  const right=pair&&(pair.right.pose_id===b?pair.right:pair.left);
  const newPlip=(catalog?.analyses||[]).filter(x=>x.method==='NEW_PLIP'&&x.job_id===job&&(nativeJob||String(seedOf(x.source_selected_pose_id||x.pose_id))===seed));
  const currentXml=newPlip.some(r=>r.id===xmlChoice)?xml:null;
  return <section className="bp-contacts" aria-label={t('残基比较','Residue comparison')}>
    <div className="bp-contact-tools">
      {!nativeJob&&!!seeds.length&&<label>Seed <select aria-label="Seed" value={seed} onChange={e=>chooseSeed(e.target.value)}>{!seeds.includes(Number(seed))&&<option value={seed}>{seed}</option>}{seeds.map(n=><option key={n} value={n}>{n}</option>)}</select></label>}
      {jobs.length>1&&<label>{t('分析任务','Analysis job')} <select value={job} onChange={e=>{setJobId(e.target.value);setSelection('');setChoice('');}}>{jobs.map(id=><option key={id} value={id}>{t('分析','Analysis')} · {id.slice(0,8)}</option>)}</select></label>}
      <label>{t('方法','Method')} <select aria-label={t('方法','Method')} value={method} onChange={e=>{setMethod(e.target.value);setChoice('');setXmlChoice('');}}><option value={DIST}>{t('重原子最短距离','Heavy-atom distance')}</option><option value={PLIP}>{nativeJob?'PLIP':t('历史 PLIP','Historical PLIP')}</option></select></label>
      {method===DIST&&<label>{t('距离阈值','Distance threshold')} <select aria-label={t('距离阈值','Distance threshold')} value={rawThreshold} onChange={e=>setThreshold(e.target.value)}>{[3.5,4,4.5,5].map(n=><option key={n} value={String(n)}>{n.toFixed(1)} Å</option>)}</select></label>}
      <label>{t('比较范围','Comparison scope')} <select aria-label={t('比较范围','Comparison scope')} value={grouped?'group':'pair'} onChange={e=>setScope(e.target.value)}><option value="pair">{t('两两共同范围','Pairwise scope')}</option>{groupRow&&<option value="group">{t('四方共同范围','Four-member common scope')}</option>}</select></label>
      {!!all.length&&<details className="bp-members"><summary>{t('比较对象','Structures')} · {members.length}/{all.length}</summary><div>
        {all.map(id=><label key={id}><input type="checkbox" checked={members.includes(id)} disabled={members.length<=2&&members.includes(id)} onChange={()=>{
          const next=members.includes(id)?members.filter(v=>v!==id):[...members,id];setSelection(next.length===all.length?'':next.join(','));setScope('pair');
        }}/>{name(id)}</label>)}</div></details>}
    </div>
    {error&&<p role="alert">{error}</p>}
    {!saved&&!!available.length&&!error&&<p role="status">{t('读取已保存的比较','Loading saved comparisons')}</p>}
    {!available.length&&catalog&&<div role="status"><p>{!nativeJob&&seeds.length?t('当前 Seed 没有已保存的对应比较。','No saved comparison for the selected seed.')+' · Seed '+seed:t('当前选择没有已登记的可比结果。','No registered comparison for this selection.')}</p>
      {savedSeeds.filter(n=>String(n)!==seed).map(n=><button type="button" key={n} onClick={()=>chooseSeed(String(n))}>{t('查看已有结果','View saved results')} · Seed {n}</button>)}</div>}
    {!!available.length&&<div className="bp-residue-layout">
      <div className="bp-heatmap" data-testid="residue-heatmap"><table aria-label={t('Jaccard 热力图','Jaccard heatmap')}><caption>Jaccard · {nativeJob?t('所选构象','Selected poses'):'Seed '+seed} · {grouped?t('四方共同范围','Four-member common scope'):t('两两共同范围','Pairwise scope')}</caption>
        <thead><tr><th scope="col">{t('构象','Pose')}</th>{members.map(id=><th key={id} scope="col">{name(id)}</th>)}</tr></thead><tbody>
          {members.map(x=><tr key={x}><th scope="row">{name(x)}</th>{members.map(y=>{
            const r=record(x,y),v=grouped?cell(x,y):r?saved?.pairs[r.id]:undefined;
            return <td key={y}>{x===y||!r?<span aria-label={t('未计算','Not computed')}>—</span>:
              <button type="button" aria-label={name(x)+' ↔ '+name(y)+' · Jaccard '+fmt(v?.jaccard)} aria-pressed={a===x&&b===y}
                style={typeof v?.jaccard==='number'?{backgroundColor:'hsl(178 37% '+(96-45*v.jaccard)+'%)'}:undefined}
                onClick={()=>{setChoice(keyOf(x,y));setPage(0);}}>{fmt(v?.jaccard)}</button>}</td>;
          })}</tr>)}</tbody></table></div>
      {selected&&<div className="bp-pair-card"><h3>{name(a)} ↔ {name(b)}</h3><strong>Jaccard {fmt(selected.jaccard)}</strong>
        <p>∩ / ∪ · {selected.intersection_size} / {selected.union_size}<br/>{t('共同可判定位点','Common decidable sites')} · {grouped?layer?.common.length:pair?.common_coverage.length}</p>
        {selected.parent_change&&<p>{t('母体接触保留率','Parent contact retention')} · {fmt(selected.parent_change.ratio)}</p>}
        {selected.reason&&<p>{selected.reason}</p>}
        </div>}
    </div>}
    {selected&&<div className="bp-contact-lists"><details><summary>{t('共有、独有及改构变化','Shared, unique and edited contacts')}</summary>
      <p>{t('共有','Shared')} · {lists(selected.shared)}</p>
      {left&&right&&<><p>{left.label} · {t('独有','Only')} {lists(left.only)}<br/>{right.label} · {t('独有','Only')} {lists(right.only)}</p>
        <p>{t('两侧已知阳性覆盖率','Positive-contact coverage retention')} · {fmt(left.retention_ratio)} / {fmt(right.retention_ratio)}</p></>}
      {selected.parent_change&&<p>{t('母体丢失','Lost parent contacts')} · {lists(selected.parent_change.lost)}<br/>{t('衍生物新增','Gained derivative contacts')} · {lists(selected.parent_change.gained)}</p>}
      <a download href={'/api/v1'+root+'/results/'+(grouped?'group/'+groupRow?.id:'pair/'+row?.id)}>{t('下载来源 JSON','Download source JSON')}</a></details></div>}
    {positions.length>0&&<section className="bp-fingerprint"><h3>{t('三态残基接触指纹','Residue contact fingerprint')}</h3>
      <div className="bp-contact-tools"><label>{t('残基','Residue')} <input type="search" inputMode="numeric" placeholder={t('标准编号','Canonical position')} value={search} onChange={e=>{setSearch(e.target.value);setPage(0);}}/></label>
      <label>{t('显示','Show')} <select value={filter} onChange={e=>{setFilter(e.target.value);setPage(0);}}><option value="contacts">{t('有接触','With contact')}</option><option value="unknown">{t('含未知','With unknown')}</option><option value="all">{t('全部位点','All positions')}</option></select></label></div>
      <figure><svg data-research-figure="" aria-label={t('标准位点接触指纹','Canonical residue contact fingerprint')} viewBox={'0 0 760 '+(52+Math.min(perPage,visible.length-index*perPage)*20)}>
        <title>{t('标准位点接触指纹','Canonical residue contact fingerprint')}</title>{labels.map((id,i)=><text key={id} x={92+i*145} y={20} fontSize={12}>{name(id).slice(0,18)}</text>)}
        {visible.slice(index*perPage,index*perPage+perPage).map((r,i)=><g key={r.n} data-residue-position={r.n} tabIndex={0} role="button" aria-label={t('高亮标准残基','Highlight residue')+' '+r.n}
        onClick={()=>{markSite(String(r.n));openTab('structure');}} onKeyDown={e=>{if(['Enter',' '].includes(e.key)){e.preventDefault();markSite(String(r.n));openTab('structure');}}}>
        <text x={10} y={44+i*20} fontSize={12}>{r.n}</text>{r.states.map((s,k)=><rect key={k} x={92+k*145} y={31+i*20} width={125} height={16} fill={s===pos?'#176971':s===neg?'#c9dedb':'#aeb2b1'}><title>{s}</title></rect>)}</g>)}</svg><figcaption>{t('点击标准残基可在三维坐标系中高亮。','Select a canonical position to highlight it in the structure frame.')}</figcaption></figure>
      <div className="bp-fingerprint-scroll" tabIndex={0}><table><thead><tr><th>{t('标准编号','Canonical position')}</th>{labels.map(id=><th key={id}>{name(id)}</th>)}<th>{t('限制','Limitation')}</th></tr></thead><tbody>{visible.slice(index*perPage,index*perPage+perPage).map(r=><tr key={r.n}><th scope="row">{r.n}</th>{r.states.map((v,i)=><td key={labels[i]}><Mark value={v} t={t}/></td>)}<td>{r.why||'—'}</td></tr>)}</tbody></table></div>
      <div className="bp-pagination"><button disabled={!index} onClick={()=>setPage(index-1)}>{t('上一页','Previous')}</button><span>{index+1} / {pages} · {visible.length} {t('个位点','positions')}</span><button disabled={index+1>=pages} onClick={()=>setPage(index+1)}>{t('下一页','Next')}</button></div>
    </section>}
    {!!newPlip.length&&<details><summary>{t('已执行的 PLIP 相互作用','Executed PLIP interactions')}</summary>{newPlip.map(r=><div key={r.id}><button onClick={()=>setXmlChoice(r.id)}>{name(r.source_selected_pose_id||r.pose_id)} · {r.layer==='STRUCTURE_STAGE_MODEL_0'?t('结构阶段','Structure stage'):t('登记构象','Registered pose')}</button> <a download href={'/api/v1'+root+'/analyses/'+r.id+'/interaction-xml'}>{t('原始 XML','Original XML')}</a>
      {r.processed_pose_proof_sha256&&<details><summary>{t('结构阶段配体来源','Structure-stage ligand source')}</summary>
        <p>{t('由原预测包的化学图和所选构象的坐标重建。','Reconstructed from the original prediction graph and the selected model coordinates.')}</p>
        <dl><dt>{t('原预测包 SHA-256','Original bundle SHA-256')}</dt><dd><code>{r.result_bundle_sha256}</code></dd>
          <dt>{t('派生 SDF SHA-256','Derived SDF SHA-256')}</dt><dd><code>{r.posed_sdf_sha256}</code></dd>
          <dt>{t('原子映射凭据 SHA-256','Atom-mapping proof SHA-256')}</dt><dd><code>{r.processed_pose_proof_sha256}</code></dd></dl></details>}
      </div>)}{currentXml&&currentXml.id===xmlChoice&&<div className="bp-fingerprint-scroll"><table><tbody>{currentXml.contacts.map((c,i)=><tr key={i}><td>{c.canonical_position}</td><td>{c.interaction_type}</td></tr>)}</tbody></table></div>}</details>}
  </section>;
}
