'use client';
import {useEffect,useState} from 'react';
import {api,mutate} from '@/lib/platform-api';

const roles = [
  ['uniprot','UniProt 条目','UniProt entry','.json'],
  ['structure','实验或预测结构','Experimental or predicted structure','.pdb'],
  ['construct','构建体定义','Construct definition','.json'],
  ['native_policy','执行器靶点规则','Native target policy','.json'],
  ['mapping','残基映射','Residue mapping','.json'],
  ['msa_raw','原始 MSA','Original MSA','.csv'],
  ['msa_processed','处理后的 MSA','Processed MSA','.npz'],
  ['d2_protocol','D2 协议','D2 protocol','.json'],
] as const;
export const prospectiveSourceFilename = Object.fromEntries(roles.map(([role,,,extension])=>[role,role+extension]));
const requirements:Record<string,[string,string]>={
  uniprot:['提供有版本号、序列及物种的人源 canonical UniProt 原始响应。','Use a versioned canonical human UniProt response with its sequence and organism.'],
  structure:['提供具有链、canonical 残基编号及结合区坐标的原始 PDB，注明结构来源。','Use the sourced PDB with chain, canonical numbering and resolved binding-region coordinates.'],
  construct:['使用已审核的构建体定义，核对序列、连续边界和科学依据。','Provide the reviewed construct definition, with sequence, contiguous boundaries and rationale.'],
  native_policy:['使用与本研究构建体匹配的执行器靶点规则，含锚点和协议来源。','Use the matching target policy, including binding anchors and the protocol source.'],
  mapping:['提供与原始 UniProt 和构建体绑定的逐残基 canonical 映射。','Supply residue-level canonical mapping bound to the original UniProt entry and construct.'],
  msa_raw:['提供与提交构建体序列匹配的原始 MSA CSV。','Provide the original MSA CSV for the exact submitted construct sequence.'],
  msa_processed:['提供由该 MSA 处理得到的 NPZ，并保留原始配对关系。','Supply the processed NPZ paired with the original MSA.'],
  d2_protocol:['提供登记的模型、权重哈希、参数及 Seed 规则。','Specify the registered model, weight hashes, parameters and seed policy.'],
};

export function ProspectiveSourceUpload({study,en,onSaved}:{study:string;en:boolean;onSaved:()=>void}){
  const [role,setRole]=useState<string>('uniprot'),[source,setSource]=useState(''),[file,setFile]=useState<File|null>(null);
  const [busy,setBusy]=useState(false),[result,setResult]=useState<'saved'|'error'|null>(null),[revision,reset]=useState(0);
  type PublicSource={artifact_id:string;sha256:string;accession:string;entry_version:number;sequence_version:number};
  const [publicSources,setPublicSources]=useState<PublicSource[]>([]),[publicId,setPublicId]=useState('');
  const base='/researches/'+encodeURIComponent(study)+'/prospective-protocols';
  useEffect(()=>{
    const controller=new AbortController();
    api<{research_id:string;protein_sources:PublicSource[]}>(base+'/reference-options',{signal:controller.signal}).then(res=>{
      if(!controller.signal.aborted&&res.research_id===study)setPublicSources(res.protein_sources);
    }).catch(()=>{if(!controller.signal.aborted)setPublicSources([]);});
    return()=>controller.abort();
  },[study,base]);
  async function useSource(){
    const record=publicSources.find(s=>s.artifact_id===publicId);
    if(!record||busy)return;
    setBusy(true);setResult(null);
    try{
      const receipt=await mutate<{role:string;execution_authorized:boolean}>(base+'/sources/from-literature',
        {artifact_id:record.artifact_id,sha256:record.sha256});
      if(receipt.role!=='uniprot'||receipt.execution_authorized!==false)throw Error();
      setResult('saved');onSaved();
    }catch{setResult('error');}finally{setBusy(false);}
  }
  const selected=roles.find(r=>r[0]===role)!;
  async function upload(){
    if(!file||!source.trim()||busy)return;
    setBusy(true);setResult(null);
    try{
      const contents=await new Promise<string>((resolve,reject)=>{
        const reader=new FileReader();
        reader.onerror=()=>reject(new Error('Read failed'));
        reader.onload=()=>resolve(String(reader.result).split(',')[1]);
        reader.readAsDataURL(file);
      });
      const bytes=await file.arrayBuffer();
      const expected=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),v=>v.toString(16).padStart(2,'0')).join('');
      const receipt=await mutate<{role:string;sha256:string;size_bytes:number;execution_authorized:boolean}>(
        '/researches/'+encodeURIComponent(study)+'/prospective-protocols/sources',
        {role,provenance:source.trim(),content_base64:contents});
      if(receipt.role!==role||receipt.sha256!==expected||receipt.size_bytes!==file.size||receipt.execution_authorized!==false)throw new Error('Receipt mismatch');
      setResult('saved');setFile(null);setSource('');reset(v=>v+1);onSaved();
    }catch{setResult('error');}finally{setBusy(false);}
  }
  return <details className="research-limitations"><summary>{en?'Register a scientific input file':'登记科学输入文件'}</summary>
    <fieldset disabled={busy} className="selection-settings">
      {publicSources.length>0&&<fieldset><legend>{en?'Reuse a verified UniProt response from this study':'复用本研究已核验的 UniProt 检索原件'}</legend>
        <select aria-label={en?'Captured UniProt entry':'已保存 UniProt 条目'} value={publicId} onChange={e=>setPublicId(e.target.value)}>
          <option value="">{en?'Choose the source snapshot':'选择来源快照'}</option>
          {publicSources.map((s,i)=><option key={s.artifact_id} value={s.artifact_id}>{s.accession} · {en?'entry':'条目'} {s.entry_version} · {en?'sequence':'序列'} {s.sequence_version} · {i+1}</option>)}
        </select><button type="button" disabled={!publicId} onClick={()=>void useSource()}>{en?'Register original UniProt bytes':'登记原始 UniProt 条目'}</button></fieldset>}
      <label>{en?'File role':'文件用途'}<select value={role} onChange={e=>{setRole(e.target.value);setFile(null);setResult(null);reset(v=>v+1);}}>
        {roles.map(r=><option key={r[0]} value={r[0]}>{r[en?2:1]}</option>)}</select></label>
      <p>{requirements[role][en?1:0]}</p>
      <label>{en?'Source record and version':'来源记录与版本'}<input value={source} maxLength={512} onChange={e=>setSource(e.target.value)}/></label>
      <label>{en?'Original file':'原始文件'} ({selected[3]}, ≤6 MB)<input key={revision} type="file" accept={selected[3]} onChange={e=>{setFile(e.target.files?.[0]??null);setResult(null);}}/></label>
      {file&&file.size>6000000&&<p role="alert">{en?'File exceeds the local import limit. Keep the complete original for review.':'文件超过本地导入上限，请保留完整原件供审核。'}</p>}
      <button type="button" className="research-button" disabled={!file||file.size===0||file.size>6000000||!source.trim()} onClick={()=>void upload()}>
        {busy?(en?'Registering…':'正在登记…'):(en?'Save to this study':'保存至本研究')}</button>
      {result==='saved'&&<p role="status">{en?'Original bytes verified and registered. Scientific review is pending.':'原件已登记，哈希一致，等待科学审核。'}</p>}
      {result==='error'&&<p role="alert">{en?'Registration could not be verified. Check the file format and connection.':'无法核对登记结果，请检查格式和本地连接。'}</p>}
    </fieldset></details>;
}
