'use client';
import Link from 'next/link';
import {useEffect,useState} from 'react';
import {get,explain} from './api-client';
import {destination} from './navigation';
import {useBindingPreference} from './binding-preferences';
import type {Translate} from './science-types';
import {SavedContactShortcut,AssistantCard} from './study-shortcuts';
import css from './binding-summary.module.css';

export type ViewProps={base:string;study:string;t:Translate;en:boolean};
export type PredictionRun={id:string;molecule_id:string|null;construct_id:string|null;full_inchikey:string|null;
  ligand_name:string|null;role:string;seed:number|null;sequence_sha256:string|null;comparison_protocol:string;
  selected_index:number|null;pose_id:string|null;concentration:number|null;raw_value:number|null;
  probability:number|null;iptm:number|null;comparison:string|null;unit_qualification:string|null;adapter:string;confidence_scope:string|null;
  poses:{pose_id:string;sample_index:number|null;layer:string;coordinates_sha256:string;affinity_association:string}[];
  structure_confidence:number|null;ligand_iptm:number|null;structure_potentials:boolean|null};
export type SeedSummary={full_inchikey:string|null;sequence_sha256:string|null;comparison_protocol:string;
  run_ids?:string[];valid_seed_count:number;seeds:number[];ambiguous_seeds?:number[];median_ic50_like_nm:number|null;minimum_ic50_like_nm:number|null;maximum_ic50_like_nm:number|null};
type Identity={id:string;name:string|null;roles:string[];aliases:string[];grade:string;eligible:boolean;full_inchikey:string|null};
type Counts={molecules:number;eligible:number;historical_roles:number;historical_imports:number;properties:number;
  lineage:number;constructs:number;runs:number;poses:number;selected_poses:number;frames:number;analyses:number;
  distances:number;historical_plip:number;new_plip:number;pairs:number;groups:number;reports:number;m2_figures:number;
  m2_report_files:number;legacy_analyses:number;legacy_pairs:number;sources:number;screenings:number;selections:number;report_sources:Record<string,number>};
type SummaryView={research_id:string;counts:Counts;seeds:number[];molecules:Identity[];runs:PredictionRun[];
  summaries:SeedSummary[];constructs:{id:string;accession:string;type:string;length:number}[]};

