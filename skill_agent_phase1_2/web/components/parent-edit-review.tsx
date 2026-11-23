'use client';
import {useState} from 'react';
import {api,mutate} from '@/lib/platform-api';
import {useWorkspaceLanguage} from './workspace-language';

type Preview={source:{source_run_id:string;parent_id:string;full_inchikey:string};review_sha256:string;mapped_smiles:string;
  atom_maps:number[];possible_sites:{editable_map:number;anchor_map:number;rule:string}[];structure_svg:string};
export function ParentEditReview({study,molecule,inchikey,onRegistered}:{study:string;molecule:string;inchikey:string;onRegistered:()=>void}){
  const en=useWorkspaceLanguage().language==='en';
  const [preview,setPreview]=useState<Preview|null>(null),[selected,setSelected]=useState<number[]>([]);
  const [busy,setBusy]=useState(false),[error,setError]=useState(false);
  const path='/researches/'+encodeURIComponent(study)+'/parents/'+encodeURIComponent(molecule)+'/edit-catalog';
  async function observe(){
    setBusy(true);setError(false);
    try{
      const item=await api<Preview>(path+'/preview');
      if(item.source.parent_id!==molecule||item.source.full_inchikey!==inchikey)throw Error('Review source mismatch');
      setPreview(item);setSelected([]);
    }catch{setError(true);}finally{setBusy(false);}
  }
  const reviewed=preview?.possible_sites.filter(s=>selected.includes(s.editable_map))??[];
  const editable=new Set(reviewed.flatMap(s=>[s.anchor_map,s.editable_map]));
  const protectedMaps=preview?.atom_maps.filter(n=>!editable.has(n))??[];
  async function register(){
    if(!preview||!reviewed.length)return;
    setBusy(true);setError(false);
    try{
      await mutate(path,{source_run_id:preview.source.source_run_id,review_sha256:preview.review_sha256,rule:'TERMINAL_HALOGEN_TO_EXPLICIT_H_V1',
        editable_maps:reviewed.map(s=>s.editable_map),protected_maps:protectedMaps});
      onRegistered();
    }catch{setError(true);}finally{setBusy(false);}
  }
  return <section>{!preview?<button className="research-button" disabled={busy} onClick={observe}>{en?'Review possible edit sites':'审阅可能编辑的原子'}</button>:<>
    <h3>{en?'Mapped parent structure':'母体原子映射'}</h3>
    <img style={{maxWidth:'100%',height:'auto'}} alt={en?'Registered parent with atom map numbers':'带原子映射编号的登记母体'}
      src={'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(preview.structure_svg)}/>
    {preview.possible_sites.length>0?<><p>{en?'Select terminal halogens permitted for replacement with hydrogen.':'勾选允许氢替换的末端卤素。'}</p>
      <fieldset disabled={busy} className="selection-settings"><legend>{en?'Editable atom / anchor':'可编辑原子 / 锚点'}</legend>
        {preview.possible_sites.map(site=><label key={site.editable_map}><input type="checkbox" checked={selected.includes(site.editable_map)}
          onChange={e=>setSelected(e.target.checked?[...selected,site.editable_map]:selected.filter(n=>n!==site.editable_map))}/> {site.editable_map} / {site.anchor_map}</label>)}</fieldset>
      <details><summary>{en?'Protected atom maps':'受保护的原子映射'} ({protectedMaps.length})</summary><p>{protectedMaps.join(', ')}</p></details>
      <button className="research-button" disabled={!reviewed.length||busy} onClick={register}>{en?'Register reviewed local rule catalog':'登记已审阅的本地规则目录'}</button></>:
      <p>{en?'The reviewed rule has no legal edit site on this parent.':'本母体在当前规则下没有合法编辑位点。'}</p>}
    </>}{error&&<p role="alert">{en?'Edit-site review could not be verified for this parent.':'当前母体的编辑位点审阅未通过核验。'}</p>}</section>;
}
