'use client';
import Link from 'next/link';
import {useEffect,useState} from 'react';
import {cached,get} from './api-client';
import {destination,workflow,workflowView} from './navigation';
import type {View} from './navigation';
import type {Translate} from './science-types';

type Progress={research_id:string;screenings:number;parents:number;properties:number;structures:number;reports:number;steps:Record<string,number>};
export function StudyPipeline({study,view,t}:{study:string;view:View;t:Translate}){
  const path='/researches/'+encodeURIComponent(study)+'/cpu/pipeline';
  const [progress,setProgress]=useState<Progress|undefined>(()=>cached<Progress>(path));
  useEffect(()=>{
    let active=true, seq=0;
    async function refresh(){
      const request=++seq;
      try {const result=await get<Progress>(path);if(active&&request===seq&&result.research_id===study)setProgress(result);}
      catch{if(active&&request===seq)setProgress(undefined);}
    }
    function changed(e:Event){if((e as CustomEvent<string>).detail===study)void refresh();}
    void refresh();window.addEventListener('assign-study-updated',changed);
    return ()=>{active=false;window.removeEventListener('assign-study-updated',changed);};
  },[study,path]);
  const active=workflowView(view);
  return <nav aria-label={t('科研流水线','Research pipeline')} className="study-pipeline">
    <ol>{workflow.map(([route,zh,eng,key],i)=>{
      const count=progress?.steps?.[key];
      const selected=active===route;
      const state=count===undefined?'…':count>0?t('✓ 已完成 · '+count+' 项','✓ Complete · '+count):
        selected?t('进行中','In progress'):t('待执行','Pending');
      return <li key={key}><Link href={destination(route,study)} aria-current={selected?'step':undefined}>
        <span>{i+1}. {t(zh,eng)}</span><small data-done={!!count}>{state}</small>
      </Link></li>;
    })}</ol>
  </nav>;
}
