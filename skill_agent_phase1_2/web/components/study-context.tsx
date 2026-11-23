'use client';
import {useEffect,useState} from 'react';
import {api,type Research} from '@/lib/platform-api';
import {rememberStudy,taskUrl} from '@/lib/task-navigation';
import {nextStudyAction,taskLabel,type Workflow} from '@/lib/task-status';
import {useWorkspaceLanguage} from './workspace-language';

export function StudyContext({research}:{research:string}) {
  const en=useWorkspaceLanguage().language==='en';
  const [revision,setRevision]=useState(0);
  useEffect(()=>{const refresh=()=>setRevision(n=>n+1);window.addEventListener('research-workflow-updated',refresh);return()=>window.removeEventListener('research-workflow-updated',refresh);},[]);
  const [data,setData]=useState<{study:Research;flow:Workflow}|null>(null);
  useEffect(()=>{
    const c=new AbortController();setData(null);
    if(research)Promise.all([api<{items:Research[]}>('/researches',{signal:c.signal}),
      api<Workflow>('/researches/'+encodeURIComponent(research)+'/workflow',{signal:c.signal})]).then(([list,flow])=>{
      const study=list.items.find(s=>s.id===research);
      if(!c.signal.aborted&&study&&flow.research_id===research){rememberStudy(research);setData({study,flow});}
    }).catch(()=>{});
    return ()=>c.abort();
  },[research,revision]);
  if(!research)return null;
  const current=data?.study.id===research?data:null;
  const stage=current?.flow.stages.find(s=>s.current);
  return <div className="study-context" aria-label={en?'Current study':'当前研究'}>
    <a href={taskUrl(research)}>{current?current.study.display_name||current.study.name:(en?'Study tasks':'研究任务')}</a>
    {current&&<span> · {current.study.target_accession}</span>}
    {stage&&<a className="research-link" href={nextStudyAction(stage,research)}>{en?'Next':'下一步'} · {taskLabel(stage.key,en)}</a>}
  </div>;
}

