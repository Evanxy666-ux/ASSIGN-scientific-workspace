'use client';
import {useEffect,useRef,useState} from 'react';
import {ApiError,post} from './api-client';
import {useRecord} from './syncraft-data';
import type {Translate} from './science-types';

type Entry={id:string;name:string;role:string;grade:string;source:string;reference_id?:string;identity_hash?:string;
  recovery_source?:{namespace:string;public_id:string}|null};
type Profile=Entry & {svg?:string;descriptors?:Record<string,number|string>;error?:string;
  identity?:{canonical_isomeric_smiles:string;full_inchikey:string;unspecified_stereo?:{center:number;type:string}[]}};
type Property={key:string;label:string;unit:string;left:string|number;right:string|number;delta:string|number};
type Pair={id:string;left_id:string;right_id:string;method:string;similarity?:number;properties?:Property[];
  status:string;error?:string;cache_hit?:boolean;scaffold_match?:boolean|null;left_scaffold?:string;right_scaffold?:string};
type Result={id?:string;left:string[];right:string[];rows:Pair[];method:string};
type Imported={id:string;filename:string;total:number;represented_identities:number;rows:{ordinal:number;name:string;grade:string;error?:string;alias_within_import?:boolean}[]};
type Props={base:string;t:Translate;initialSubject?:string|null;initialReference?:string|null};