export function useStudyView<T extends {research_id:string}>(path:string,study:string,en:boolean) {
  const [result,setResult]=useState<{path:string;data?:T;fault?:string}|null>(null),[attempt,retry]=useState(0);
  useEffect(()=>{
    const controller=new AbortController();
    get<T>(path,controller.signal).then(doc=>{
      if(doc.research_id!==study)throw Error('WORKSPACE_CONTEXT_MISMATCH');
      if(!controller.signal.aborted)setResult({path,data:doc});
    }).catch(e=>{if(!controller.signal.aborted)setResult({path,fault:explain(e,en)});});
    return ()=>controller.abort();
  },[path,study,attempt,en]);
  return {data:result?.path===path?result.data:undefined,fault:result?.path===path?result.fault:undefined,
    retry:()=>{setResult(null);retry(i=>i+1);}};
}
export function ReadStatus({fault,retry,t}:{fault?:string;retry:()=>void;t:Translate}){
  return fault?<p role="alert">{t('暂时无法读取','Unable to read saved results')} · {fault} <button onClick={retry}>{t('重试','Retry')}</button></p>:
    <p role="status">{t('正在读取科研记录…','Loading study records…')}</p>;
}
export const metricValue=(v:number|null|undefined)=>typeof v==='number'&&Number.isFinite(v)?Number(v.toPrecision(5)).toString():'—';
export function roleLabel(role:string,t:Translate){
  const labels:Record<string,[string,string]>={PARENT:['母体','Parent'],DERIVATIVE:['衍生物','Derivative'],REFERENCE:['参考物','Reference'],
    PREDICTED_REFERENCE:['预测参考物','Predicted reference'],CANDIDATE:['候选物','Candidate'],USER_PROVIDED:['用户提供','User-provided'],
    IMPORTED_PREDICTION:['导入的预测','Imported prediction'],SCREEN_INPUT:['筛选输入','Screening input'],
    UNSCREENED:['未筛选','Unscreened'],TECHNICAL_TEST:['技术测试','Technical test']};
  return labels[role]?t(...labels[role]):role;
}
function identityName(m:Identity,t:Translate){return m.name||t('分子 ','Molecule ')+m.id.slice(0,8);}
function target(study:string,tab:string){
  return destination('binding-predictions',study,{bpTab:tab});
}
function Tiles({items}:{items:[string,number,string][]}){
  return <dl className={css.tiles}>{items.map(([label,n,href])=><div key={label}><dt><Link href={href}>{label}</Link></dt><dd>{n}</dd></div>)}</dl>;
}
export function StudyOverview({base,study,t,en}:ViewProps){
  const {data,fault,retry}=useStudyView<SummaryView>(base+'/overview',study,en);
  if(!data)return <ReadStatus fault={fault} retry={retry} t={t}/>;
  const c=data.counts, bp=(tab:string)=>target(study,tab);
  const single=data.runs.length===1?data.runs[0]:null;
  const stages:[string,number,string][]=[
    [t('筛选版本','Screens'),c.screenings,destination('candidates',study)],
    [t('母体选择记录','Parent selections'),c.selections,destination('nominations',study)],
    [t('预测任务','Prediction runs'),c.runs,bp('overview')],
    [t('距离分析','Distance analyses'),c.distances,bp('residues')],
    [t('报告快照','Report snapshots'),c.reports,destination('reports',study)]
  ];
  return <div className="hub-columns"><div className="hub-primary">
    <section className={'panel hub-overview '+css.study} aria-label={t('研究概览','Study overview')}>
    <h2>{t('研究概览','Study overview')}</h2>
    <Tiles items={[[t('已登记分子','Registered molecules'),c.molecules,bp('overview')],[t('预测构建体','Constructs'),c.constructs,bp('tasks')],
      [t('预测任务','Prediction runs'),c.runs,bp('overview')],[t('登记构象','Registered poses'),c.poses,bp('structure')],
      [t('对齐框架','Alignment frames'),c.frames,bp('structure')],[t('报告快照','Report snapshots'),c.reports,c.report_sources.M2_OUTPUT_SNAPSHOT?bp('outputs'):destination('reports',study)]]}/>
    {single&&single.concentration!=null&&<div className="hub-finding"><strong>{single.ligand_name||data.molecules.find(m=>m.aliases.includes(single.molecule_id||''))?.name||t('已登记分子','Registered molecule')} · {single.seed===null?t('Seed 未知','Unknown seed'):'Seed '+single.seed}</strong>
      <p>{t('Run 级模型预测 IC50-like','Run-level model prediction IC50-like')} <b>{Number(single.concentration.toFixed(1))} nM</b></p>
      <small>{single.seed!==null?t('仅有一个已知 Seed，无法评估跨 Seed 波动。','One known seed. Cross-seed variation cannot be estimated.'):t('Seed 信息不足，无法评估跨 Seed 波动。','Seed metadata is insufficient to assess variation.')}</small></div>}
    {data.runs.length>0&&<p className="hub-science-note">{t('亲和力为模型预测值，仍需实验验证。','Affinity values are model predictions awaiting experimental validation.')}</p>}
    <nav className="hub-links" aria-label={t('专业视图直达','Open saved results')}>
      {!!c.runs&&<Link href={bp('overview')}>{t('查看预测结果','View predictions')} →</Link>}{!!c.poses&&<Link href={bp('structure')}>{t('查看三维结构','View structures')} →</Link>}
      {!!c.pairs&&<SavedContactShortcut study={study} base={base} t={t}/>}
      {!!c.reports&&<Link href={c.report_sources.M2_OUTPUT_SNAPSHOT?bp('outputs'):destination('reports',study)}>{t('查看已保存报告','Open saved reports')} →</Link>}
    </nav></section>
    <section className="panel hub-stages"><h2>{t('科研阶段进度','Study progress')}</h2><ol>{stages.map(([name,value,href])=><li key={name}><Link href={href}><span>{name}</span><strong>{value}</strong></Link></li>)}</ol>
    <details><summary>{t('登记来源与科研记录','Registration and scientific records')}</summary>
      <dl className={css.details}>{([
        [t('预测输入合格身份','Prediction-eligible identities'),c.eligible],[t('历史资产导入批次','Historical asset imports'),c.historical_imports],
        [t('历史角色登记','Historical role registrations'),c.historical_roles],[t('登记母子关系','Parent–derivative links'),c.lineage],
        [t('历史性质证据','Historical property records'),c.properties],[t('M2 距离分析','M2 distance analyses'),c.distances],
        [t('历史 PLIP 回放','Historical PLIP replays'),c.historical_plip],[t('新执行的 PLIP','New PLIP analyses'),c.new_plip],
        [t('M2 两两比较','M2 pairwise comparisons'),c.pairs],[t('M2 群组结果','M2 group results'),c.groups],
        [t('既有结构分析','Earlier structural analyses'),c.legacy_analyses],[t('既有残基比较','Earlier residue comparisons'),c.legacy_pairs],
        [t('旧筛选报告快照','Screening report snapshots'),c.report_sources.CPU_REPORT],
        [t('研究证据报告快照','Discovery report snapshots'),c.report_sources.CPU_DISCOVERY_REPORT],
        [t('M2 输出快照','M2 output snapshots'),c.report_sources.M2_OUTPUT_SNAPSHOT],[t('M2 报告文件','M2 report files'),c.m2_report_files],
        [t('M2 科研图','M2 figures'),c.m2_figures]] as [string,number][]).map(([k,v])=><div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl></details>
  </section></div><AssistantCard key={study} study={study} base={base} en={en} t={t}/></div>;
}
export function seedEstimateLabel(s:Pick<SeedSummary,'valid_seed_count'|'seeds'>|undefined,t:Translate){
  if(!s?.valid_seed_count)return t('无合格 Seed 浓度','No qualified seed concentration');
  if(s.valid_seed_count===1)return 'Seed '+s.seeds[0]+' · '+t('单 Seed 预测值','Single-seed prediction');
  return t('跨 Seed 中位数','Cross-seed median')+' · n='+s.valid_seed_count;
}
function PoseLinks({study,run,t}:{study:string;run:PredictionRun;t:Translate}){
  const poses=run.poses??[];
  return <>{poses.map(p=><small key={p.pose_id}><Link href={destination('binding-predictions',study,{
    bpTab:'structure',bpMode:'separate',bpPose:p.pose_id,bpLeftPose:p.pose_id,bpSeed:String(run.seed??'unknown'),
    bpMolecule:run.molecule_id,bpSource:run.adapter,pose:null,construct:null,candidate:null,parent:null,reference:null,
    derivative:null,proposal:null,generation:null
  })}>{t('查看三维','View in 3D')}{poses.length>1?' · '+t('样本 ','Sample ')+p.sample_index:''}</Link></small>)}</>;
}
export function BindingOverview({base,study,t,en}:ViewProps){
  const {data,fault,retry}=useStudyView<SummaryView>(base+'/overview',study,en);
  const [requestedSeed,chooseSeed]=useBindingPreference(study,'bpSeed','');
  const [requestedMol,chooseMol]=useBindingPreference(study,'bpMolecule','');
  if(!data)return <ReadStatus fault={fault} retry={retry} t={t}/>;
  const c=data.counts;
  const molecule=data.molecules.find(m=>m.aliases.includes(requestedMol));
  const active=data.runs.filter(r=>!molecule||!!r.molecule_id&&molecule.aliases.includes(r.molecule_id));
  const seeds=Array.from(new Set(active.flatMap(r=>r.seed===null?[]:[r.seed]))).sort((a,b)=>a-b);
  const options=seeds.map(String);
  if(active.some(r=>r.seed===null))options.push('unknown');
  const seed=options.includes(requestedSeed)?requestedSeed:options.includes('17')?'17':options[0]??'';
  const seedLabel=seed==='unknown'?t('未知 Seed','Unknown seed'):seed?'Seed '+seed:'—';
  const groups=data.summaries.map(summary=>{
    const ids=new Set(summary.run_ids);
    const runs=active.filter(r=>ids.has(r.id));
    return {summary,runs};
  }).filter(g=>g.runs.length>0);
  const qualifiedSeeds=Array.from(new Set(groups.flatMap(g=>g.summary.seeds))).sort((a,b)=>a-b);
  const byId=new Map(data.molecules.flatMap(m=>m.aliases.map(id=>[id,m] as const)));
  const names=(r:PredictionRun)=>{const m=r.molecule_id&&byId.get(r.molecule_id);return m?identityName(m,t):
    r.ligand_name&&r.ligand_name!==r.full_inchikey?r.ligand_name:t('预测任务 ','Prediction ')+r.id.slice(0,8);};
  return <section className={css.study} aria-label={t('预测总览','Prediction overview')}>
    <div className={css.counts}><span>{t('已登记分子','Registered molecules')} <b>{c.molecules}</b></span><span>{t('预测任务','Prediction runs')} <b>{c.runs}</b></span>
      <span>{t('有效 Seed 数','Valid seed count')} <b>{qualifiedSeeds.length}</b> · {t('当前 Seed','Current seed')} <b>{seed==='unknown'?t('未知','Unknown'):seed||'—'}</b></span><span>{t('构建体','Constructs')} <b>{c.constructs}</b></span></div>
    <div className={css.filters}><label>{t('分子','Molecule')} <select aria-label={t('分子','Molecule')} value={molecule?.id||''} onChange={e=>chooseMol(e.target.value)}><option value="">{t('全部分子','All molecules')}</option>
      {data.molecules.map(m=><option key={m.id} value={m.id}>{identityName(m,t)}</option>)}</select></label>
      <label>Seed <select aria-label="Seed" value={seed} onChange={e=>chooseSeed(e.target.value)} disabled={options.length<2}>
        {!options.length&&<option value="">—</option>}{options.map(value=><option key={value} value={value}>{value==='unknown'?t('未知','Unknown'):value}</option>)}</select></label></div>
    {!active.length?<p>{t('所选范围没有已登记的预测任务。','No registered predictions for this selection.')}</p>:
    <div className={css.tableScroll}><table className={css.summaryTable}><thead><tr>
      <th>{t('分子 / 角色','Molecule / role')}</th><th>{t('预测 IC50-like','Predicted IC50-like')}<small>nM</small></th>
      <th>{seedLabel}<small>{t('预测 IC50-like · nM','Predicted IC50-like · nM')}</small></th>
      <th>{t('结合概率','Binding probability')}</th><th>{t('结构置信度','Structure confidence')}</th>
    </tr></thead><tbody>{groups.flatMap(({summary:s,runs})=>{
      const selected=runs.filter(r=>String(r.seed??'unknown')===seed);
      const shown:(PredictionRun|undefined)[]=selected.length?selected:[undefined];
      return shown.map((run,index)=>{
        const first=run??runs[0],identity=first.molecule_id&&byId.get(first.molecule_id);
        const native=first.adapter==='BOLTZ_NATIVE_V1';
        return <tr key={first.id}><th scope="row">{names(first)}
          <small>{roleLabel(first.role==='IMPORTED_PREDICTION'&&identity?identity.roles[0]:first.role,t)} · {native?('Standard'+(first.structure_potentials==null?'':first.structure_potentials?' On':' Off')):first.adapter==='HISTORICAL_D2_V1'?'D2':first.adapter}</small>
          {selected.length>1&&<small>{t('预测任务','Run')} {first.id.slice(0,8)}</small>}
          {run&&<PoseLinks study={study} run={run} t={t}/>}</th>
          {index===0&&<td rowSpan={shown.length}>{metricValue(s.median_ic50_like_nm)}
            <small>{seedEstimateLabel(s,t)}</small>
            {s.valid_seed_count>=2&&<small>{metricValue(s.minimum_ic50_like_nm)}–{metricValue(s.maximum_ic50_like_nm)} nM</small>}
            {!!s.ambiguous_seeds?.length&&<small>{t('同 Seed 多个任务，未纳入汇总','Repeated runs excluded for seed')} {s.ambiguous_seeds.join(', ')}</small>}</td>}
          <td>{metricValue(run?.concentration)}
            {run&&<small>{native?t('原生 Affinity · Run 级','Native affinity · run level'):t('历史 D2 亲和力','Historical D2 affinity')}</small>}
            {run?.unit_qualification&&run.concentration==null&&<small>{t('原始值','Raw value')} {metricValue(run.raw_value)} · {t('单位未核验','Units unverified')}</small>}</td>
          <td>{metricValue(run?.probability)}{run&&<small>{native?'affinity_probability_binary · Run':t('历史 Affinity 输出','Historical affinity output')}</small>}</td>
          <td>{native?metricValue(run?.structure_confidence):metricValue(run?.iptm)}
            {run&&<small>{native?t('结构阶段 · confidence_score','Structure stage · confidence_score'):t('选中亲和力样本 · iPTM','Selected affinity sample · iPTM')}</small>}
            {native&&run&&<small>iPTM {metricValue(run.iptm)} · ligand iPTM {metricValue(run.ligand_iptm)}</small>}</td></tr>;
      });
    })}</tbody></table></div>}
    <nav className="actions"><Link href={target(study,'residues')}>{t('比较残基','Compare residues')}</Link><Link href={target(study,'outputs')}>{t('打开报告','Open reports')}</Link></nav>
    <details><summary>{t('构建体、预测身份与来源','Constructs, prediction identities and sources')}</summary>
      <ul>{data.constructs.map(v=><li key={v.id}>{v.accession} · {v.type} · {v.length} aa</li>)}</ul>
      <ul>{data.molecules.map(m=><li key={m.id}>{identityName(m,t)} · {m.roles.map(v=>roleLabel(v,t)).join(', ')} · {m.grade} · <code>{m.full_inchikey||m.id}</code></li>)}</ul>
      {active.map(r=><details key={r.id}><summary>{names(r)} · Seed {r.seed??t('未知','Unknown')} · {r.adapter}</summary><dl className={css.details}>
        {Object.entries(r).map(([k,v])=><div key={k}><dt>{k}</dt><dd>{v==null?'—':typeof v==='object'?<code>{JSON.stringify(v)}</code>:String(v)}</dd></div>)}</dl></details>)}</details>
  </section>;
}
