'use client';
import {useState} from 'react';
import {mutate} from '@/lib/platform-api';

type Structure={source:string;id:string;method?:string;chain_coverage?:string};
type Target={structures?:Structure[];coordinate_assessments?:{pdb_id:string;title?:string;components?:string[]}[]};
type Evidence={structure:{artifact_id:string};chains:Record<string,{canonical_positions:number[];unmapped:number}>;
  title:string;hetero_components:string[];binding_annotations:{start:number;end:number;ligand?:string}[]};

export function ConstructDecision(props:{researchId:string;revision:string;target:unknown;en:boolean;onSaved:()=>void}){
  return <DecisionForm key={props.researchId+props.revision} {...props}/>;
}
function DecisionForm({researchId,revision,target,en,onSaved}:{researchId:string;revision:string;target:unknown;en:boolean;onSaved:()=>void}){
  const structures=((target as Target|null)?.structures||[]).filter(item=>item.source==='PDB');
  const assessments=(target as Target|null)?.coordinate_assessments||[];
  const [pdb,setPdb]=useState(''),[evidence,setEvidence]=useState<Evidence|null>(null);
  const [chain,setChain]=useState(''),[region,setRegion]=useState(''),[ligand,setLigand]=useState(''),[why,setWhy]=useState('');
  const [working,setWorking]=useState(false),[error,setError]=useState(''),[saved,setSaved]=useState(false);
  const path='/researches/'+encodeURIComponent(researchId)+'/preflight/';
  const positions=region.trim().split(/[ ,，]+/).map(Number);
  const valid=Boolean(evidence && chain && positions.every(p=>Number.isInteger(p)&&evidence.chains[chain]?.canonical_positions.includes(p)) && ligand.trim() && why.trim());
  async function inspect(id:string){
    setPdb(id);setEvidence(null);setSaved(false);setError('');setWhy('');setLigand('');setRegion('');
    if(!id)return;
    setWorking(true);
    try{
      const data=await mutate<Evidence>(path+'coordinate-evidence',{revision,pdb_id:id});
      const eligible=Object.keys(data.chains).filter(c=>!data.chains[c].unmapped);
      setEvidence(data);setChain(eligible.length===1?eligible[0]:'');
      if(eligible.length===1){
        setRegion(data.binding_annotations.filter(f=>f.start===f.end && data.chains[eligible[0]].canonical_positions.includes(f.start)).map(f=>f.start).join(', '));
      }
    }catch{setError(en?'The registered target and public coordinates could not be verified.':'未能核验本研究靶点和公开坐标。');}
    finally{setWorking(false);}
  }
  async function save(){
    if(!valid||!evidence)return;
    setWorking(true);setError('');
    try{
      await mutate(path+'construct-decision',{revision,pdb_id:pdb,structure_id:evidence.structure.artifact_id,chain,
        binding_region:Array.from(new Set(positions)),reference_ligand:ligand.trim(),rationale:why.trim()});
      setSaved(true);onSaved();
    }catch{setError(en?'The proposal could not be registered for this study revision.':'未能为当前研究修订登记此方案。');}
    finally{setWorking(false);}
  }
  if(!structures.length)return null;
  return <details><summary>{en?'Review receptor and binding region':'审阅受体结构与结合区域'}</summary>
    {assessments.some(a=>a.title)&&<ul>{assessments.filter(a=>a.title).map(a=><li key={a.pdb_id}>
      <strong>{a.pdb_id}</strong> · {a.title} {a.components?.length? ' · '+a.components.join(', '):''}
    </li>)}</ul>}
    <label>{en?'Experimental structure':'实验结构'} <select disabled={working||saved} value={pdb} onChange={e=>void inspect(e.target.value)}>
      <option value="">{en?'Select a public PDB entry':'选择公开 PDB 条目'}</option>
      {structures.map(s=><option key={s.id} value={s.id}>{s.id} · {s.method} · {s.chain_coverage}</option>)}
    </select></label>
    {evidence&&<fieldset disabled={working||saved}><legend>{en?'Scientific proposal':'科研方案'}</legend>
      <p>{evidence.title}</p>
      <label>{en?'Receptor chain':'受体链'} <select value={chain} onChange={e=>setChain(e.target.value)}>
        <option value="">—</option>{Object.entries(evidence.chains).map(([id,c])=><option key={id} value={id} disabled={c.unmapped>0}>
          {id} · {c.canonical_positions.length} {en?'mapped residues':'个已映射残基'} · {c.unmapped} {en?'unmapped':'个未映射'}
        </option>)}</select></label>
      <p>{en?'Coordinate components':'坐标中登记的组分'} · {evidence.hetero_components.join(', ')||'—'}</p>
      <label>{en?'Reference ligand or explicit absence':'参考配体或已确认的缺失情况'} <input value={ligand} maxLength={100} onChange={e=>setLigand(e.target.value)}/></label>
      <label>{en?'Canonical binding residues':'结合区 canonical 残基'} <input value={region} onChange={e=>setRegion(e.target.value)}/></label>
      <label>{en?'Receptor state and rationale for this research':'受体状态与本研究选择依据'} <textarea value={why} maxLength={1200} onChange={e=>setWhy(e.target.value)}/></label>
      <button type="button" disabled={!valid} onClick={()=>void save()}>{en?'Record proposal for review':'登记方案并送审'}</button>
    </fieldset>}
    <p role="status">{error||(working?(en?'Checking evidence…':'正在核验资料…'):saved?(en?'Proposal recorded. Scientific preparation will resume.':'方案已登记，后台将继续准备。'):'')}</p>
  </details>;
}
