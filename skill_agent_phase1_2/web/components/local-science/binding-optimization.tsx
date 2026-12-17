'use client';
import type {Translate} from './science-types';
import {useBindingPreference} from './binding-preferences';
import {useStudyView,ReadStatus,metricValue,seedEstimateLabel} from './binding-overview';
import type {ViewProps,PredictionRun,SeedSummary} from './binding-overview';
import css from './binding-summary.module.css';

type Profile={id:string;label:string;role:string;full_inchikey:string;svg:string|null;descriptors:Record<string,number|string>|null;artifact_hash:string|null};
type Edge={id:string;parent_id:string;child_id:string;parent:string;child:string;operations:unknown[];source_sha256:string;edit_sha256:string};
type Property={id:string;molecule_id:string;kind:string;model?:string;source_sha256:string;values?:Record<string,string|number>;
  endpoints?:{endpoint:string;value:number|string|null;unit:string;range_status?:string}[]};
type Pair={id:string;method:string;threshold:number|null;left_pose:string;right_pose:string;jaccard:number|null;artifact_hash:string;
  parent_change:{parent:string;derivative:string;ratio:number|null;lost:number[];gained:number[];shared:number[]}|null};
type Spatial={left:string;right:string;centroid_distance_angstrom:number|null;mapped_rmsd_angstrom:number|null;occupancy:Record<string,{value:number|null;status:string}>};
type OptView={research_id:string;snapshot_id:string|null;snapshots:{id:string;snapshot_sha256:string}[];
  molecules:Profile[];edges:Edge[];evidence:Property[];runs:PredictionRun[];summaries:SeedSummary[];pairs:Pair[];
  reference_pairs?:{id:string;target_pose_id:string;reference_pose_id:string;reference_label:string|null;jaccard:number|null}[];
  frames:{id:string;mode:string;spatial_metrics:Spatial[]}[]};
