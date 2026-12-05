'use client';
import {useEffect,useState} from 'react';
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
  return <a className="hub-shortcut" href={destination('binding-predictions',study,args)}>{pair?t('直接打开 4.0 Å 接触比较','Open the 4.0 Å contact comparison'):t('浏览 4.0 Å 接触比较','Explore 4.0 Å comparisons')}　→</a>;
}
type ReviewIndex={enabled:boolean;provider_ready:boolean;admission_status?:string;existing_run_id?:string;runs:{id:string;study:string;updated_at:string;objective:string}[]};
export function AssistantCard({study,base,t,en}:{study:string;base:string;t:Translate;en:boolean}){
  const [info,setInfo]=useState<ReviewIndex|null>(null),[failed,setFailed]=useState(false);
  useEffect(()=>{const c=new AbortController();
    get<ReviewIndex>(base+'/project-agent',c.signal).then(x=>{if(!c.signal.aborted)setInfo(x);}).catch(()=>{if(!c.signal.aborted)setFailed(true);});
    return ()=>c.abort();
  },[base]);
  const latest=info?.runs?.filter(r=>r.study===study).sort((a,b)=>b.updated_at.localeCompare(a.updated_at))[0];
  const canStart=info?.enabled&&info.admission_status==='AVAILABLE';
  const occupied=info?.admission_status==='OCCUPIED';
  const original=occupied?info?.runs.find(r=>r.study===study&&r.id===info.existing_run_id):undefined;
  const progressLink:Record<string,string>={mode:'progress'};
  if(canStart)progressLink.goal='recovery';
  else if(original)progressLink.projectRun=original.id;
  const actionLabel=canStart?t('检查进度与可恢复任务','Check progress and recoverable tasks'):
    occupied?t('查看已有检查','View saved review'):t('查看检查权限','View review permissions');
  const slot=info?.admission_status==='OCCUPIED'?t('已用于原问题','Used by the saved question'):info?.admission_status==='AVAILABLE'?t('可提交','Available'):t('暂不可用','Unavailable');
  return <aside className="hub-assistant"><h2>{t('研究助手','Research assistant')}</h2>
    <p>{t('按需检查任务与证据。恢复登记或补算距离取决于任务状态和授权。','Inspect tasks and evidence on demand. Registration recovery and distance calculations require authorization.')}</p>
    <dl><div><dt>{t('模型会话','Model session')}</dt><dd>{info?(info.provider_ready?t('已配置','Configured'):t('未配置','Not configured')):failed?t('未能核验','Unverified'):'…'}</dd></div>
    <div><dt>{t('进度检查名额','Review slot')}</dt><dd>{info?slot:failed?t('未能核验','Unverified'):'…'}</dd></div></dl>
    <a className="hub-main-action" href={destination('research-agent',study,progressLink)}>{actionLabel}　→</a>
    <a href={destination('research-agent',study,{mode:'evidence',goal:'evidence'})}>{t('查看研究证据与缺口','Review evidence and gaps')} →</a>
    <a href={destination('research-agent',study,{mode:'contact',goal:'comparison'})}>{t('查看接触研判记录','View contact review records')} →</a>
    {latest&&<div className="hub-last"><small>{t('最近检查','Last review')} · {scopedDate(latest.updated_at,en)}</small><a href={destination('research-agent',study,{mode:'progress',projectRun:latest.id})}>{latest.objective} →</a></div>}
    <small>{t('浏览已保存记录无需模型会话。','Saved records can be read without a model session.')}</small>
  </aside>;
}
