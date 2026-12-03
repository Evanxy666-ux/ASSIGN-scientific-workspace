'use client';
import {useState} from 'react';
import type {MouseEvent} from 'react';
import {getFile} from './api-client';
import type {Report,Translate} from './science-types';

export function ReportDownload({row,base,en,t}:{row:Report;base:string;en:boolean;t:Translate}){
  const [receipt,setReceipt]=useState(''),[failure,setFailure]=useState(false);
  const lang=en?'en':'zh';
  function url(fmt:string){return base+'/reports/'+encodeURIComponent(row.snapshot_id)+'/'+lang+'/'+fmt;}
  async function download(event:MouseEvent<HTMLAnchorElement>,format:string) {
    if(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;
    event.preventDefault();setReceipt('');setFailure(false);
    try{
      const response=await getFile(url(format));
      const buf=await response.arrayBuffer();
      const hash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',buf)),v=>v.toString(16).padStart(2,'0')).join('');
      const expected=row.files?.[lang]?.['report.'+format];
      if(!expected||response.headers.get('X-Content-SHA256')!==expected||hash!==expected)throw Error('Hash mismatch');
      const fileUrl=URL.createObjectURL(new Blob([buf],{type:response.headers.get('Content-Type')||'application/octet-stream'}));
      const a=document.createElement('a');a.href=fileUrl;a.download='study-'+row.snapshot_id.slice(0,12)+'-'+lang+'.'+format;
      document.body.appendChild(a);a.click();a.remove();window.setTimeout(()=>URL.revokeObjectURL(fileUrl),15000);
      setReceipt(format.toUpperCase()+' · SHA-256 '+hash);
    }catch{setFailure(true);}
  }
  return <article className="report"><strong>{t('已保存报告','Saved report')} · {row.snapshot_id.slice(0,12)}</strong>
    <div className="actions">{['html','pdf','csv','zip'].map(format=><a key={format} download href={'/api/v1'+url(format)} onClick={e=>void download(e,format)}>{t('下载','Download')} {format.toUpperCase()}</a>)}</div>
    {receipt&&<p role="status" className="mono">{t('已核验下载','Verified download')} · {receipt}</p>}
    {failure&&<p role="alert" className="error">{t('无法下载或文件校验失败。请刷新后重试。','Download or file verification failed. Reload and retry.')}</p>}
    <details><summary>{t('快照校验值','Snapshot checksum')}</summary><code>{row.snapshot_id}</code></details></article>;
}
