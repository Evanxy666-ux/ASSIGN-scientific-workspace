'use client';
import {useCallback,useEffect,useState} from 'react';
import {get,explain} from './api-client';
import type {Translate} from './science-types';
type Item={id:string;kind:string;status:string;label:string;created_at:string;source_type:string};
const statuses:Record<string,[string,string]>={RECORDED:['已登记','Recorded'],FAILED:['失败','Failed'],WAITING_EXTERNAL:['等待外部交接','Awaiting external handoff'],RECEIVED:['已接收','Received']};
export function Activity({study,en,t}:{study:string;en:boolean;t:Translate}){
  const [items,setItems]=useState<Item[]|null>(null),[error,setError]=useState<unknown>(null);
  const refresh=useCallback((signal:{active:boolean})=>{void get<{research_id:string;items:Item[]}>('/researches/'+encodeURIComponent(study)+'/cpu/activity').then(r=>{if(signal.active&&r.research_id===study){setItems(r.items);setError(null);}}).catch(e=>{if(signal.active)setError(e);});},[study]);
  useEffect(()=>{const signal={active:true};refresh(signal);const timer=setInterval(()=>refresh(signal),15000);return()=>{signal.active=false;clearInterval(timer);};},[refresh]);
  return <section className="panel"><h2>{t('研究活动','Study activity')}</h2>
    {error!=null&&<p role="alert">{explain(error,en)}</p>}
    {items===null&&error===null&&<p role="status">{t('正在读取记录…','Loading records…')}</p>}
    {items?.length===0&&<p>{t('当前研究尚无科研活动，可返回工作台导入分子。','No activity yet. Import molecules from the research workspace.')}</p>}
    {items?.map(item=><article className="row" key={item.id}><div><strong>{item.label}</strong><small>{item.kind} · {item.source_type}</small></div><div className="end">{statuses[item.status]?t(...statuses[item.status]):item.status}<small>{new Date(item.created_at).toLocaleString(en?'en':'zh-CN')}</small></div></article>)}
  </section>;
}
