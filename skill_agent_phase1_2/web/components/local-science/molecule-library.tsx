'use client';
import {useRef,useState} from 'react';
import {Figure,MoleculePicker,roleLabel,type Entry,type FigureView} from './comparison-controls';
import styles from './comparison.module.css';
import {ApiError,post} from './api-client';
import {useRecord} from './syncraft-data';
import type {Translate} from './science-types';

type Profile=Entry & {svg?:string;descriptors?:Record<string,number|string>;error?:string;
  identity?:{canonical_isomeric_smiles:string;full_inchikey:string;unspecified_stereo?:{center:number;type:string}[]}};
type Property={key:string;label:string;unit:string;left:string|number;right:string|number;delta:string|number};
type Pair={id:string;plot_reversed?:boolean;left_id:string;right_id:string;method:string;similarity?:number;properties?:Property[];
  status:string;error?:string;cache_hit?:boolean;scaffold_match?:boolean|null;left_scaffold?:string;right_scaffold?:string};
type Result={id?:string;left:string[];right:string[];rows:Pair[];method:string};
type Imported={id:string;filename:string;total:number;represented_identities:number;rows:{ordinal:number;name:string;grade:string;error?:string;alias_within_import?:boolean}[]};
type Props={base:string;t:Translate;initialSubject?:string|null;initialReference?:string|null;referenceObjective?:string;referenceSnapshot?:string};

