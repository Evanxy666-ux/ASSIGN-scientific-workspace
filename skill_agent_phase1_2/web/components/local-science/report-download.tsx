'use client';
import {useEffect,useRef,useState} from 'react';
import {getFile} from './api-client';
import {contextToken,scopedDate} from './navigation';
import type {Report,Translate} from './science-types';

type SnapshotSummary={study_name:string;source_filename:string;threshold:string|null;row_count:number;qualified:number;parents:number;derivatives:number;admet:number;structures:number;fishing_returns:number;papers?:number;references?:number;poses?:number;integrated?:boolean;provenance:string[]};
export function ReportDownload({row,base,en,t}:{row:Report & {summary?:SnapshotSummary|null};base:string;en:boolean;t:Translate}){
  const [receipt,setReceipt]=useState(''),[failure,setFailure]=useState(false),[busy,setBusy]=useState(false);
  const live=useRef(false),lock=useRef(false);
  useEffect(()=>{live.current=true;return ()=>{live.current=false;};},[]);
  const lang=en?'en':'zh';
  async function download(format:string){
    if(lock.current)return;
    const token=contextToken(),active=()=>live.current&&token===contextToken();
    lock.current=true;setBusy(true);setReceipt('');setFailure(false);
    try{
      const expected=row.files?.[lang]?.['report.'+format];
      if(!expected||!/^[a-f0-9]{64}$/.test(expected))throw Error('Missing registered checksum');
      const path=base+'/reports/'+encodeURIComponent(row.snapshot_id)+'/'+lang+'/'+format;
      const response=await getFile(path);
      const bytes=await response.arrayBuffer();
      const hash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),v=>v.toString(16).padStart(2,'0')).join('');
      if(response.headers.get('X-Content-SHA256')!==expected||hash!==expected)throw Error('Hash mismatch');
      if(!active())return;
      const objectURL=URL.createObjectURL(new Blob([bytes],{type:response.headers.get('Content-Type')||'application/octet-stream'}));
      const a=document.createElement('a');a.href=objectURL;a.download='study-'+row.snapshot_id.slice(0,12)+'-'+lang+'.'+format;
      document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(objectURL),15000);
      setReceipt(format.toUpperCase());
    }catch{if(active())setFailure(true);}
    finally{lock.current=false;if(active())setBusy(false);}
  }
  const facts=row.summary;
  const categories=facts?[
    [t('母体选择','Parent selections'),facts.parents],[t('结构分析','Structure analyses'),facts.structures],
    [t('ADMET 结果','ADMET results'),facts.admet],[t('反钓回传','Fishing returns'),facts.fishing_returns],
    [t('衍生物','Derivatives'),facts.derivatives],[t('文献','Publications'),facts.papers??0],[t('参考物','References'),facts.references??0],[t('已登记构象','Registered poses'),facts.poses??0]
  ] as const:[];
  const names:Record<string,string>={REAL_COMPUTED:t('本地计算','Local computation'),SIMULATED:t('合成示例','Simulated example'),REPLAYED:t('已有结果回放','Replayed result'),USER_SUPPLIED:t('用户提供','User supplied')};
  return <article className="report" data-testid="report-snapshot" data-snapshot={row.snapshot_id}><h3>{facts?facts.study_name+' · '+(facts.integrated?t('综合科研报告','Integrated evidence report'):t('筛选报告','Screening report')):t('已保存报告','Saved report')}</h3>
    {facts&&<><p>{facts.source_filename} · {facts.threshold===null?t('全部记录','All records'):'Vina < '+facts.threshold} · {facts.row_count} {t('行输入','input rows')} · {facts.qualified} {t('个合格身份','qualified identities')}</p>
      <p>{categories.filter(([,n])=>n>0).map(([k,n])=>k+' '+n).join(' · ')}</p>
      {!!facts.provenance.length&&<p>{t('证据来源','Evidence sources')} · {facts.provenance.map(p=>names[p]||p).join(' / ')}</p>}</>}
    <p>{t('保存时间','Saved')} · {scopedDate(row.created_at,en)}</p>
    <div className="actions">{['html','pdf','csv','zip'].map(format=><button type="button" key={format} disabled={busy||!row.files?.[lang]?.['report.'+format]} onClick={()=>void download(format)}>{t('下载','Download')} {format.toUpperCase()}</button>)}</div>
    {receipt&&<p role="status" className="notice">{t('已核验下载','Verified download')} · {receipt}</p>}
    {failure&&<p role="alert" className="error">{t('无法下载或文件校验失败。请刷新后重试。','Download or file verification failed. Reload and retry.')}</p>}
    <details><summary>{t('快照校验值','Snapshot checksum')}</summary><code>{row.snapshot_id}</code></details></article>;
}
