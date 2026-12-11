'use client';
import Link from 'next/link';
import {useState} from 'react';
import {BatchAdmet} from './batch-admet';
import {useRouter} from 'next/navigation';
import {Admet,ParentAdmetSummary} from './admet-view';
import type {AdmetResult} from './admet-view';

import {DerivativeView} from './derivative-view';
import {metric} from './science-types';
import {currentContext,destination} from './navigation';
import {updateLocation,useSearch} from './research-context';
import type {Candidate,Derivative,Selection,Submit,Translate,Version} from './science-types';

function disposition(status:string,t:Translate){
  const labels:Record<string,[string,string]>={QUALIFIED:['合格身份','Qualified identity'],ALIAS:['同一身份的别名','Identity alias'],EXCLUDED:['阈值排除','Outside threshold'],INVALID:['输入异常','Invalid input']};
  return labels[status]?t(...labels[status]):t('等待检查','Pending review');
}
export function Rows({version,t}:{version:Version;t:Translate}){
  return <details data-testid="source-rows"><summary>{t('原始行与异常','Source rows and exceptions')} ({version.row_count})</summary>
    <div className="table-wrap"><table><thead><tr><th>{t('来源行','Source row')}</th><th>Mol ID</th><th>SMILES</th><th>Vina (kcal/mol)</th><th>DrugCLIP score</th><th>{t('结果','Disposition')}</th></tr></thead>
    <tbody>{version.rows.map(r=><tr key={r.ordinal}><td>{r.ordinal}</td><td>{r.mol_id||'—'}</td><td className="codecell">{r.smiles||'—'}</td><td>{metric(r.vina)}</td><td>{metric(r.drugclip)}</td><td>{disposition(r.status,t)}{r.error&&<small><code>{r.error}</code></small>}</td></tr>)}</tbody></table></div></details>;
}
const descriptorFields=[
  ['MW','MW','Da'],['ExactMW','Exact MW','Da'],['cLogP','cLogP',''],['TPSA','TPSA','Å²'],['HBD','HBD',''],
  ['HBA','HBA',''],['RotatableBonds','Rotatable bonds',''],['QED','QED',''],['FormalCharge','Formal charge','e'],['HeavyAtomCount','Heavy atoms','']
] as const;
function formula(c:Candidate){return metric(c.descriptors.Formula??c.identity.molecular_formula??c.identity.formula??c.descriptors.MolecularFormula);}
const rules:Record<string,string>={TERMINAL_F_TO_CL:'F → Cl',TERMINAL_CL_TO_F:'Cl → F',ALCOHOL_OH_TO_F:'OH → F',
  TERMINAL_F_TO_BR:"F → Br", TERMINAL_CL_TO_BR:"Cl → Br", TERMINAL_BR_TO_CL:"Br → Cl", TERMINAL_BR_TO_F:"Br → F", TERMINAL_F_TO_OH:"F → OH", TERMINAL_CL_TO_OH:"Cl → OH", AROMATIC_CH_TO_N:"Aryl CH → N"};