const one=<T,>(xs:T[])=>xs.length===1?xs[0]:undefined;
const number=(x:string|number|undefined)=>typeof x==='number'?metricValue(x):x||'—';
function Side({name,role,profile,sum,run,t}:{name:string;role:string;profile?:Profile;sum?:SeedSummary;run?:PredictionRun;t:Translate}){
  return <article className={css.profile}><header><small>{role}</small><h3>{name}</h3></header>
    <div className={css.primaryMetric}><b>{metricValue(sum?.median_ic50_like_nm)}</b> nM <small>{t('预测 IC50-like','Predicted IC50-like')} · {seedEstimateLabel(sum,t)}</small></div>
    {profile?.svg?<img className={css.structure} src={'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(profile.svg)} alt={name+' · 2D'}/>:<p>{t('暂无已保存的结构图。','No stored structure depiction.')}</p>}
    <dl className={css.details}><div><dt>{t('选中 Seed 的预测浓度','Selected-seed prediction')} (nM)</dt><dd>{metricValue(run?.concentration)}</dd></div>
      <div><dt>P(binder)</dt><dd>{metricValue(run?.probability)}</dd></div>
      <div><dt>{t('选中构象','Selected pose')} · iPTM</dt><dd>{metricValue(run?.iptm)}</dd></div></dl></article>;
}
import {SeedConsensus} from './full-loop';
export function BindingOptimization({base,study,t,en}:ViewProps){
  const [snapshot,chooseSnapshot]=useBindingPreference(study,'bpSnapshot',''),[edgeId,chooseEdge]=useBindingPreference(study,'bpDerivative','');
  const [seed,chooseSeed]=useBindingPreference(study,'bpSeed',''),[frameId,chooseFrame]=useBindingPreference(study,'bpFrame','');
  const [method,chooseMethod]=useBindingPreference(study,'bpMethod','HEAVY_ATOM_DISTANCE'),[threshold,chooseThreshold]=useBindingPreference(study,'bpThreshold','4');
  const [construct]=useBindingPreference(study,'bpConstruct','');
  const path=base+'/binding-predictions/optimization'+(snapshot?'?snapshot_id='+encodeURIComponent(snapshot):'');
  const {data,fault,retry}=useStudyView<OptView>(path,study,en);
  if(!data)return <><ReadStatus fault={fault} retry={retry} t={t}/>{fault&&snapshot&&<button onClick={()=>chooseSnapshot('')}>{t('打开最新快照','Open latest snapshot')}</button>}</>;
  if(!data.edges.length)return <section className="panel"><h2>{t('母体与衍生物','Parent and derivative')}</h2><p>{t('当前研究范围尚无已核验的母子关系。','No verified parent–derivative relationship in this study scope.')}</p></section>;
  const edge=data.edges.find(e=>e.id===edgeId||e.child_id===edgeId)||data.edges[0];
  const pr=data.molecules.find(x=>x.id===edge.parent_id),ch=data.molecules.find(x=>x.id===edge.child_id);
  const studyRuns=data.runs.filter(r=>!construct||r.construct_id===construct);
  const parentRuns=studyRuns.filter(r=>r.molecule_id===edge.parent_id),childRuns=studyRuns.filter(r=>r.molecule_id===edge.child_id);
  const seeds=Array.from(new Set([...parentRuns,...childRuns].flatMap(r=>r.seed===null?[]:[r.seed]))).sort((a,b)=>a-b);
  const options=seeds.map(String);
  if([...parentRuns,...childRuns].some(r=>r.seed===null))options.push('unknown');
  const currentSeed=options.includes(seed)?seed:options.includes('17')?'17':options[0]??'';
  const pRun=one(parentRuns.filter(r=>String(r.seed??'unknown')===currentSeed));
  const cRun=one(childRuns.filter(r=>String(r.seed??'unknown')===currentSeed));
  const sum=(all:PredictionRun[],r?:PredictionRun)=>one(data.summaries.filter(s=>(r?[r]:all).some(v=>
    s.full_inchikey===v.full_inchikey&&s.sequence_sha256===v.sequence_sha256&&s.comparison_protocol===v.comparison_protocol)));
  const pSum=sum(parentRuns,pRun),cSum=sum(childRuns,cRun);
  const comparable=!!pSum&&!!cSum&&!!pSum.sequence_sha256&&pSum.sequence_sha256===cSum.sequence_sha256&&
    pSum.comparison_protocol===cSum.comparison_protocol&&pSum.seeds.length>0&&pSum.seeds.join(',')===cSum.seeds.join(',')&&
    [pRun,cRun].every(r=>r&&['DIRECTLY_COMPARABLE','COMPARABLE_WITH_LIMITATIONS'].includes(r.comparison??''));
  const pairMatch=(l:string,r:string)=>(l===pRun?.pose_id&&r===cRun?.pose_id)||(r===pRun?.pose_id&&l===cRun?.pose_id);
  const pair=one(data.pairs.filter(v=>pairMatch(v.left_pose,v.right_pose)&&v.method===method&&v.threshold===(method==='HEAVY_ATOM_DISTANCE'?Number(threshold):null)));
  const change=pair?.parent_change?.parent===pRun?.pose_id&&pair?.parent_change?.derivative===cRun?.pose_id?pair?.parent_change:null;
  const refs=(data.reference_pairs||[]).filter(item=>item.target_pose_id===pRun?.pose_id||item.target_pose_id===cRun?.pose_id);
  const refIds=Array.from(new Set(refs.map(item=>item.reference_pose_id)));
  const frames=data.frames.filter(v=>v.spatial_metrics.some(m=>pairMatch(m.left,m.right)));
  const frame=frameId?frames.find(v=>v.id===frameId):frames.find(v=>v.mode==='GLOBAL')??frames[0];
  const spatial=frame&&one(frame.spatial_metrics.filter(v=>pairMatch(v.left,v.right)));
  const physic=(id:string,key:string)=>data.evidence.find(v=>v.kind==='PHYSICOCHEMICAL'&&v.molecule_id===id)?.values?.[key];
  const activity=[pSum?.median_ic50_like_nm,cSum?.median_ic50_like_nm];
  const direction=comparable&&typeof activity[0]==='number'&&typeof activity[1]==='number'?(activity[1]>activity[0]?t('衍生物的预测浓度较高。','The derivative has a higher predicted concentration.'):
    activity[1]<activity[0]?t('衍生物的预测浓度较低。','The derivative has a lower predicted concentration.'):t('两个预测浓度相同。','The predicted concentrations are equal.')):null;
  return <section className={css.study} aria-label={t('改构评估','Optimization')}>
    <SeedConsensus base={base} en={en}/>
    <div className={css.filters}><label>{t('衍生物','Derivative')} <select value={edge.id} onChange={e=>chooseEdge(e.target.value)}>
      {data.edges.map(e=><option key={e.id} value={e.id}>{e.child} ← {e.parent}</option>)}</select></label>
      <label>Seed <select value={currentSeed} onChange={e=>chooseSeed(e.target.value)} disabled={options.length<2}>{!options.length&&<option value="">—</option>}{options.map(v=><option key={v} value={v}>{v==='unknown'?t('未知','Unknown'):v}</option>)}</select></label></div>
    <div className={css.sides}><Side name={edge.parent} role={t('母体','Parent')} profile={pr} sum={pSum} run={pRun} t={t}/>
      <Side name={edge.child} role={t('衍生物','Derivative')} profile={ch} sum={cSum} run={cRun} t={t}/></div>
    <p>{direction} {comparable&&[pRun,cRun].some(r=>r?.comparison==='COMPARABLE_WITH_LIMITATIONS')?t('受历史预测协议适用范围限制。','Comparison is limited by the historical prediction protocol.'):
      !comparable?t('当前范围缺少匹配的协议、Seed 或比较资格。','The current scope lacks a matched protocol, seed set or comparison qualification.') : ''}</p>
    <div className={css.filters}><label>{t('框架','Frame')} <select value={frame?.id??''} onChange={e=>chooseFrame(e.target.value)}><option value="">{t('选择已存框架','Select saved frame')}</option>
      {frames.map(v=><option key={v.id} value={v.id}>{v.mode==='GLOBAL'?t('全局','Global'):v.mode==='POCKET'?t('口袋','Pocket'):v.mode}</option>)}</select></label>
      <label>{t('接触方法','Contact method')} <select value={method} onChange={e=>chooseMethod(e.target.value)}><option value="HEAVY_ATOM_DISTANCE">{t('重原子距离','Heavy-atom distance')}</option><option value="PLIP_CHEMICAL">PLIP</option></select></label>
      {method==='HEAVY_ATOM_DISTANCE'&&<label>{t('阈值','Threshold')} <select value={threshold} onChange={e=>chooseThreshold(e.target.value)}>{[3.5,4,4.5,5].map(v=><option key={v} value={v}>{v} Å</option>)}</select></label>}</div>
    <dl className={css.details}><div><dt>{t('两两范围 Jaccard','Pairwise-scope Jaccard')}</dt><dd>{metricValue(pair?.jaccard)}</dd></div>
      <div><dt>{t('母体接触保留率','Parent contact retention')}</dt><dd>{metricValue(change?.ratio)}</dd></div>
      <div><dt>{t('共同框架占据重叠','Shared-frame occupancy overlap')} (0.5 Å)</dt><dd>{metricValue(spatial?.occupancy?.['0.5']?.value)}</dd></div>
      <div><dt>{t('配体中心距离','Ligand centroid distance')} (Å)</dt><dd>{metricValue(spatial?.centroid_distance_angstrom)}</dd></div>
      <div><dt>MW (Da) · {t('母体 → 衍生物','Parent → derivative')}</dt><dd>{number(physic(edge.parent_id,'MW')??pr?.descriptors?.MW)} → {number(physic(edge.child_id,'MW')??ch?.descriptors?.MW)}</dd></div>
      <div><dt>QED · {t('母体 → 衍生物','Parent → derivative')}</dt><dd>{number(physic(edge.parent_id,'QED')??pr?.descriptors?.QED)} → {number(physic(edge.child_id,'QED')??ch?.descriptors?.QED)}</dd></div></dl>
    {refIds.map(id=>{
      const group=refs.filter(item=>item.reference_pose_id===id);
      const left=one(group.filter(item=>item.target_pose_id===pRun?.pose_id));
      const right=one(group.filter(item=>item.target_pose_id===cRun?.pose_id));
      return <p key={id}>{t('同一实验参考','Shared experimental reference')} {group[0].reference_label||id} · 4.0 Å Jaccard · {edge.parent} {metricValue(left?.jaccard)} → {edge.child} {metricValue(right?.jaccard)}</p>;
    })}
    <details><summary>{t('原子编辑与接触变化','Atom edits and contact changes')}</summary><ul>{edge.operations.map((op,i)=><li key={i}><code>{Array.isArray(op)?op.join(' · '):JSON.stringify(op)}</code></li>)}</ul>
      <dl className={css.details}>{([[t('共有','Shared'),change?.shared],[t('新增','Gained'),change?.gained],[t('丢失','Lost'),change?.lost]] as [string,number[]|undefined][]).map(([label,v])=><div key={label}><dt>{label}</dt><dd>{v?v.join(', ')||'∅':'—'}</dd></div>)}</dl></details>
    <details><summary>{t('已有 ADMET 与科研来源','Saved ADMET and provenance')}</summary>
      {data.evidence.filter(v=>v.kind==='ADMET'&&[edge.parent_id,edge.child_id].includes(v.molecule_id)).map(v=><details key={v.id}><summary>{v.molecule_id===edge.parent_id?edge.parent:edge.child} · {v.model||'ADMET'}</summary><dl className={css.details}>{v.endpoints?.map((e,i)=><div key={i}><dt>{e.endpoint}</dt><dd>{e.value??'—'} {e.unit} {e.range_status}</dd></div>)}</dl><code>{v.source_sha256}</code></details>)}
      <dl className={css.details}>{([[t('输出快照','Output snapshot'),data.snapshot_id],[t('母子证据','Lineage source'),edge.source_sha256],[t('原子编辑','Edit source'),edge.edit_sha256],
        [t('母体结构来源','Parent structure'),pr?.artifact_hash],[t('衍生物结构来源','Derivative structure'),ch?.artifact_hash],[t('接触结果','Contact result'),pair?.artifact_hash]] as [string,string|null|undefined][]).map(([k,v])=><div key={k}><dt>{k}</dt><dd><code>{v||'—'}</code></dd></div>)}</dl></details>
  </section>;
}
