'use client';
import {useEffect,useState} from 'react';
import {post,explain} from './api-client';
import {useRecord} from './syncraft-data';
import {useSearch} from './research-context';
import {useBindingPreference} from './binding-preferences';
import type {Translate} from './science-types';

type Inputs={
  molecules:{id:string;name:string;role:string;grade:string;full_inchikey:string;identity_hash?:string;version_id?:string}[];
  constructs:{id:string;type:string;accession:string;canonical_positions:(number|null)[]}[];
  packages:Result[];
  external_source_phase?:string|null;
};
type Result={id:string;protocol:string;potentials?:boolean|null;guidance:string;seed:number;qualification:string;limits:string[];warnings:string[]};
type Props={base:string;study:string;registryRevision?:number;t:Translate;en:boolean};

async function attachment(file:File|null){
  if(!file)return null;
  if(file.size>16*1024*1024)throw Error('ATTACHMENT_TOO_LARGE');
  const stream=file.stream().pipeThrough(new CompressionStream('gzip'));
  const bytes=new Uint8Array(await new Response(stream).arrayBuffer());
  if(bytes.byteLength>2300000)throw Error('COMPRESSED_ATTACHMENT_TOO_LARGE');
  let binary='';
  for(let pos=0;pos<bytes.length;pos+=8192)binary+=String.fromCharCode(...bytes.subarray(pos,pos+8192));
  return btoa(binary);
}

export function BindingPackages(props:Props){return <Packages key={props.base} {...props}/>;}

