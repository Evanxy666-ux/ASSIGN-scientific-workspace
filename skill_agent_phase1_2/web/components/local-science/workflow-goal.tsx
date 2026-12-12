'use client';
import Link from 'next/link';
import {useEffect,useState} from 'react';
import {cached,get} from './api-client';
import {destination,workflow,workflowView} from './navigation';
import type {View} from './navigation';
import type {Workspace,Translate} from './science-types';
import {ReportDownload} from './report-download';

type Progress={steps:Record<string,number>};
type Props={view:View;study:string;base:string;t:Translate;qualified?:number;hits?:number;rows?:number;parents:number;derivatives:number;models:number;returns:number};
export function WorkflowGoal({view,study,base,t,qualified,hits,rows,parents,derivatives,models,returns}:Props){
  const path=base+'/pipeline';
  const [progress,setProgress]=useState(()=>cached<Progress>(path));
  useEffect(()=>{
    const ctrl=new AbortController();
    const refresh=()=>get<Progress>(path,ctrl.signal).then(p=>{if(!ctrl.signal.aborted)setProgress(p);}).catch(()=>{});
    function changed(e:Event){if((e as CustomEvent).detail===study)void refresh();}
    void refresh();window.addEventListener('assign-study-updated',changed);
    return ()=>{ctrl.abort();window.removeEventListener('assign-study-updated',changed);};
  },[path,study]);
  const i=workflow.findIndex(([route])=>route===workflowView(view)), next=workflow[i+1];
  if(i<0||!next)return null;
  const goals=[
    t('导入分子，按阈值和化学身份检查筛出可继续研究的候选。','Screen molecules by threshold and check chemical identities.'),
    t('用文献中的先导物和实验结构建立比较基准。','Choose literature leads and experimental structures for comparison.'),
    t('比较预测构象与参考口袋，检查残基接触和化学相互作用。','Compare predicted poses, reference contacts and chemical interactions.'),
    t('用反钓线索排查潜在风险，结合已有证据确定母体。','Review target hypotheses and select a parent using the available evidence.'),
    t('对母体进行改构，比较性质预测并挑选值得复算的分子。','Edit the parent, compare predicted properties and prioritize follow-up calculations.')
  ];
  const stats=[
    [[t('原始行','Input rows'),rows],[t('阈值命中','Threshold hits'),hits],[t('合格分子','Qualified'),qualified]],
    [[t('合格分子','Qualified'),qualified],[t('已登记参考','References'),progress?.steps.references],[t('结合记录','Binding records'),progress?.steps.binding]],
    [[t('合格分子','Qualified'),qualified],[t('结合记录','Binding records'),progress?.steps.binding],[t('改构分子','Derivatives'),derivatives]],
    [[t('合格分子','Qualified'),qualified],[t('已回传','Returns'),returns],[t('母体选择','Parent selections'),parents]],
    [[t('母体选择','Parent selections'),parents],[t('改构分子','Derivatives'),derivatives],['ADMET',models]]
  ][i];
  return <section className="panel workflow-goal"><div><h2>{goals[i]}</h2>
    <Link className="next-step" href={destination(next[0],study)}>{t('下一步：前往第 '+(i+2)+' 步','Next · Step '+(i+2))} →</Link></div>
    <dl>{stats.map(([k,v])=><div key={k}><dt>{k}</dt><dd>{v??'—'}</dd></div>)}</dl></section>;
}

export function LegacyArchive({base,rows,en,t}:{base:string;rows:Workspace['reports'];en:boolean;t:Translate}){
  const [early,setEarly]=useState<{snapshot_id:string}[]>([]),[binding,setBinding]=useState<{id:string}[]>([]);
  const [failed,setFailed]=useState(false);
  useEffect(()=>{
    const c=new AbortController(),fail=()=>{if(!c.signal.aborted)setFailed(true);};
    get<{items:typeof early}>(base+'/evidence/reports',c.signal).then(x=>setEarly(x.items)).catch(fail);
    get<{snapshots:typeof binding}>(base+'/binding-predictions/outputs',c.signal).then(x=>setBinding(x.snapshots)).catch(fail);
    return ()=>c.abort();
  },[base]);
  if(!rows.length&&!early.length&&!binding.length)return failed?<p role="alert">{t('早期归档未能全部读取。','Some archives were unavailable.')}</p>:null;
  return <details className="panel legacy-archive-drawer" id="legacy-reports"><summary>{t('早期历史快照归档（只读 · '+(rows.length+early.length+binding.length)+' 份）','Early snapshots · Read-only archive ('+(rows.length+early.length+binding.length)+')')}</summary>
    {rows.map(row=><ReportDownload key={row.snapshot_id} {...{row,base,t,en}}/>)}
    {early.map((r,i)=><p className="actions" key={r.snapshot_id}>{t('研究快照','Research snapshot')} {i+1}
      {['zh','en'].flatMap(lang=>['summary.pdf','summary.html','archive.zip'].map(file=><a key={lang+file} download href={'/api/v1'+base+'/evidence/reports/'+r.snapshot_id+'/'+lang+'/'+file}>{lang.toUpperCase()} {file}</a>))}</p>)}
    {binding.map((r,i)=><p className="actions" key={r.id}>{t('结合预测快照','Binding snapshot')} {i+1}
      <a download href={'/api/v1'+base+'/binding-predictions/outputs/'+r.id+'/package?revision=1'}>ZIP</a>
      <a download href={'/api/v1'+base+'/binding-predictions/outputs/'+r.id+'/snapshot'}>JSON</a></p>)}
  </details>;
}