function selection(items:Entry[],id?:string|null) {
  return id ? items.find(v=>v.id===id||v.identity_hash===id||v.reference_id===id)?.id || '' : '';
}
function decimal(x:string|number|undefined|null) {
  return x==null?'—':typeof x==='number'?Number(x.toFixed(5)).toString():x;
}
function encodedSvg(svg:string) {return 'data:image/svg+xml;charset=UTF-8,'+encodeURIComponent(svg);}
function sourceBytes(file:File) {
  return file.arrayBuffer().then(buffer=>{
    let binary='';
    const bytes=new Uint8Array(buffer);
    for(let i=0;i<bytes.length;i+=8192) binary+=String.fromCharCode(...bytes.subarray(i,i+8192));
    return btoa(binary);
  });
}
function exportJson(value:unknown,filename:string) {
  const url=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:'application/json'}));
  const a=document.createElement('a');a.href=url;a.download=filename;a.click();
  setTimeout(()=>URL.revokeObjectURL(url),3000);
}
function Structure({base,id,t}:{base:string;id:string;t:Translate}) {
  const {data,error}=useRecord<Profile>(id?base+'/molecules/'+encodeURIComponent(id):'',0);
  if(!id)return null;
  return <figure>{data?.svg&&<img alt={data.name} src={encodedSvg(data.svg)} width={270} height={188}/>}
    <figcaption>{data?.name} {data?.grade && '· '+data.grade}</figcaption>
    {data?.identity?.full_inchikey&&<details><summary>{t('化学身份','Chemical identity')}</summary>
      <p>{data.identity.full_inchikey}</p><code>{data.identity.canonical_isomeric_smiles}</code>
      {!!data.identity.unspecified_stereo?.length&&<p>{t('未指定立体位点','Unspecified stereo sites')} · {data.identity.unspecified_stereo.map(x=>x.type+' '+x.center).join(', ')}</p>}
      {!!data.descriptors&&<table><tbody>{Object.entries(data.descriptors).map(([k,v])=><tr key={k}><th>{k}</th><td>{decimal(v)}</td></tr>)}</tbody></table>}</details>}
    {error&&<p role="alert">{error}</p>}</figure>;
}
export function MoleculeLibrary(props:Props){return <Library key={props.base} {...props}/>;}
function Library({base,t,initialSubject,initialReference}:Props){
  const [revision,refresh]=useState(0),[file,setFile]=useState<File|null>(null),[role,setRole]=useState('USER_PROVIDED');
  const [nameColumn,setNameColumn]=useState('mol_id'),[structureColumn,setStructureColumn]=useState('smiles');
  const [error,setError]=useState(''),[busy,setBusy]=useState(false),lock=useRef(false),[note,setNote]=useState('');
  const [selected,setSelected]=useState(''),[left,setLeft]=useState(''),[right,setRight]=useState('');
  const [batch,setBatch]=useState(false),[groupA,setGroupA]=useState<string[]>([]),[groupB,setGroupB]=useState<string[]>([]);
  const [method,setMethod]=useState('CHIRAL'),[result,setResult]=useState<Result|null>(null),[detail,setDetail]=useState<Pair|null>(null);
  const [mode,setMode]=useState<'import'|'compare'>(initialSubject||initialReference?'compare':'import');
  const molecules=useRecord<{items:Entry[]}>(base+'/molecules',revision);
  const imports=useRecord<{items:Imported[]}>(base+'/molecule-imports',revision);
  const saved=useRecord<{items:Pair[];batches:Result[]}>(base+'/molecular-comparisons',revision);
  const items=molecules.data?.items||[],name=(id:string)=>items.find(m=>m.id===id)?.name || id;
  const selectedId=selection(items,selected)||selection(items,initialSubject)||items[0]?.id||'';
  const l=left?selection(items,left):initialSubject?selection(items,initialSubject):selectedId;
  const r=right?selection(items,right):initialReference?selection(items,initialReference):items.find(i=>i.role==='REFERENCE'&&i.id!==l)?.id||items.find(i=>i.id!==l)?.id||'';
  const current=items.find(i=>i.id===selectedId);
  useEffect(()=>{setResult(null);setDetail(null);},[l,r,batch,method,groupA,groupB]);
  async function run(action:()=>Promise<void>){
    if(lock.current)return;
    lock.current=true;setBusy(true);setError('');setNote('');
    try{await action();refresh(n=>n+1);}catch(e){setError(e instanceof ApiError?e.code:e instanceof Error?e.message:'LOCAL_SERVICE_UNAVAILABLE');}
    finally{lock.current=false;setBusy(false);}
  }
  function upload(){return run(async()=>{
    if(!file||file.size===0||file.size>1000000)throw new Error(t('请选择不超过1 MB的分子文件','Choose a molecule file up to 1 MB'));
    const ext=file.name.toLowerCase().split('.').pop(),kind=ext==='sdf'?'SDF':ext==='csv'?'CSV':'SMILES';
    const data=await post<Imported>(base+'/molecule-imports',{filename:file.name,kind,content_base64:await sourceBytes(file),
      role,name_column:nameColumn,structure_column:structureColumn},crypto.randomUUID());
    setNote(data.filename+' · '+data.total+' '+t('行','rows'));
  });}
  function compare(){return run(async()=>{
    const data=batch?await post<Result>(base+'/molecular-comparisons/batches',{left:groupA,right:groupB,method},crypto.randomUUID()):
      await post<Result>(base+'/molecular-comparisons',{left:l,right:r,method},crypto.randomUUID());
    setResult(data);setDetail(data.rows[0]||null);
  });}
  function recover(){return run(async()=>{
    if(!current?.recovery_source)return;
    const data=await post<{molecule_id:string}>(base+'/molecules/'+encodeURIComponent(current.id)+'/identity-recoveries',current.recovery_source,crypto.randomUUID());
    setSelected(data.molecule_id);setNote(t('已另行登记恢复身份；新身份无预测评分。','Recovered identity registered separately with no prediction scores.'));
  });}
  const option=(m:Entry)=><option key={m.id} value={m.id}>{m.name} · {m.role} · {m.grade}</option>;
  return <section className="panel" aria-label={t('研究分子库','Study molecule library')}>
    <nav className="sc-tabs" aria-label={t('分子操作','Molecule actions')}>
      <button aria-pressed={mode==='import'} onClick={()=>setMode('import')}>{t('无评分分子库','Unscored molecule library')}</button>
      <button aria-pressed={mode==='compare'} onClick={()=>setMode('compare')}>{t('分子比较','Compare molecules')}</button></nav>
    {mode==='import'?<>
      <div className="fields"><label>{t('分子文件','Molecule file')}<input type="file" accept=".csv,.sdf,.smi,.smiles,.txt" onChange={e=>setFile(e.target.files?.[0]||null)}/></label>
      <label>{t('科研角色','Scientific role')}<select value={role} onChange={e=>setRole(e.target.value)}>{['USER_PROVIDED','UNSCREENED','TECHNICAL_TEST','LITERATURE_DERIVED'].map(k=><option key={k}>{k}</option>)}</select></label>
      {file?.name.toLowerCase().endsWith('.csv')&&<><label>{t('名称或编号列','Name or ID column')}<input value={nameColumn} onChange={e=>setNameColumn(e.target.value)}/></label>
      <label>{t('SMILES列','SMILES column')}<input value={structureColumn} onChange={e=>setStructureColumn(e.target.value)}/></label></>}
      <button disabled={!file||busy} onClick={()=>void upload()}>{t('导入无评分分子','Import unscored molecules')}</button></div>
      {items.length>0&&<><label>{t('研究分子','Study molecule')}<select value={selectedId} onChange={e=>setSelected(e.target.value)}>{items.map(option)}</select></label>
      <Structure base={base} id={selectedId} t={t}/><button onClick={()=>{setLeft(selectedId);setMode('compare');}}>{t('比较当前分子','Compare selected molecule')}</button>
      {current?.grade==='B'&&(current.recovery_source?<button disabled={busy} onClick={()=>void recover()}>{t('用权威记录恢复身份','Recover identity from authoritative record')}</button>:
      <p>{t('原始输入缺少已核验的公开编号。','Original input has no verified public namespace and identifier.')}</p>)}</>}
      {imports.data?.items.map(v=><details key={v.id}><summary>{v.filename} · {v.total} {t('行','rows')} · {v.represented_identities} {t('结构表示','represented structures')}</summary>
      <table><thead><tr><th>#</th><th>{t('分子','Molecule')}</th><th>QC</th></tr></thead><tbody>{v.rows.map(x=><tr key={x.ordinal}><td>{x.ordinal}</td><td>{x.name}</td><td>{x.grade} {x.error||''} {x.alias_within_import?t('别名','Alias'):''}</td></tr>)}</tbody></table></details>)}
    </>:<>
      <div className="fields"><label><input type="checkbox" checked={batch} onChange={e=>setBatch(e.target.checked)}/>{t('批量矩阵','Batch matrix')}</label>
      <label>{t('比较方法','Comparison method')}<select value={method} onChange={e=>setMethod(e.target.value)}>
      <option value="CHIRAL">{t('含手性 Morgan','Chiral Morgan')}</option><option value="CONNECTIVITY">{t('连接关系 Morgan','Connectivity Morgan')}</option></select></label></div>
      <div className="fields">{(['left','right'] as const).map(side=><label key={side}>{side==='left'?t('左侧分子','Left molecules'):t('右侧分子','Right molecules')}
      <select multiple={batch} size={batch?5:1} value={batch?(side==='left'?groupA:groupB):(side==='left'?l:r)}
        onChange={e=>{if(batch){const values=Array.from(e.target.selectedOptions,x=>x.value);(side==='left'?setGroupA:setGroupB)(values);}else{(side==='left'?setLeft:setRight)(e.target.value);}}}>
        {items.map(option)}</select></label>)}
      <button disabled={busy||(batch?(!groupA.length||!groupB.length||groupA.length>8||groupB.length>8):(!l||!r))} onClick={()=>void compare()}>{batch?t('计算矩阵','Compute matrix'):t('比较','Compare')}</button></div>
      {result&&<><div className="table-wrap"><table><thead><tr><th>Morgan Tanimoto</th>{result.right.map(k=><th key={k}>{name(k)}</th>)}</tr></thead><tbody>{result.left.map(a=><tr key={a}><th>{name(a)}</th>{result.right.map(b=>{
        const v=result.rows.find(x=>x.left_id===a&&x.right_id===b);return <td key={b}><button disabled={!v} onClick={()=>setDetail(v||null)}>{decimal(v?.similarity)}</button></td>;})}</tr>)}</tbody></table></div>
        <button onClick={()=>exportJson(result,'assign-molecule-comparison.json')}>{t('导出比较','Export comparison')}</button></>}
      {detail&&<><p>{detail.method} · {detail.cache_hit===true?t('已缓存','Cached'):detail.cache_hit===false?t('本地计算','Local computation'):t('已登记','Registered')}</p>
        <div className="fields"><Structure base={base} id={detail.left_id} t={t}/><Structure base={base} id={detail.right_id} t={t}/></div>
        {detail.error?<p role="status">{detail.error}</p>:<><p>Bemis–Murcko · {detail.scaffold_match==null?t('无可比骨架','No comparable scaffold'):detail.scaffold_match?t('相同','Match'):t('不同','Different')}</p>
        <table><thead><tr><th>{t('性质','Property')}</th><th>{name(detail.left_id)}</th><th>{name(detail.right_id)}</th><th>Δ</th></tr></thead><tbody>{detail.properties?.map(p=><tr key={p.key}><th>{p.label} {p.unit}</th><td>{decimal(p.left)}</td><td>{decimal(p.right)}</td><td>{decimal(p.delta)}</td></tr>)}</tbody></table></>}</>}
      {saved.data&&<details><summary>{t('已存比较','Saved comparisons')} · {saved.data.items.length}</summary>
        {saved.data.items.map(p=><button key={p.id} onClick={()=>{setResult({left:[p.left_id],right:[p.right_id],method:p.method,rows:[p]});setDetail(p);}}>{name(p.left_id)} ↔ {name(p.right_id)} · {decimal(p.similarity)}</button>)}
        {saved.data.batches.map(b=><button key={b.id} onClick={()=>{setResult(b);setDetail(b.rows[0]||null);}}>{t('矩阵','Matrix')} {b.left.length} × {b.right.length}</button>)}</details>}
    </>}
    {(error||molecules.error||imports.error||saved.error)&&<p role="alert">{error||molecules.error||imports.error||saved.error}</p>}
    {note&&<p role="status">{note}</p>}
  </section>;
}
