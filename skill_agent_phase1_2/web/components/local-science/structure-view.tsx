'use client';
import {useState} from 'react';
import {HistoricalPanel} from './historical-panel';
import {CoordinateView} from './coordinate-view';
import type {Submit,Translate} from './science-types';
type Analysis={id:string;xml_sha256?:string;input_sha256?:{analyzed_pdb?:string};canonical_coverage?:number[];residue_mapping?:{chain:string;auth_seq_id:number;insertion_code:string;aa:string;canonical_position:number}[];contacts?:{canonical_position?:number;export_resseq?:number;aa?:string;interaction_type?:string}[];contact_count?:number;status?:string;origin?:string};
function analysis(value:unknown):value is Analysis{return Boolean(value)&&typeof value==='object'&&'id' in (value as object)&&typeof (value as Analysis).id==='string';}
type Comparison={id:string;input_ids:string[];jaccard:number|null;shared:number[];union:number[];coverage:number[]};
function comparison(row:unknown):row is Comparison{
  if(!row||typeof row!=='object')return false;
  const v=row as Partial<Comparison>;
  return typeof v.id==='string'&&Array.isArray(v.input_ids)&&v.input_ids.every(id=>typeof id==='string')&&
    (typeof v.jaccard==='number'||v.jaccard===null)&&Array.isArray(v.shared)&&Array.isArray(v.union)&&Array.isArray(v.coverage);
}
export function Contacts({studyBase,data,comparisons=[],submit,busy,t}:{studyBase:string;data:unknown[];comparisons?:unknown[];submit:Submit;busy:boolean;t:Translate}){
  const [structure,setStructure]=useState<File|null>(null),[ligand,setLigand]=useState<File|null>(null);
  const [smiles,setSmiles]=useState(''),[protein,setProtein]=useState(''),[chain,setChain]=useState(''),[resname,setResname]=useState(''),[resseq,setResseq]=useState('');
  const [sequence,setSequence]=useState(''),[start,setStart]=useState(''),[left,setLeft]=useState(''),[right,setRight]=useState('');
  const [warning,setWarning]=useState(''),[score,setScore]=useState<number|null>(null);
  const rows=data.filter(analysis);
  async function process(){
    if(!structure||!ligand)return;
    setWarning('');
    if(structure.size+ligand.size>3500000){setWarning(t('输入文件过大，无法通过本地接口处理。','The files exceed the local request limit.'));return;}
    try{
      const [structure_text,ligand_sdf]=await Promise.all([structure.text(),ligand.text()]);
      await submit('/contacts',{structure_format:/\.(cif|mmcif)$/i.test(structure.name)?'mmcif':'pdb',structure_text,ligand_sdf,ligand_smiles:smiles.trim(),
        protein_chain:protein.trim(),ligand_chain:chain.trim(),ligand_resname:resname.trim(),ligand_resseq:Number(resseq),canonical_sequence:sequence.replace(/\s/g,'').toUpperCase(),canonical_start:Number(start)},t('结构接触分析已登记。','Structure contact analysis registered.'));
    }catch{setWarning(t('无法读取所选文件。请重新选择。','Unable to read the selected files. Select them again.'));}
  }
  async function compare(){
    setScore(null);const result=await submit('/contacts/compare',{left_id:left,right_id:right},t('已完成可比性检查。','Comparability check finished.'));
    if(result&&typeof result==='object'&&'jaccard' in result&&typeof result.jaccard==='number')setScore(result.jaccard);
  }
  return <><HistoricalPanel key={studyBase} base={studyBase} t={t}/><section className="panel"><details><summary>{t('结构接触分析与比较','Structure contacts and comparison')}</summary><p>{t('使用已取得的结构、配体及参考序列。本地 PLIP、可靠原子映射和残基编号为接触分析提供依据。','Use an existing structure, ligand and reference sequence. Local PLIP, atom mapping and residue numbering support contact analysis.')}</p>
    <form onSubmit={e=>{e.preventDefault();void process();}}>
      <label>{t('复合物结构 PDB / mmCIF','Complex structure PDB / mmCIF')}<input type="file" required accept=".pdb,.cif,.mmcif" onChange={e=>setStructure(e.target.files?.[0]||null)}/></label>
      <label>{t('参考配体 SDF','Reference ligand SDF')}<input type="file" required accept=".sdf" onChange={e=>setLigand(e.target.files?.[0]||null)}/></label>
      <label>{t('配体异构 SMILES','Ligand isomeric SMILES')}<input required value={smiles} onChange={e=>setSmiles(e.target.value)}/></label>
      <div className="fields"><label>{t('受体链','Receptor chain')}<input required value={protein} onChange={e=>setProtein(e.target.value)}/></label><label>{t('配体链','Ligand chain')}<input required value={chain} onChange={e=>setChain(e.target.value)}/></label>
      <label>{t('配体残基名','Ligand residue name')}<input required value={resname} onChange={e=>setResname(e.target.value)}/></label><label>{t('配体残基编号','Ligand residue number')}<input required type="number" step="1" value={resseq} onChange={e=>setResseq(e.target.value)}/></label></div>
      <label>{t('参考蛋白序列','Canonical protein sequence')}<textarea required rows={3} value={sequence} onChange={e=>setSequence(e.target.value)}/></label>
      <label>{t('对应参考起始编号','Canonical start position')}<input required type="number" step="1" min="1" value={start} onChange={e=>setStart(e.target.value)}/></label>
      <button disabled={busy}>{t('分析结构接触','Analyze structure contacts')}</button>
      {warning&&<p role="alert" className="error">{warning}</p>}
    </form>
    {rows.map(r=><article className="report" key={r.id}><strong>{t('结构分析','Structure analysis')} · {r.id.slice(0,12)}</strong>
      <p>{t('接触事件','Contact events')} · {Array.isArray(r.contacts)?r.contacts.length:t('待验证','Unverified')}</p>
      {r.input_sha256?.analyzed_pdb&&<CoordinateView path={studyBase+'/contacts/'+encodeURIComponent(r.id)+'/structure'} expected={r.input_sha256.analyzed_pdb} residues={(r.contacts||[]).flatMap(c=>typeof c.export_resseq==='number'?[c.export_resseq]:[])} t={t}/>}
      {!!r.residue_mapping?.length&&<details><summary>{t('经核验的残基编号映射','Verified residue numbering')} ({r.residue_mapping.length})</summary><div className="table-wrap"><table><thead><tr><th>{t('原始链','Original chain')}</th><th>{t('原始编号','Author number')}</th><th>{t('残基','Residue')}</th><th>{t('参考编号','Canonical position')}</th></tr></thead><tbody>{r.residue_mapping.map((m,i)=><tr key={i}><td>{m.chain}</td><td>{m.auth_seq_id}{m.insertion_code}</td><td>{m.aa}</td><td>{m.canonical_position}</td></tr>)}</tbody></table></div></details>}
      {r.contacts?.length ? <div className="table-wrap"><table><thead><tr><th>{t('参考残基编号','Canonical position')}</th><th>{t('残基','Residue')}</th><th>{t('作用类型','Interaction type')}</th></tr></thead><tbody>{r.contacts.map((c,i)=><tr key={i}><td>{c.canonical_position??'—'}</td><td>{c.aa??'—'}</td><td>{c.interaction_type??'—'}</td></tr>)}</tbody></table></div>:null}
      {r.xml_sha256&&<a download href={'/api/v1'+studyBase+'/contacts/'+encodeURIComponent(r.id)+'/xml'}>{t('下载原始 PLIP XML','Download original PLIP XML')}</a>}</article>)}
    {rows.length>=2&&<form onSubmit={e=>{e.preventDefault();void compare();}}><h3>{t('接触比较','Contact comparison')}</h3><div className="fields">{[true,false].map(first=><label key={String(first)}>{first?t('第一项结构分析','First analysis'):t('第二项结构分析','Second analysis')}<select required value={first?left:right} onChange={e=>{(first?setLeft:setRight)(e.target.value);setScore(null);}}><option value="">{t('选择已登记分析','Choose a registered analysis')}</option>{rows.map(r=><option key={r.id} value={r.id}>{r.id.slice(0,12)}</option>)}</select></label>)}</div><button disabled={busy||!left||!right||left===right}>{t('比较残基接触','Compare residue contacts')}</button>{score!=null&&<p>Jaccard · {score}</p>}</form>}</details>
    {comparisons.filter(comparison).map(c=><article className="report" key={c.id} data-testid="saved-contact-comparison">
      <h3>{t('已保存的接触比较','Saved contact comparison')}</h3>
      <p>{c.input_ids.map(id=>id.slice(0,12)).join(' / ')}</p>
      <dl className="metrics"><div><dt>{t('残基 Jaccard','Residue Jaccard')}</dt><dd>{c.jaccard===null?t('无接触并集','Empty contact union'):Number(c.jaccard.toFixed(4))}</dd></div>
      <div><dt>{t('交集 / 并集','Intersection / union')}</dt><dd>{c.shared.length} / {c.union.length}</dd></div>
      <div><dt>{t('共同覆盖残基','Residues in common coverage')}</dt><dd>{c.coverage.length}</dd></div></dl>
      <details><summary>{t('查看参考编号','View canonical positions')}</summary>
      <p>{t('共享接触','Shared contacts')} · {c.shared.join(', ')||'∅'}</p>
      <p>{t('接触并集','Contact union')} · {c.union.join(', ')||'∅'}</p>
      <p>{t('共同覆盖范围','Common coverage')} · {c.coverage.join(', ')}</p></details></article>)}
    </section></>;
}