function selection(items:Entry[],id?:string|null) {
  return id ? (items.find(v=>v.id===id)||items.find(v=>!v.historical_alias&&(v.identity_hash===id||v.reference_id===id)))?.id || '' : '';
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
export function MoleculeLibrary(props:Props){return <Library key={[props.base,props.initialSubject||'',props.initialReference||'',props.referenceObjective||'',props.referenceSnapshot||''].join('/')}  {...props}/>;}
function Library({base,t,initialSubject,initialReference,referenceObjective,referenceSnapshot}:Props){
  const [revision,refresh]=useState(0),[file,setFile]=useState<File|null>(null),[role,setRole]=useState('USER_PROVIDED');
  const [nameColumn,setNameColumn]=useState('mol_id'),[structureColumn,setStructureColumn]=useState('smiles');
  const [error,setError]=useState(''),[busy,setBusy]=useState(false),lock=useRef(false),[note,setNote]=useState('');
  const [selected,setSelected]=useState(''),[left,setLeft]=useState(''),[right,setRight]=useState('');
  const [batch,setBatch]=useState(false),[groupA,setGroupA]=useState<string[]>([]),[groupB,setGroupB]=useState<string[]>([]);
  const [view,setView]=useState<FigureView>('structures'),[report,setReport]=useState('');
  const [method,setMethod]=useState('CHIRAL'),[result,setResult]=useState<Result|null>(null),[detail,setDetail]=useState<Pair|null>(null);
  const [mode,setMode]=useState<'import'|'compare'>(initialSubject||initialReference?'compare':'import');
  const molecules=useRecord<{items:Entry[]}>(base+'/molecules',revision);
  const imports=useRecord<{items:Imported[]}>(base+'/molecule-imports',revision);
  const saved=useRecord<{items:Pair[];batches:Result[]}>(base+'/molecular-comparisons',revision);
  const items=molecules.data?.items||[],name=(id:string)=>items.find(m=>m.id===id)?.name || id;
  const selectedId=selection(items,selected)||selection(items,initialSubject)||items[0]?.id||'';
  const l=left?selection(items,left):initialSubject?selection(items,initialSubject):selectedId;
  const firstItem=items.find(i=>i.id===l);
  const distinct=(i:Entry)=>i.id!==l&&(!i.identity_hash||!firstItem?.identity_hash||i.identity_hash!==firstItem.identity_hash)&&
    (!i.full_inchikey||!firstItem?.full_inchikey||i.full_inchikey!==firstItem.full_inchikey);
  const preset=selection(items,initialReference);
  const r=right?selection(items,right):preset&&items.some(i=>i.id===preset&&distinct(i))?preset:
    items.find(i=>!i.historical_alias&&i.role==='REFERENCE'&&distinct(i)&&i.comparison_methods?.includes(method))?.id||items.find(i=>!i.historical_alias&&distinct(i)&&i.comparison_methods?.includes(method))?.id||'';
  const chosen=batch?[...groupA,...groupB]:[l,r].filter(Boolean);
  const restricted=Array.from(new Set(chosen.filter(id=>!items.find(i=>i.id===id)?.comparison_methods?.includes(method))));
  const current=items.find(i=>i.id===selectedId);
  function clear(){setResult(null);setDetail(null);setReport('');setView('structures');}
  function chooseDetail(p:Pair){setDetail(p);setReport('');setView('structures');}
  function restorePair(p:Pair){
    setBatch(false);setMethod(p.method.includes('CONNECTIVITY')?'CONNECTIVITY':'CHIRAL');
    setLeft(p.left_id);setRight(p.right_id);setResult({left:[p.left_id],right:[p.right_id],method:p.method,rows:[p]});chooseDetail(p);
  }
  function restoreMatrix(b:Result){
    setBatch(true);setMethod(b.method.includes('CONNECTIVITY')?'CONNECTIVITY':'CHIRAL');
    setGroupA(b.left);setGroupB(b.right);setResult(b);setReport('');setView('structures');setDetail(b.rows[0]||null);
  }
  async function run(action:()=>Promise<void>){
    if(lock.current)return;
    lock.current=true;setBusy(true);setError('');setNote('');
    try{await action();refresh(n=>n+1);}catch(e){setError(e instanceof ApiError?e.code:e instanceof Error?e.message:'LOCAL_SERVICE_UNAVAILABLE');}
    finally{lock.current=false;setBusy(false);}
  }
  function reversed(p:Pair){return p.plot_reversed ?? Boolean(saved.data?.items.some(v=>v.id===p.id&&v.left_id!==p.left_id));}
  function upload(){return run(async()=>{
    if(!file||file.size===0||file.size>1000000)throw new Error(t('请选择不超过1 MB的分子文件','Choose a molecule file up to 1 MB'));
    const ext=file.name.toLowerCase().split('.').pop(),kind=ext==='sdf'?'SDF':ext==='csv'?'CSV':'SMILES';
    const data=await post<Imported>(base+'/molecule-imports',{filename:file.name,kind,content_base64:await sourceBytes(file),
      role,name_column:nameColumn,structure_column:structureColumn},crypto.randomUUID());
    setNote(data.filename+' · '+data.total+' '+t('行','rows'));
  });}
  function compare(){return run(async()=>{
    if(restricted.length)return;
    const data=batch?await post<Result>(base+'/molecular-comparisons/batches',{left:groupA,right:groupB,method},crypto.randomUUID()):
      await post<Result>(base+'/molecular-comparisons',{left:l,right:r,method},crypto.randomUUID());
    setReport('');setView('structures');setResult(data);setDetail(data.rows[0]||null);
  });}
  function recover(){return run(async()=>{
    if(!current?.recovery_source)return;
    const data=await post<{molecule_id:string}>(base+'/molecules/'+encodeURIComponent(current.id)+'/identity-recoveries',current.recovery_source,crypto.randomUUID());
    setSelected(data.molecule_id);setNote(t('已另行登记恢复身份；新身份无预测评分。','Recovered identity registered separately with no prediction scores.'));
  });}
  const option=(m:Entry)=><option key={m.id} value={m.id}>{m.name} · {roleLabel(m.role,t)} · {m.grade}</option>;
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
      <Structure base={base} id={selectedId} t={t}/><button onClick={()=>{clear();setLeft(selectedId);setRight('');setBatch(false);setMode('compare');}}>{t('比较当前分子','Compare selected molecule')}</button>
      {current?.grade==='B'&&(current.recovery_source?<button disabled={busy} onClick={()=>void recover()}>{t('用权威记录恢复身份','Recover identity from authoritative record')}</button>:
      <p>{t('原始输入缺少已核验的公开编号。','Original input has no verified public namespace and identifier.')}</p>)}</>}
      {imports.data?.items.map(v=><details key={v.id}><summary>{v.filename} · {v.total} {t('行','rows')} · {v.represented_identities} {t('结构表示','represented structures')}</summary>
      <table><thead><tr><th>#</th><th>{t('分子','Molecule')}</th><th>QC</th></tr></thead><tbody>{v.rows.map(x=><tr key={x.ordinal}><td>{x.ordinal}</td><td>{x.name}</td><td>{x.grade} {x.error||''} {x.alias_within_import?t('别名','Alias'):''}</td></tr>)}</tbody></table></details>)}
    </>:<>
      <fieldset disabled={busy} style={{border:0,padding:0,margin:0}}>
        <div className={styles.switches}>{[false,true].map(v=><button type="button" key={String(v)} aria-pressed={batch===v} onClick={()=>{if(batch!==v){setBatch(v);clear();}}}>{v?t('批量矩阵','Batch matrix'):t('单组比较','Single comparison')}</button>)}</div>
        <div className="fields">{(['left','right'] as const).map(side=><MoleculePicker key={side+String(batch)} items={items} multiple={batch} method={method} t={t}
          title={side==='left'?t('左侧分子','Left molecules'):t('右侧分子','Right molecules')}
          values={batch?(side==='left'?groupA:groupB):[side==='left'?l:r].filter(Boolean)}
          onChange={values=>{clear();if(batch)(side==='left'?setGroupA:setGroupB)(values);else(side==='left'?setLeft:setRight)(values[0]);}}/>)}</div>
        <div className="fields"><label>{t('方法','Method')}<select value={method} onChange={e=>{clear();setMethod(e.target.value);}}>
          <option value="CHIRAL">{t('含手性 Morgan','Chiral Morgan')}</option><option value="CONNECTIVITY">{t('连接关系 Morgan','Connectivity Morgan')}</option>
        </select></label><button disabled={!!restricted.length||(batch?(!groupA.length||!groupB.length):(!l||!r))} onClick={()=>void compare()}>{batch?t('计算矩阵','Compute matrix'):t('比较','Compare')}</button>
        {!batch&&l&&r&&<button onClick={()=>{clear();setLeft(r);setRight(l);}}>{t('交换两侧','Swap sides')}</button>}</div>
        {!!restricted.length&&<p role="status">{t('当前方法受限，请更换方法或移除分子。','Change method or remove the restricted selection.')} {restricted.map(name).join(', ')}</p>}
      </fieldset>
      {batch&&result?.id&&<Figure key={result.id} base={base} kind="batches" id={result.id} view="heatmap" t={t}
        matrix={{left:result.left,right:result.right,label:(a,b)=>{const row=result.rows.find(p=>p.left_id===a&&p.right_id===b);return name(a)+' / '+name(b)+' · '+(row?.similarity==null?(row?.status||'NOT_COMPUTED'):decimal(row.similarity));},
          pick:(a,b)=>{const p=result.rows.find(p=>p.left_id===a&&p.right_id===b);if(p)chooseDetail(p);}}}/>}
      {detail&&<><div className={styles.summary}><strong>{detail.similarity==null?detail.status==='RESTRICTED'?t('受限','Restricted'):t('无数值','Unavailable'):decimal(detail.similarity)}</strong><span>Morgan Tanimoto · {detail.method.includes('CONNECTIVITY')?t('连接关系','Connectivity'):t('含手性','Chiral')}</span>
        <span>{detail.scaffold_match==null?t('无可比骨架','No comparable scaffold'):detail.scaffold_match?t('骨架相同','Same scaffold'):t('骨架不同','Different scaffolds')}</span>
        <span>{detail.cache_hit===true?t('使用已有结果','Cached'):detail.cache_hit===false?t('本地计算','Computed locally'):t('已登记','Registered')}</span></div>
        {detail.error?<p role="status">{detail.error==='FULL_STEREO_REQUIRED'?t('此方法需要完整立体身份。','This method requires a fully specified stereochemical identity.'):detail.error}</p>:<>
          <div className={styles.switches}>{(['structures','scaffolds','properties','differences'] as const).map((v,i)=><button key={v} aria-pressed={view===v} onClick={()=>setView(v)}>
          {[t('结构','Structures'),t('骨架','Scaffolds'),t('性质','Properties'),t('右减左','Differences')][i]}</button>)}</div>
          <Figure key={detail.id+detail.left_id+view} base={base} kind="pairs" id={detail.id} reverse={reversed(detail)} view={view} t={t}/>
          <details><summary>{t('完整性质表及方法','Descriptor table and method')}</summary><p>{detail.method}</p><table><thead><tr><th>{t('性质','Property')}</th><th>{name(detail.left_id)}</th><th>{name(detail.right_id)}</th><th>{t('右减左','Right − left')}</th></tr></thead><tbody>{detail.properties?.map(p=><tr key={p.key}><th>{p.label} {p.unit}</th><td>{decimal(p.left)}</td><td>{decimal(p.right)}</td><td>{decimal(p.delta)}</td></tr>)}</tbody></table></details>
          <button disabled={busy} onClick={()=>void run(async()=>{const rec=await post<{snapshot_id:string}>(base+'/reports',{scope:'RESEARCH',figure_pair_id:detail.id,
            figure_reversed:reversed(detail),figure_batch_id:batch?result?.id:undefined,reference_objective_version:referenceObjective,reference_snapshot_id:referenceSnapshot},crypto.randomUUID());setReport(rec.snapshot_id);})}>{t('生成此比较的科研报告','Generate report with this comparison')}</button>
          {report&&<div className="actions">{['zh','en'].flatMap(lang=>['summary.pdf','summary.html','archive.zip'].map(file=><a download key={lang+file} href={'/api/v1'+base+'/evidence/reports/'+report+'/'+lang+'/'+file}>{lang.toUpperCase()} {file}</a>))}</div>}
        </>}</>}
      {saved.data&&<details><summary>{t('已存比较','Saved comparisons')} · {saved.data.items.length}</summary>
        {saved.data.items.map(p=><button key={p.id} onClick={()=>restorePair(p)}>{name(p.left_id)} ↔ {name(p.right_id)} · {decimal(p.similarity)}</button>)}
        {saved.data.batches.map(b=><button key={b.id} onClick={()=>restoreMatrix(b)}>{t('矩阵','Matrix')} {b.left.length} × {b.right.length}</button>)}</details>}
    </>}
    {(error||molecules.error||imports.error||saved.error)&&<p role="alert">{error||molecules.error||imports.error||saved.error}</p>}
    {note&&<p role="status">{note}</p>}
  </section>;
}
