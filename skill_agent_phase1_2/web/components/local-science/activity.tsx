'use client';
import Link from 'next/link';
import {useEffect,useState} from 'react';
import {get,explain} from './api-client';
import {destination,scopedDate} from './navigation';
import type {View} from './navigation';
import type {Translate} from './science-types';
type Item={id:string;kind:string;status:string;label:string;created_at:string;source_type:string;papers?:number;references?:number;job_status?:string};
const statuses:Record<string,[string,string]>={COMPLETED:['已完成','Completed'],RUNNING:['运行中','Running'],CANCELLED:['已取消','Cancelled'],LEASE_EXPIRED_NEEDS_REVIEW:['租约已过期，待核对','Lease expired, review required'],STAGE_RECORDED:['历史阶段','Historical stage'],RECORDED:['已登记','Recorded'],FAILED:['失败','Failed'],WAITING_EXTERNAL:['等待外部交接','Awaiting external handoff'],RECEIVED:['已接收','Received']};
const operations:Record<string,[string,string]> = {
  CPU_DISCOVERY_JOB:['文献与参考物发现任务','Literature and reference discovery'], CPU_DISCOVERY_STAGE:['发现任务阶段记录','Discovery checkpoint'], CPU_DISCOVERY_EVIDENCE:['已登记的发现证据','Discovery evidence'],
  CPU_SOURCE:['保存输入文件','Source file saved'], CPU_SCREEN:['分子身份核验与筛选','Molecular QC and screening'],
  CPU_SELECTION:['保存母体选择','Parent selection saved'], CPU_DEMO:['载入合成示例','Synthetic example loaded'],
  CPU_EDIT:['登记衍生物','Derivative registered'], CPU_CONTACTS:['结构接触分析','Structural contacts'],
  CPU_CONTACT_COMPARE:['残基接触比较','Residue contact comparison'], CPU_ADMET_RESULT:['登记 ADMET 结果','ADMET result recorded'],
  CPU_REPORT:['保存报告快照','Report snapshot saved'], CPU_FAILURE:['科研操作未完成','Scientific operation failed'],
  CPU_FISHING_QUERY_PREPARED:['生成靶标反查文件','Target-fishing query prepared'],
  CPU_FISHING_FILE_IMPORTED:['登记靶标反查回传','Target-fishing return recorded']
};

const pages:Record<string,View>={
  CPU_SOURCE:'candidates',CPU_SCREEN:'candidates',CPU_SELECTION:'nominations',CPU_DEMO:'evidence',CPU_EDIT:'syncraft',
  CPU_CONTACTS:'interactions',CPU_CONTACT_COMPARE:'interactions',CPU_ADMET_RESULT:'admet',CPU_REPORT:'reports',
  CPU_FISHING_QUERY_PREPARED:'target-fishing',CPU_FISHING_FILE_IMPORTED:'target-fishing'
};
export function Activity({study,en,t,mode}:{study:string;en:boolean;t:Translate;mode:'history'|'tasks'}){
  const [items,setItems]=useState<Item[]|null>(null),[error,setError]=useState<unknown>(null);
  const [filter,setFilter]=useState('ALL'),[attempt,setAttempt]=useState(0);
  useEffect(()=>{
    let active=true, timer:ReturnType<typeof setTimeout>;
    async function load(){
      try{
        const result=await get<{research_id:string;items:Item[]}>('/researches/'+encodeURIComponent(study)+'/cpu/activity?view='+mode);
        if(result.research_id!==study||!Array.isArray(result.items))throw Error('ACTIVITY_CONTEXT_MISMATCH');
        if(active){setItems(result.items);setError(null);}
      }catch(e){if(active){setItems(null);setError(e);}}
      finally{if(active)timer=setTimeout(load,15000);}
    }
    void load();return()=>{active=false;clearTimeout(timer);};
  },[study,attempt,mode]);
  const rows=items?.filter(item=>mode==='history'||filter==='ALL'||item.status===filter);
  return <section className="panel"><h2>{mode==='tasks'?t('本地操作记录','Local task records'):t('研究时间线','Study timeline')}</h2>
    {mode==='tasks'&&<label>{t('操作状态','Operation status')}<select value={filter} onChange={e=>setFilter(e.target.value)}><option value="ALL">{t('全部状态','All statuses')}</option>{Object.entries(statuses).map(([key,words])=><option key={key} value={key}>{t(...words)}</option>)}</select></label>}
    {error!=null&&<p role="alert" className="error">{explain(error,en)} <button onClick={()=>setAttempt(n=>n+1)}>{t('重新读取','Reload')}</button></p>}
    {items===null&&error==null&&<p role="status">{t('正在读取记录…','Loading records…')}</p>}
    {rows?.length===0&&<p className="empty">{items?.length?t('没有符合此状态的记录。','No records match this status.'):t('这个研究还没有科研操作记录。','This study has no recorded scientific operations.')}</p>}
    {rows?.map(item=><article className="row" key={item.id}><div><strong>{operations[item.kind]?t(...operations[item.kind]):t('研究记录','Study record')}</strong>
      {typeof item.papers==='number'&&<small>{t('文献','Papers')} {item.papers} · {t('参考物','References')} {item.references}</small>}
      {item.job_status==='COMPLETED'&&<small>{t('该任务已完成登记','Parent job completed')}</small>}
      {item.status==='FAILED'&&<small>{item.label}</small>}
      {pages[item.kind]&&<small><Link href={destination(pages[item.kind],study)}>{t('打开相关页面','Open related page')}</Link></small>}</div>
      <div className="end"><span className="record-state" data-state={item.status}>{statuses[item.status]?t(...statuses[item.status]):item.status}</span><small>{scopedDate(item.created_at,en)}</small></div></article>)}
  </section>;
}