export function Chemistry({view,fixedParent,base,admetAvailable,admetResults,version,selections,derivatives,submit,busy,t}:{view:string;fixedParent?:Candidate;base:string;admetAvailable:boolean;admetResults:AdmetResult[];version:Version;selections:Selection[];derivatives:Derivative[];submit:Submit;busy:boolean;t:Translate}){

  const router=useRouter();
  const search=useSearch(),focus=new URLSearchParams(search).get('candidate');
  const [sort,setSort]=useState('input'),[reason,setReason]=useState(''),[site,setSite]=useState(''),[origin,setOrigin]=useState('MANUAL');
  const source=new Map(version.rows.filter(r=>r.identity_hash&&r.status==='QUALIFIED').map(r=>[r.identity_hash,r]));
  const ordered=[...version.candidates];
  const value=(m:Candidate)=>sort==='vina'?source.get(m.identity_hash)?.vina:sort==='drugclip'?source.get(m.identity_hash)?.drugclip:m.descriptors[sort];
  if(sort!=='input')ordered.sort((a,b)=>{
    const x=value(a),y=value(b);
    if(x==null||y==null)return Number(x==null)-Number(y==null);
    return (Number(x)-Number(y))*(sort==='drugclip'?-1:1);
  });
  const savedParent=view==='nominations' ? selections.find(s=>s.version_id===version.id) : undefined;
  const c=fixedParent??ordered.find(m=>m.identity_hash===focus)
    ??ordered.find(m=>m.identity_hash===savedParent?.identity_hash)??version.candidates[0];
  if(!c)return <p>{t('该版本没有合格分子。请查看原始行的处理结果。','No qualified molecules in this version. Review the source rows.')}</p>;
  const selection=selections.find(s=>s.version_id===version.id&&s.identity_hash===c.identity_hash);
  const edits=derivatives.filter(d=>d.version_id===version.id&&d.parent_identity_hash===c.identity_hash);
  const sites=c.edit_sites??[],chosen=sites.find(s=>s.atom_index+':'+s.rule===site)??sites[0];
  const editing=['local-edit','overview','research'].includes(view),admet=['admet','overview','research'].includes(view);
  const study=currentContext().study;
  const newScope=(m:Candidate)=>({source:version.source_id,version:version.id,candidate:m.identity_hash,derivative:null,pose:null,construct:null,generation:null,proposal:null});
  function choose(m:Candidate){setReason('');setSite('');updateLocation(newScope(m));}
  const reasons=[t('规范身份已核验，作为本轮比较母体。','Verified identity for the parent comparison.'),
    t('优先比较当前筛选版本的对接分数。','Prioritize the docking score in this screening version.'),
    t('保留该骨架用于衍生物性质比较。','Retain this scaffold for derivative property comparisons.')];
  async function nominate(m:Candidate){
    const text=m.identity_hash===c!.identity_hash&&reason.trim()?reason.trim():reasons[0];
    const result=await submit('/selection',{version_id:version.id,identity_hash:m.identity_hash,reason:text},t('已保存母体选择。','Parent selection saved.'));
    if(result && m.identity_hash!==c!.identity_hash)choose(m);
  }
  async function next(path:string, nextView:'target-fishing'|'reports', body:Record<string,unknown>){
    if(await submit(path,body,t('已保存。','Saved.')))router.push(destination(nextView,study,newScope(c!)));
  }
  return <div id="parent-selection" data-testid="candidate-comparison" data-version={version.id}>
    {view==='nominations'&&<nav className="actions" aria-label={t('母体优选操作','Parent prioritization actions')}>
      <strong>{c.mol_id}</strong>
      <Link href={destination('literature',study,{...newScope(c),tab:'comparison'})}>{t('与参考物比较','Compare with references')}</Link>
    </nav>}
    {!fixedParent&&<>
{view!=='candidates'&&<h3>{t('候选比较','Candidate comparison')}</h3>}
    <label className="compact">{t('排序依据','Sort by')}<select value={sort} onChange={e=>setSort(e.target.value)}><option value="input">{t('来源顺序','Source order')}</option><option value="vina">Vina ↑</option><option value="drugclip">DrugCLIP ↓</option><option value="MW">MW ↑</option><option value="cLogP">cLogP ↑</option></select></label>
    {view!=='candidates'&&<p data-testid="candidate-threshold">{version.threshold===null?t('全部记录','All records'):'Vina < '+version.threshold+' kcal/mol'} · {t('阈值命中','Threshold hits')} {version.hit_count}/{version.row_count} · {t('合格身份','Qualified identities')} {version.unique_count}</p>}
    <div className="table-wrap"><table><thead><tr><th>Mol ID</th><th>{t('二维结构','2D structure')}</th><th>{t('来源行','Source row')}</th><th>Vina (kcal/mol)</th><th>DrugCLIP score</th><th>{t('分子式','Formula')}</th><th>MW (Da)</th><th>cLogP</th><th>TPSA (Å²)</th><th>{t('来源别名','Source aliases')}</th>{view==='candidates'&&<th>{t('分析','Analyze')}</th>}</tr></thead>
    <tbody>{ordered.map(m=>{const row=source.get(m.identity_hash);return <tr key={m.identity_hash} data-testid="candidate-row" data-identity={m.identity_hash}><td>{m.svg&&<img data-research-figure="" style={{width:85,height:60,objectFit:'contain'}} alt={m.mol_id+' · 2D'} src={'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(m.svg)}/>}<button type="button" className="textbtn" aria-pressed={m.identity_hash===c.identity_hash} onClick={()=>choose(m)}>{m.mol_id}</button></td>
    <td>{m.svg?<img loading="lazy" width={72} height={48} style={{objectFit:'contain'}} src={'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(m.svg)} alt={m.mol_id+' · 2D'}/>: '—'}</td><td>{metric(row?.ordinal)}</td><td>{metric(row?.vina)}</td><td>{metric(row?.drugclip)}</td><td>{formula(m)}</td><td>{metric(m.descriptors.MW)}</td><td>{metric(m.descriptors.cLogP)}</td><td>{metric(m.descriptors.TPSA)}</td><td>{Array.from(new Set(m.aliases)).filter(a=>a!==m.mol_id).join(', ')||'—'}</td>{view==='candidates'&&<td><button disabled={busy||selections.some(s=>s.identity_hash===m.identity_hash&&s.version_id===version.id)} onClick={()=>void nominate(m)}>
      {selections.some(s=>s.identity_hash===m.identity_hash&&s.version_id===version.id)?t('已选母体','Selected parent'):t('设为母体','Set as parent')}</button><br/><Link href={destination('admet',study,newScope(m))} aria-label={'ADMET · '+m.mol_id}>ADMET</Link><br/><Link href={destination('literature',study,{...newScope(m),tab:'comparison'})} aria-label={t('与参考物比较','Compare with references')+' · '+m.mol_id}>{t('与参考物比较','Compare with references')}</Link></td>}</tr>;})}</tbody></table></div>
    <p><small>{t('分数取自合格身份的首条来源记录。DrugCLIP 为无量纲模型分数。','Scores are from each identity’s first qualifying source row. The DrugCLIP model score is unitless.')}</small></p>
    {view==='candidates'&&<nav className="actions" aria-label={t('当前分子操作','Selected molecule actions')}><strong>{c.mol_id}</strong>
      <Link href={destination('admet',study,newScope(c))}>ADMET</Link>
      <Link href={destination('literature',study,{...newScope(c),tab:'comparison'})}>{t('参考物比较','Reference comparison')}</Link>
      <Link href={destination('constructs',study,{...newScope(c),reference:null})}>{t('可用结构','Available structures')}</Link>
      <Link href={destination('syncraft',study,{...newScope(c),parent:null})}>SynCraft</Link></nav>}
    <div className="molecule" data-testid="candidate-structure" data-identity={c.identity_hash}><div><h3>{c.mol_id} · {formula(c)}</h3><small>Canonical isomeric SMILES</small><p className="mono">{c.identity.canonical_isomeric_smiles||'—'}</p><small>InChIKey</small><p className="mono">{c.identity.full_inchikey||'—'}</p><small>{t('二维结构与描述符','2D structure and descriptors')} · RDKit {c.tool_version}</small></div>
    {c.svg?<img className="mol-image" src={'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(c.svg)} alt={t('分子二维结构','2D molecular structure')+' '+c.mol_id}/>:<p>{t('该记录缺少二维结构。','2D structure unavailable for this record.')}</p>}</div>
    <dl className="metrics" data-testid="candidate-descriptors">{descriptorFields.map(([key,label,unit])=><div key={key}><dt>{label}{unit?' ('+unit+')':''}</dt><dd>{metric(c.descriptors[key])}</dd></div>)}</dl>
    </>}
    {(view==='candidates'||view==='nominations'||editing)&&(!fixedParent||!selection)&&<form onSubmit={e=>{e.preventDefault();void submit('/selection',{version_id:version.id,identity_hash:c.identity_hash,reason:reason.trim()},t('已保存母体选择。','Parent selection saved.'));}}>
    <h3>{t('人工母体选择','Manual parent selection')}</h3>{selection&&<p>{t('已登记的理由','Saved rationale')} · {selection.reason}</p>}
    {view==='candidates'&&<div className="actions">{reasons.map(r=><button key={r} type="button" aria-pressed={r===reason} onClick={()=>setReason(r)}>{r}</button>)}</div>}
    <label>{t('选择理由','Selection rationale')}<input required maxLength={500} value={reason} onChange={e=>setReason(e.target.value)}/></label><button disabled={!reason.trim()||busy}>{t('保存母体选择','Save parent selection')}</button></form>}
    {view==='candidates'&&<>{selection&&<nav className="actions" aria-label={t('母体下一步','Parent next steps')}>
      <Link href={destination('syncraft',study,{...newScope(c),parent:c.identity_hash})}>{t('进入 SynCraft 改构','Open SynCraft')}</Link>
      <button disabled={busy} onClick={()=>void next('/fishing/handoffs','target-fishing',{version_id:version.id,identity_hash:c.identity_hash})}>{t('生成靶点反钓查询包','Generate target-fishing query package')}</button>
      <Link href={destination('research-agent',study,newScope(c))}>{t('发起云端 Boltz-2 预测','Plan a cloud Boltz-2 prediction')}</Link>
      <button disabled={busy} onClick={()=>void next('/reports','reports',{version_id:version.id})}>{t('一键生成双语科研报告','Generate bilingual reports')}</button>
    </nav>}<BatchAdmet base={base} version={version} results={admetResults} available={admetAvailable} submit={submit} busy={busy} t={t}/></>}
    {admet&&<Admet key={version.id+c.identity_hash} localAvailable={admetAvailable} base={base} version={version.id} candidate={c} results={admetResults} submit={submit} busy={busy} t={t}/>}
    {editing&&<section><h3>{t('确定性化学编辑','Deterministic chemical editing')}</h3>
      {!chosen?<p>{t('该分子缺少适用于当前规则的位点。','No eligible site for the available rules.')}</p>:<form onSubmit={e=>{e.preventDefault();void submit('/edits',{version_id:version.id,identity_hash:c.identity_hash,origin,rule:chosen.rule,atom_index:chosen.atom_index},t('衍生物及母子关系已登记。','Derivative and lineage saved.'));}}>
      <div className="fields"><label>{t('编辑来源','Edit origin')}<select value={origin} onChange={e=>setOrigin(e.target.value)}><option value="MANUAL">{t('人工选择','Manual selection')}</option><option value="RULE">{t('规则枚举','Rule enumeration')}</option></select></label>
      <label>{t('编辑位点','Editing site')}<select value={chosen.atom_index+':'+chosen.rule} onChange={e=>setSite(e.target.value)}>{sites.map(s=><option key={s.atom_index+':'+s.rule} value={s.atom_index+':'+s.rule}>{t('原子索引','Atom index')} {s.atom_index} · {rules[s.rule]??s.rule}</option>)}</select></label></div>
      {!selection&&<small>{t('请先保存此母体的选择理由。','Save a rationale for this parent first.')}</small>}
      <button disabled={busy||!selection}>{t('执行规则编辑','Apply rule edit')}</button></form>}
      {edits.map(d=><DerivativeView key={d.id} record={d} t={t} parentAdmet={<ParentAdmetSummary results={admetResults} version={version.id} candidate={c} t={t}/>}/>)}</section>}
  </div>;
}