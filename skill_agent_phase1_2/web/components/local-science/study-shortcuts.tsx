'use client';
import Link from 'next/link';
import {useEffect,useState} from 'react';
import {yuan} from './assistant-budget';
import {get} from './api-client';
import {destination,scopedDate} from './navigation';
import type {Translate} from './science-types';

type Pair={job_id:string;method:string;threshold:number;left_pose:string;right_pose:string};
type PairView={pairs:Pair[];jobs:{id:string;workflow_version?:string}[]};
export function SavedContactShortcut({study,base,t}:{study:string;base:string;t:Translate}){
  const [catalog,setCatalog]=useState<PairView|null>(null);
  useEffect(()=>{const c=new AbortController();
    get<PairView>(base+'/binding-predictions/analysis-jobs',c.signal).then(x=>{if(!c.signal.aborted)setCatalog(x);}).catch(()=>{});
    return ()=>c.abort();
  },[base]);
  const atFour=catalog?.pairs?.filter(p=>p.threshold===4&&p.method==='HEAVY_ATOM_DISTANCE');
  const native=atFour?.filter(p=>catalog?.jobs?.some(j=>j.id===p.job_id&&j.workflow_version==='assign.native-method-task.v1'));
  const pair=native?.length===1?native[0]:atFour?.length===1?atFour[0]:null;
  if(!atFour?.length)return null;
  const args:Record<string,string>={bpTab:'residues',bpMethod:'HEAVY_ATOM_DISTANCE',bpThreshold:'4',bpScope:'pair'};
  if(pair){args.bpPair=pair.left_pose+'|'+pair.right_pose;args.bpMembers=[pair.left_pose,pair.right_pose].join(',');args.bpContactJob=pair.job_id;}
  return <Link className="hub-shortcut" href={destination('binding-predictions',study,args)}>{pair?t('直接打开 4.0 Å 接触比较','Open the 4.0 Å contact comparison'):t('浏览 4.0 Å 接触比较','Explore 4.0 Å comparisons')}　→</Link>;
}
type ReviewIndex={provider_ready:boolean;cny_budget:{remaining_micro_cny:number};runs:{id:string;study_id:string;updated_at:string;objective:string}[]};
export function AssistantCard({study,base,t,en}:{study:string;base:string;t:Translate;en:boolean}){
  const [info,setInfo]=useState<ReviewIndex|null>(null),[failed,setFailed]=useState(false);
  useEffect(()=>{const controller=new AbortController();
    setInfo(null);setFailed(false);
    get<ReviewIndex>(base+'/assistant',controller.signal).then(data=>{if(!controller.signal.aborted)setInfo(data);}).catch(()=>{if(!controller.signal.aborted)setFailed(true);});
    return ()=>controller.abort();
  },[base]);
  const recent=info?.runs.find(r=>r.study_id===study);
  return <aside className="hub-assistant"><h2>{t('研究助手','Research assistant')}</h2>
    <p>{t('查看任务进度、预测依据及证据缺口。可以在提问时授权一次本地动作。','Review progress, predictions and evidence gaps. One local action may be authorized per analysis.')}</p>
    <dl><div><dt>{t('模型会话','Model session')}</dt><dd>{info?(info.provider_ready?t('已配置','Configured'):t('未配置','Not configured')):failed?t('无法读取','Unavailable'):'…'}</dd></div>
    {info?.cny_budget&&<div><dt>{t('项目剩余额度','Remaining budget')}</dt><dd>{yuan(info.cny_budget.remaining_micro_cny)}</dd></div>}</dl>
    {[t('检查任务进度','Review progress'),t('查看研究证据与缺口','Review evidence and gaps'),t('核对接触比较','Review contact comparisons')].map((label,i)=><Link key={i} className={i===0?'hub-main-action':undefined} href={destination('research-agent',study,{prefill:String(i)})}>{label} →</Link>)}
    {recent&&<div className="hub-last"><small>{t('最近分析','Last analysis')} · {scopedDate(recent.updated_at,en)}</small><Link href={destination('research-agent',study,{assistantRun:recent.id})}>{recent.objective}</Link></div>}
  </aside>;
}
