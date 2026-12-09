'use client';
import {useRef,useState} from 'react';
import {columns,fileKind,filePayload,matchedColumns} from './science-types';
import type {Columns,Submit,Translate} from './science-types';

function csvHeader(text:string):string[] {
  const headers:string[]=[];
  let field='', quoted=false;
  text=text.replace(/^\uFEFF/,'');
  for(let i=0;i<text.length;i++){
    const char=text[i];
    if(char==='"'){
      if(quoted && text[i+1]==='"'){field+='"';i++;}
      else quoted=!quoted;
    }else if(!quoted && char===','){headers.push(field.trim());field='';}
    else if(!quoted && /[\r\n]/.test(char)){break;}
    else field+=char;
  }
  if(quoted)return [];
  return [...headers,field.trim()];
}

export function IntakeForm({submit,busy,t}:{submit:Submit;busy:boolean;t:Translate}){
  const [file,setFile]=useState<File|null>(null), [headers,setHeaders]=useState<string[]>([]);
  const [mapping,setMapping]=useState<Columns>(matchedColumns([])), [threshold,setThreshold]=useState('-5');
  const [error,setError]=useState(''), [reading,setReading]=useState(false);
  const sequence=useRef(0);
  async function choose(next:File|null){
    const request=++sequence.current;
    setFile(null);setHeaders([]);setError('');setReading(Boolean(next));
    if(!next){setReading(false);return;}
    try{
      if(!next.size||next.size>1000000||! /\.(csv|smiles|smi|txt|sdf)$/i.test(next.name))
        throw Error(t('请选择不超过 1 MB 的 CSV、SMILES 或 SDF 文件。','Choose a CSV, SMILES or SDF file up to 1 MB.'));
      const fields=fileKind(next.name)==='CSV'?csvHeader(await next.text()):[];
      if(request!==sequence.current)return;
      setHeaders(fields);const matched=matchedColumns(fields);setMapping(matched);
      setThreshold(matched.vina_docking_score?'-5':'');setFile(next);
    }catch(e){if(request===sequence.current)setError(e instanceof Error?e.message:String(e));}
    finally{if(request===sequence.current)setReading(false);}
  }
  async function demo(){
    try{
      const response=await fetch('/screening-demo.csv');
      if(!response.ok)throw Error(t('演示文件未能载入。','Could not load the demo file.'));
      await choose(new File([await response.blob()],'screening_demo.csv'));
    }catch(e){setError(e instanceof Error?e.message:String(e));}
  }
  const csv=!!file && fileKind(file.name)==='CSV';
  async function screen(){
    if(!file||busy||reading)return;
    setReading(true);setError('');
    try{
      const fields=csv?Object.fromEntries(columns.map(c=>[c,mapping[c]||null])):{};
      await submit('/upload-screen',{source:{filename:file.name,kind:fileKind(file.name),content_base64:await filePayload(file)},columns:fields,threshold:csv&&threshold.trim()?threshold.trim():null},t('身份 QC 与筛选已完成。','Identity QC and screening complete.'));
    }catch(e){setError(e instanceof Error?e.message:String(e));}finally{setReading(false);}
  }
  return <form className="intake-form" onSubmit={e=>{e.preventDefault();void screen();}}
    onDragOver={e=>e.preventDefault()} onDrop={e=>{e.preventDefault();if(!busy)void choose(e.dataTransfer.files[0]??null);}}>
    <label>{t('选择本地文件','Select local file')}<input type="file" disabled={busy} accept=".csv,.smi,.smiles,.txt,.sdf" onChange={e=>void choose(e.target.files?.[0]??null)}/></label>
    <small>{t('也可将文件拖入此处。每个文件最多 1 MB、500 条记录。','Or drop a file here. Up to 1 MB and 500 records per file.')}</small>
    <button type="button" disabled={busy||reading} onClick={()=>void demo()}>{t('载入内置演示 CSV','Load demo CSV')}</button>
    {file&&<p role="status">{file.name}{csv&&threshold?' · Vina < '+threshold:''}</p>}
    {csv&&<details><summary>{t('调整列映射和阈值','Adjust columns and threshold')}</summary><div className="fields">
      {columns.map(c=><label key={c}>{c}<select value={mapping[c]} onChange={e=>setMapping({...mapping,[c]:e.target.value})}><option value="">{t('未指定','Unassigned')}</option>{headers.map((h,i)=><option key={i}>{h}</option>)}</select></label>)}
      <label>{t('上传时的严格 Vina 阈值','Upload Vina threshold')}<input type="number" step="any" value={threshold} onChange={e=>setThreshold(e.target.value)}/></label></div></details>}
    {error&&<p role="alert">{error}</p>}
    <button className="primary" disabled={busy||reading||!file||csv&&(!mapping.smiles||!mapping.mol_id||Boolean(threshold)&&!mapping.vina_docking_score)}>{t('上传并立即完成身份 QC 与筛选','Upload, check identities and screen')}</button>
  </form>;
}
