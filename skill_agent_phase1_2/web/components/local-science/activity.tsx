'use client';
import {useCallback,useEffect,useState} from 'react';
import {get,explain} from './api-client';
import type {Translate} from './science-types';
type Item={id:string;kind:string;status:string;label:string;created_at:string;source_type:string};
const statuses:Record<string,[string,string]>={RECORDED:['已登记','Recorded'],FAILED:['失败','Failed'],WAITING_EXTERNAL:['等待外部交接','Awaiting external handoff'],RECEIVED:['已接收','Received']};
const operations:Record<string,[string,string]> = {
  CPU_SOURCE:['保存输入文件','Source file saved'], CPU_SCREEN:['分子身份核验与筛选','Molecular QC and screening'],
  CPU_SELECTION:['保存母体选择','Parent selection saved'], CPU_DEMO:['载入合成示例','Synthetic example loaded'],
  CPU_EDIT:['登记衍生物','Derivative registered'], CPU_CONTACTS:['结构接触分析','Structural contacts'],
  CPU_CONTACT_COMPARE:['残基接触比较','Residue contact comparison'], CPU_ADMET_RESULT:['登记 ADMET 结果','ADMET result recorded'],
  CPU_REPORT:['保存报告快照','Report snapshot saved'], CPU_FAILURE:['科研操作未完成','Scientific operation failed'],
  CPU_FISHING_QUERY_PREPARED:['生成靶标反查文件','Target-fishing query prepared'],
  CPU_FISHING_FILE_IMPORTED:['登记靶标反查回传','Target-fishing return recorded']
};
export function Activity({study,en,t}:{study:string;en:boolean;t:Translate}){
  const [items,setItems]=useState<Item[]|null>(null),[error,setError]=useState<unknown>(null);
  const refresh=useCallback((signal:{active:boolean})=>{void get<{research_id:string;items:Item[]}>('/researches/'+encodeURIComponent(study)+'/cpu/activity').then(r=>{if(signal.active&&r.research_id===study){setItems(r.items);setError(null);}}).catch(e=>{if(signal.active)setError(e);});},[study]);
  useEffect(()=>{const signal={active:true};refresh(signal);const timer=setInterval(()=>refresh(signal),15000);return()=>{signal.active=false;clearInterval(timer);};},[refresh]);
  return <section className="panel"><h2>{t('研究活动','Study activity')}</h2>
    {error!=null&&<p role="alert">{explain(error,en)}</p>}
    {items===null&&error===null&&<p role="status">{t('正在读取记录…','Loading records…')}</p>}
    {items?.length===0&&<p>{t('当前研究尚无科研活动，可返回工作台导入分子。','No activity yet. Import molecules from the research workspace.')}</p>}
    {items?.map(item=><article className="row" key={item.id}><div><strong>{operations[item.kind]?t(...operations[item.kind]):t("研究记录","Study record")}</strong>{item.kind==="CPU_FAILURE"&&<small>{t("可在对应科研页面查看原因","See the scientific page for the failure reason")}</small>}</div><div className="end">{statuses[item.status]?t(...statuses[item.status]):item.status}<small>{new Date(item.created_at).toLocaleString(en?'en':'zh-CN')}</small></div></article>)}
  </section>;
}