function Packages({base,study,t,en,registryRevision=0}:Props){
  const endpoint=base+'/binding-predictions';
  const [revision,update]=useState(0);
  useEffect(()=>{update(v=>v+1);},[registryRevision]);
  const {data,error:readError}=useRecord<Inputs>(endpoint+'/package-inputs',revision);
  const [mol,setMol]=useBindingPreference(study,'bpMolecule',''),[construct,setConstruct]=useBindingPreference(study,'bpConstruct','');
  const [protocol,setProtocol]=useState('STANDARD'),[guidance,setGuidance]=useState('UNCONSTRAINED');
  const [inputSeed,chooseSeed]=useBindingPreference(study,'bpInputSeed','17');
  const seed=Number(inputSeed);
  const [contacts,setContacts]=useState(''),[chain,setChain]=useState('A');
  const [msa,setMsa]=useState<File|null>(null),[template,setTemplate]=useState<File|null>(null);
  const [processed,setProcessed]=useState<File|null>(null);
  const [fasta,setFasta]=useState<File|null>(null),[positions,setPositions]=useState(''),[type,setType]=useState('continuous region');
  const [rec,setRec]=useState(3),[sampling,setSampling]=useState(200),[samples,setSamples]=useState(1);
  const [affN,setAffN]=useState(3),[affSampling,setAffSampling]=useState(200),[pot,setPot]=useState(false),[mw,setMw]=useState(false);
  const [force,setForce]=useState(false),[param,setParam]=useState(6),[tolerance,setTolerance]=useState(2);
  const [busy,setBusy]=useState(false),[err,setErr]=useState(''),[result,setResult]=useState<Result|null>(null);
  const ids=data?.molecules??[], constructs=data?.constructs??[];
  const query=new URLSearchParams(useSearch());
  const requested=['molecule','derivative','reference','parent','candidate'].map(key=>query.get(key)).find(Boolean);
  const matching=requested?ids.filter(m=>m.id===requested||
    (m.identity_hash===requested&&(!m.version_id||!query.get('version')||m.version_id===query.get('version')))): [];
  const registeredMol=ids.find(m=>m.id===mol)?.id||'';
  const selected=query.has('bpMolecule')?registeredMol:requested?(matching.length===1?matching[0].id:''):registeredMol||ids[0]?.id||'';
  const requestedConstruct=query.get('construct');
  const savedConstruct=construct==='custom'||constructs.some(c=>c.id===construct)?construct:'';
  const selectedConstruct=query.has('bpConstruct')?savedConstruct:requestedConstruct?(constructs.some(c=>c.id===requestedConstruct)?requestedConstruct:''):savedConstruct||constructs[0]?.id||'custom';
  const d2=protocol==='D2';
  async function create(){
    setBusy(true);setErr('');
    try {
      let custom=null;
      if(selectedConstruct==='custom'){
        if(!fasta||fasta.size>45000)throw Error('TARGET_FASTA_REQUIRED');
        const text=await fasta.text(),seqLength=text.trim().split(/\r?\n/).slice(1).join('').trim().length;
        let map:(number|null)[];
        if(type==='full length'){map=Array.from({length:seqLength},(_,i)=>i+1);}
        else if(/^\d+-\d+$/.test(positions.trim())){
          const [a,b]=positions.trim().split('-').map(Number);
          if(b-a+1!==seqLength)throw Error('CONSTRUCT_RANGE_LENGTH_CONFLICT');
          map=Array.from({length:seqLength},(_,i)=>a+i);
        }else{
          map=positions.trim().split(/[\s,]+/).map(v=>v==='.'?null:Number(v));
          if(map.some(v=>v!==null&&(!Number.isInteger(v)||v<1)))throw Error('INVALID_RESIDUE_MAPPING');
        }
        custom={fasta:text,type,canonical_positions:map};
      }
      const [processedFile,msaFile,templateFile]=await Promise.all([d2?attachment(processed):null,attachment(msa),guidance==='TEMPLATE'?attachment(template):null]);
      const body={molecule_id:selected,construct_id:selectedConstruct==='custom'?null:selectedConstruct,custom_construct:custom,
        protocol,guidance,seed,recycling:d2?3:rec,sampling:d2?200:sampling,samples:d2?1:samples,affinity_sampling:d2?200:affSampling,
        affinity_samples:d2?5:affN,potentials:d2||pot,mw_correction:d2||mw,canonical_contacts:guidance==='POCKET'?contacts.trim().split(/[\s,]+/).filter(Boolean).map(Number):[],
        pocket_distance:param,template_threshold:tolerance,force:guidance==='UNCONSTRAINED'?false:force,template_chain:guidance==='TEMPLATE'?chain:'',
        msa_data:msaFile,template_data:templateFile,processed_msa_data:processedFile};
      const row=await post<Result>(endpoint+'/packages',body,crypto.randomUUID());setResult(row);update(v=>v+1);
    }catch(e){setErr(e instanceof Error?e.message:explain(e,en));}finally{setBusy(false);}
  }
  async function admitReviewedSource(){
    setBusy(true);setErr('');
    try{
      const row=await post<Result>(endpoint+'/reviewed-source',{},crypto.randomUUID());
      setResult(row);update(v=>v+1);
    }catch(e){setErr(e instanceof Error?e.message:explain(e,en));}finally{setBusy(false);}
  }
  const rows=result?[result,...(data?.packages??[]).filter(p=>p.id!==result.id)]:(data?.packages??[]);
  return <section><h3>{t('准备预测输入','Prepare prediction inputs')}</h3>
    <div><label>{t('分子','Molecule')} <select value={selected} onChange={e=>setMol(e.target.value)}>
      {!selected&&<option value="">{t('选择合格分子','Select a qualified molecule')}</option>}
      {ids.map(m=><option key={m.id} value={m.id}>{m.name} · {m.role}</option>)}</select></label>{' '}
    <label>{t('构建体','Construct')} <select value={selectedConstruct} onChange={e=>setConstruct(e.target.value)}>
      {!selectedConstruct&&<option value="">{t('选择当前研究的构建体','Select a study construct')}</option>}
      {constructs.map(c=><option key={c.id} value={c.id}>{c.accession} · {c.type} · {c.canonical_positions.length} aa</option>)}
      <option value="custom">{t('从FASTA登记','Register from FASTA')}</option></select></label></div>
    {selectedConstruct==='custom'&&<div><label>FASTA <input type="file" accept=".fa,.faa,.fasta,.txt" onChange={e=>setFasta(e.target.files?.[0]??null)}/></label>
      <label>{t('构建体类型','Construct type')} <select value={type} onChange={e=>setType(e.target.value)}>{['full length','functional domain','experimental construct','continuous region','custom sequence'].map(v=><option key={v}>{v}</option>)}</select></label>
      {type!=='full length'&&<label>{t('标准位点区间或逐位映射','Canonical interval or residue map')} <input value={positions} placeholder={t('起点-终点或逐位编号','Start-end or residue map')} onChange={e=>setPositions(e.target.value)}/></label>}</div>}
    <div><label>{t('预测协议','Prediction protocol')} <select value={protocol} onChange={e=>{setProtocol(e.target.value);if(e.target.value!=='STANDARD')setGuidance('UNCONSTRAINED');}}>
      <option value="STANDARD">Standard Boltz-2</option><option value="D2">{t('历史D2协议','Historical D2 protocol')}</option><option value="RECONSTRUCTED">{t('历史输入重建','Historical input reconstruction')}</option></select></label>{' '}
    <label>{t('引导方式','Guidance')} <select disabled={protocol!=='STANDARD'} value={guidance} onChange={e=>setGuidance(e.target.value)}>
      <option value="UNCONSTRAINED">{t('无约束','Unconstrained')}</option><option value="POCKET">{t('口袋引导','Pocket-guided')}</option><option value="TEMPLATE">{t('模板引导','Template-guided')}</option></select></label>{' '}
    <label>Seed <input type="number" min="0" value={seed} onChange={e=>chooseSeed(e.target.value)}/></label></div>
    <label>MSA <input type="file" accept=".a3m,.csv" onChange={e=>{if(e.target.files?.[0])setMsa(e.target.files[0]);}}/></label>
    {d2&&<label>{t('处理后 MSA 参考文件','Processed MSA reference')} <input type="file" accept=".npz" onChange={e=>{if(e.target.files?.[0])setProcessed(e.target.files[0]);}}/></label>}
    {guidance==='POCKET'&&<div><label>{t('用户指定标准残基','User-selected canonical residues')} <input value={contacts} onChange={e=>setContacts(e.target.value)}/></label>
      <label>{t('约束距离','Constraint distance')} (Å) <input type="number" min="1" max="20" step=".1" value={param} onChange={e=>setParam(Number(e.target.value))}/></label></div>}
    {guidance==='TEMPLATE'&&<div><label>{t('构建体匹配的模板','Construct-matched template')} (mmCIF) <input type="file" accept=".cif,.mmcif" onChange={e=>setTemplate(e.target.files?.[0]??null)}/></label>
      <label>{t('模板链','Template label chain')} <input value={chain} onChange={e=>setChain(e.target.value)}/></label>
      {force&&<label>{t('阈值','Threshold')} (Å) <input type="number" min=".1" max="20" step=".1" value={tolerance} onChange={e=>setTolerance(Number(e.target.value))}/></label>}</div>}
    {guidance!=='UNCONSTRAINED'&&<label><input type="checkbox" checked={force} onChange={e=>setForce(e.target.checked)}/>{t('强制约束','Enforce constraint')}</label>}
    {protocol==='STANDARD'&&<details><summary>{t('预测参数','Prediction parameters')}</summary>
      {([['Recycling',rec,setRec],['Sampling steps',sampling,setSampling],['Diffusion samples',samples,setSamples],['Affinity sampling steps',affSampling,setAffSampling],['Affinity samples',affN,setAffN]] as const).map(([name,v,set])=><label key={name}>{name} <input type="number" min={1} value={v} onChange={e=>set(Number(e.target.value))}/></label>)}
      <label><input type="checkbox" checked={pot} onChange={e=>setPot(e.target.checked)}/>Structure potentials</label>
      <label><input type="checkbox" checked={mw} onChange={e=>setMw(e.target.checked)}/>MW correction</label></details>}
    {data?.external_source_phase==='INPUT_ONLY'&&<button disabled={busy} onClick={admitReviewedSource}>{t('登记已审核外部输入来源','Register reviewed external input')}</button>}
    {data?.external_source_phase==='EXPIRED'&&<p role="status">{t('外部来源登记授权已到期。已登记的预测包仍可查看和下载。','External source authorization has expired. Registered packages remain available to view and download.')}</p>}
    {data?.external_source_phase==='SOURCE_REGISTERED'&&<p role="status">{t('已登记外部输入来源。结果授权启用后，可在“导入资产或预测结果”中登记原生结果。','External input source registered. Once result admission is authorized, use Import assets or prediction results.')}</p>}
    {!data?.external_source_phase&&<button disabled={busy||!selected||!selectedConstruct} onClick={create}>{t('生成预测输入包','Generate prediction package')}</button>}
    {!ids.length&&data&&<p>{t('请先登记完整化学身份。','Register a fully specified molecule first.')}</p>}
    {(err||readError)&&<p role="alert">{err||readError}</p>}
    {!!rows.length&&<ul>{rows.map(p=><li key={p.id}>{p.protocol} · {p.guidance} · Seed {p.seed}{p.protocol==='STANDARD'&&typeof p.potentials==='boolean'&&<>{' · '}Structure potentials {p.potentials?'On':'Off'}</>} · {p.qualification==='DEPENDENCY_REQUIRED'?t('外部D2运行条件待核验','External D2 runtime prerequisites outstanding'):p.qualification==='D2_EXTERNAL_INPUT_VERIFIED'?t('D2 外部输入已核验','D2 external input verified'):p.qualification==='RECONSTRUCTED_INPUT'?t('重建输入','Reconstructed input'):t('版本合同已验证','Version contract checked')}{' '}
      <a href={'/api/v1'+endpoint+'/packages/'+p.id+'/download'} download>{t('下载预测包','Download prediction package')}</a> · <a href={'/api/v1'+endpoint+'/packages/'+p.id+'/external-handoff'} download="external-handoff.json">{t('外部执行交接','External execution handoff')}</a></li>)}</ul>}
    </section>;
}
