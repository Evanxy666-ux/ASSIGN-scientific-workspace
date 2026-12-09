'use client';
import Link from 'next/link';
import {useEffect,useState} from 'react';
import {cached,get} from './api-client';
import {destination} from './navigation';
import type {View} from './navigation';
import type {Translate} from './science-types';

type Progress={research_id:string;screenings:number;parents:number;properties:number;structures:number;reports:number};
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
  const stages:{label:string;to:View;href:string;value:number|undefined;views:View[]}[]=[
    {label:t('导入与筛选','Import and screen'),to:'candidates',href:destination('candidates',study)+'#intake',value:progress?.screenings,views:['candidates']},
    {label:t('选定母体','Select parent'),to:'candidates',href:destination('candidates',study)+'#parent-selection',value:progress?.parents,views:['nominations']},
    {label:t('性质与改构','Properties and edits'),to:'admet',href:destination('admet',study),value:progress?.properties,views:['admet','target-fishing','syncraft']},
    {label:t('结构与结合预测','Structure and binding'),to:'binding-predictions',href:destination('binding-predictions',study),value:progress?.structures,views:['binding-predictions','interactions']},
    {label:t('报告与助手研判','Reports and assistant'),to:'reports',href:destination('reports',study),value:progress?.reports,views:['reports','research-agent']}
  ];
  return <nav aria-label={t('科研流水线','Research pipeline')} className="study-pipeline"><ol>{stages.map((s,i)=>
    <li key={s.label}><Link href={s.href} aria-current={s.views.includes(view)?'step':undefined}>
      <span>{i+1}. {s.label}</span><small aria-label={t('已登记记录','Saved records')}>{s.value===undefined?'…':s.value>0?'✓ '+s.value:s.value}</small>
    </Link></li>)}</ol></nav>;
}
