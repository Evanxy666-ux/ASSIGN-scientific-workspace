'use client';
import {useState} from 'react';
import {DerivativeView} from './derivative-view';
import {Admet} from './admet-view';
import type {AdmetResult} from './admet-view';
import {metric} from './science-types';
import type {Candidate,Derivative,Selection,Submit,Translate,Version} from './science-types';
function rowStatus(v:string,t:Translate) {
  return ({QUALIFIED:t('合格身份','Qualified identity'),ALIAS:t('同一身份的来源行','Alias of a qualified identity'),EXCLUDED:t('阈值排除','Outside threshold'),INVALID:t('输入异常','Invalid input')} as Record<string,string>)[v]||t('等待检查','Pending review');
}
function rowIssue(code:string,t:Translate) {
  if(/STEREO|CHIRAL/.test(code))return t('立体化学未明确或不一致','Stereochemistry is unspecified or inconsistent');
  if(/SMILES|SANITI|MOL_PARSE/.test(code))return t('分子结构无法解析','Molecular structure could not be parsed');
  if(/VINA|NUMBER|SCORE/.test(code))return t('分数字段缺少有效数值','Invalid or missing score');
  if(/MOL_ID|DUPLICATE_ID/.test(code))return t('分子编号缺失或存在冲突','Missing or conflicting molecule ID');
  return t('此行未通过输入校验','This row failed input validation');
}
export function Rows({version,t}:{version:Version;t:Translate}){
  return <details><summary>{t('原始行与异常','Source rows and exceptions')} ({version.row_count})</summary><div className="table-wrap"><table><thead><tr><th>{t('行','Row')}</th><th>Mol ID</th><th>SMILES</th><th>{t('结果','Disposition')}</th></tr></thead>
  <tbody>{version.rows.map((r,i)=><tr key={i}><td>{r.ordinal}</td><td>{r.mol_id||'—'}</td><td className="codecell">{r.smiles||'—'}</td><td>{rowStatus(r.status,t)}{r.error&&<small>{rowIssue(r.error,t)} <code>{r.error}</code></small>}</td></tr>)}</tbody></table></div></details>;
}
function metricOf(c:Candidate,k:string){return k==='formula'?(c.identity.molecular_formula??c.identity.formula??c.descriptors.MolecularFormula??c.descriptors.Formula??c.descriptors.formula):c.descriptors[k];}
export function Chemistry({view,base,admetAvailable,admetResults,version,selections,derivatives,submit,busy,t}:{view:string;base:string;admetAvailable:boolean;admetResults:AdmetResult[];version:Version;selections:Selection[];derivatives:Derivative[];submit:Submit;busy:boolean;t:Translate}){
  const [focus,setFocus]=useState(''),[sort,setSort]=useState('input'),[reason,setReason]=useState(''),[site,setSite]=useState(''),[editOrigin,setEditOrigin]=useState('MANUAL');
  const ordered=[...version.candidates];
  if(sort!=='input')ordered.sort((a,b)=>{const x=metricOf(a,sort),y=metricOf(b,sort);return (typeof x==='number'?x:Infinity)-(typeof y==='number'?y:Infinity);});
  const c=ordered.find(r=>r.identity_hash===focus)||ordered[0];
  if(!c)return <p>{t('该版本没有合格分子。请查看原始行的处理结果。','No qualified molecules in this version. Review the source rows.')}</p>;
  const selection=selections.find(s=>s.version_id===version.id&&s.identity_hash===c.identity_hash);
  const ruleName=(rule:string)=>({TERMINAL_F_TO_CL:'F → Cl',TERMINAL_CL_TO_F:'Cl → F',ALCOHOL_OH_TO_F:'OH → F'} as Record<string,string>)[rule]||rule;
  const sites=c.edit_sites||[],chosen=sites.find(s=>s.atom_index+':'+s.rule===site)??sites[0];
  return <div><h3>{t('候选比较','Candidate comparison')}</h3><label className="compact">{t('排序依据','Sort by')}<select value={sort} onChange={e=>setSort(e.target.value)}><option value="input">{t('来源顺序','Source order')}</option><option value="MW">{t('分子量升序','Molecular weight, ascending')}</option><option value="cLogP">cLogP ↑</option></select></label>
    <div className="table-wrap"><table><thead><tr><th>Mol ID</th><th>{t('分子式','Formula')}</th><th>MW (Da)</th><th>cLogP</th><th>TPSA (Å²)</th><th>{t('来源别名','Source aliases')}</th></tr></thead>
    <tbody>{ordered.map(m=><tr key={m.identity_hash}><td><button className="textbtn" aria-pressed={c.identity_hash===m.identity_hash} onClick={()=>{setFocus(m.identity_hash);setReason('');setSite('');}}>{m.mol_id}</button></td><td>{metric(metricOf(m,'formula'))}</td><td>{metric(metricOf(m,'MW'))}</td><td>{metric(metricOf(m,'cLogP'))}</td><td>{metric(metricOf(m,'TPSA'))}</td><td>{(m.aliases||[]).join(', ')||'—'}</td></tr>)}</tbody></table></div>
    <div className="molecule"><div><h3>{c.mol_id}</h3><p className="mono">{c.identity.canonical_isomeric_smiles||c.smiles}</p>{c.identity.full_inchikey&&<p className="mono">{c.identity.full_inchikey}</p>}
      <p>{t('来源：本地 RDKit 确定性计算。','Source: deterministic local RDKit analysis.')}</p></div>
      {c.svg&&<img className="mol-image" src={'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(c.svg)} alt={t('分子二维结构','2D molecular structure')+' '+c.mol_id}/>}</div>
    <form onSubmit={e=>{e.preventDefault();void submit('/selection',{version_id:version.id,identity_hash:c.identity_hash,reason:reason.trim()},t('已保存母体选择。','Parent selection saved.'));}}>
      <h3>{t('人工母体选择','Manual parent selection')}</h3>{selection&&<p>{t('已登记的理由','Saved rationale')} · {selection.reason}</p>}
      <label>{t('选择理由','Selection rationale')}<input required maxLength={500} value={reason} onChange={e=>setReason(e.target.value)}/></label><button disabled={!reason.trim()||busy}>{t('保存母体选择','Save parent selection')}</button></form>
    {['admet','overview','research'].includes(view)&&<Admet key={c.identity_hash} localAvailable={admetAvailable} base={base} version={version.id} candidate={c} results={admetResults} submit={submit} busy={busy} t={t}/>}
    {['syncraft','overview','research'].includes(view)&&<details><summary>{t('确定性化学编辑','Deterministic chemical editing')}</summary>
      {!chosen?<p>{t('该分子没有适用于已核验编辑规则的位点。','No sites qualify under the verified editing rules.')}</p>:
       <form onSubmit={e=>{e.preventDefault();void submit('/edits',{version_id:version.id,identity_hash:c.identity_hash,origin:editOrigin,rule:chosen.rule,atom_index:chosen.atom_index},t('衍生物及母子关系已登记。','Derivative and lineage saved.'));}}>
       <label>{t('编辑来源','Edit origin')}<select value={editOrigin} onChange={e=>setEditOrigin(e.target.value)}><option value="MANUAL">{t('人工选择','Manual selection')}</option><option value="RULE">{t('规则枚举','Rule enumeration')}</option></select></label><label>{t('编辑位点','Editing site')}<select value={chosen.atom_index+':'+chosen.rule} onChange={e=>setSite(e.target.value)}>{sites.map(s=><option key={s.atom_index+':'+s.rule} value={s.atom_index+':'+s.rule}>{t('原子索引','Atom index')} {s.atom_index} · {ruleName(s.rule)}</option>)}</select></label>
       <button disabled={busy}>{t('执行规则编辑','Apply rule edit')}</button></form>}
      {derivatives.filter(d=>d.parent_identity_hash===c.identity_hash).map((d,i)=><DerivativeView key={d.child_identity_hash+i} record={d} t={t}/>)}</details>}
  </div>;
}
