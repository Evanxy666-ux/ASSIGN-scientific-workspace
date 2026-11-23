'use client';
import {useEffect,useState} from 'react';
import {api,ApiError,mutate} from '@/lib/platform-api';
import {useWorkspaceLanguage} from './workspace-language';

type Goal={objective:string;endpoint:string;unit:string;parent_value:number|null;value:number|null;delta_child_minus_parent:number|null;status:string};
type Origin={parent_id:string;ordinal:number;canonical_record_id:string;derivative_record_id:string;objective_assessment?:{status:string;objectives:Goal[]}|null};
type Report={id:string;sha256:string;contract:{parents:{molecule_id:string;display_name?:string}[]};parents:{molecule_id:string;display_name?:string;hold_reason?:string|null;bound_evaluations:number;registered_origins:number}[];
  lineages:Origin[];evaluations:{parent_id:string;derivative_record_id:string;status:string}[]};
type ExportReceipt={snapshot_id:string;downloads:{zh:string;en:string}};
type StageReceipt={snapshot_id:string;created_at:string};
function selectInUrl(key:string,value:string){
  const url=new URL(location.href);url.searchParams.set(key,value);history.replaceState(history.state,'',url);
}

function StudyStageReports({study,en}:{study:string;en:boolean}){
  const [snapshots,setSnapshots]=useState<StageReceipt[]>([]),[selected,setSelected]=useState('');
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  const path='/researches/'+encodeURIComponent(study)+'/stage-reports';
  useEffect(()=>{
    const controller=new AbortController();
    api<{items:StageReceipt[]}>(path,{signal:controller.signal}).then(({items})=>{
      if(!controller.signal.aborted){
        const requested=new URLSearchParams(location.search).get('stageReport');
        setSnapshots(items);setSelected(requested?items.find(i=>i.snapshot_id===requested)?.snapshot_id??'':items[0]?.snapshot_id??'');
      }
    }).catch(e=>{if(!controller.signal.aborted)setError(e.message);});
    return ()=>controller.abort();
  },[path]);
  async function freeze(){
    setBusy(true);setError('');
    try{
      const result=await mutate<StageReceipt>(path,{});
      setSnapshots(previous=>[result,...previous.filter(r=>r.snapshot_id!==result.snapshot_id)]);
      setSelected(result.snapshot_id);
      selectInUrl('stageReport',result.snapshot_id);
    }catch(e){setError(e instanceof Error?e.message:(en?'Snapshot unavailable.':'未取得阶段快照。'));}
    finally{setBusy(false);}
  }
  return <section className="research-section"><h2>{en?'Study progress report':'研究阶段报告'}</h2>
    <p>{en?'Save the current stages, run scopes and evidence references. A study can have unfinished stages.':'保存当前科研阶段、各次运行范围与证据索引。尚未完成的阶段也会如实记录。'}</p>
    <button className="research-button" disabled={busy} onClick={freeze}>{en?'Save progress snapshot':'保存阶段快照'}</button>
    {snapshots.length>0&&<label>{en?'Saved at':'保存时间'} <select value={selected} onChange={e=>{setSelected(e.target.value);selectInUrl('stageReport',e.target.value);}}>
      {!selected&&<option value="">{en?'Choose a saved snapshot':'选择已保存的快照'}</option>}
      {snapshots.map(s=><option key={s.snapshot_id} value={s.snapshot_id}>{new Date(s.created_at).toLocaleString(en?'en':'zh-CN')}</option>)}</select></label>}
    {selected&&<a className="research-link" download href={'/api/v1'+path+'/'+encodeURIComponent(selected)+'/'+(en?'en':'zh')+'.zip'}>{en?'Download stage report (PDF, HTML, CSV and evidence index)':'下载阶段报告（PDF、HTML、CSV 与证据索引）'}</a>}
    {error&&<p role="alert">{error}</p>}
  </section>;
}
function PortfolioExport({study,portfolio}:{study:string;portfolio:string}){
  const en=useWorkspaceLanguage().language==='en';
  const [receipt,setReceipt]=useState<ExportReceipt|null>(null),[busy,setBusy]=useState(false),[failed,setFailed]=useState(false);
  const path='/researches/'+encodeURIComponent(study)+'/optimization-portfolios/'+encodeURIComponent(portfolio)+'/reports';
  useEffect(()=>{
    const ctrl=new AbortController();
    api<{items:StageReceipt[]}>(path,{signal:ctrl.signal}).then(({items})=>{
      const pin=new URLSearchParams(location.search).get('portfolioSnapshot');
      const id=pin?items.find(r=>r.snapshot_id===pin)?.snapshot_id:items[0]?.snapshot_id;
      if(!ctrl.signal.aborted&&id){
        const prefix='/api/v1/researches/'+encodeURIComponent(study)+'/portfolio-reports/'+id;
        setReceipt({snapshot_id:id,downloads:{en:prefix+'/en.zip',zh:prefix+'/zh.zip'}});
      }
    }).catch(()=>{if(!ctrl.signal.aborted)setFailed(true);});
    return ()=>ctrl.abort();
  },[path,study]);
  async function prepare(){
    setBusy(true);setFailed(false);
    try{
      const item=await mutate<ExportReceipt>('/researches/'+encodeURIComponent(study)+'/optimization-portfolios/'+encodeURIComponent(portfolio)+'/reports',{});
      if(!item.snapshot_id||!['zh','en'].every(lang=>item.downloads[lang as 'zh'|'en']==='/api/v1/researches/'+encodeURIComponent(study)+'/portfolio-reports/'+encodeURIComponent(item.snapshot_id)+'/'+lang+'.zip'))throw Error('Unbound download');
      setReceipt(item);selectInUrl('portfolioSnapshot',item.snapshot_id);
    }catch{setFailed(true);}finally{setBusy(false);}
  }
  return <div className="research-export">
    <button className="research-button" disabled={busy} onClick={prepare}>{busy?(en?'Preparing snapshot…':'准备快照中…'):(en?'Save current portfolio evidence':'保存当前组合证据')}</button>
    {receipt&&<a download className="research-link" href={receipt.downloads[en?'en':'zh']}>{en?'Download English evidence package':'下载中文证据包'} · ZIP</a>}
    {receipt&&<details><summary>{en?'Report snapshot':'报告快照'}</summary><code>{receipt.snapshot_id}</code></details>}
    {failed&&<p role="alert">{en?'A verified report download was not available.':'未取得经核验的报告下载。'}</p>}
  </div>;
}
export function PortfolioReport({study}:{study:string}){
  const en=useWorkspaceLanguage().language==='en';
  const [reports,setReports]=useState<Report[]|null>(null),[failed,setFailed]=useState(false),[unavailable,setUnavailable]=useState(false);
  const [selected,setSelected]=useState(''),[filter,setFilter]=useState('');
  useEffect(()=>{
    if(!study)return;const controller=new AbortController();
    setReports(null);setSelected('');setFilter('');setFailed(false);setUnavailable(false);
    api<{portfolios:Report[]}>('/researches/'+encodeURIComponent(study)+'/optimization-portfolios',{signal:controller.signal})
      .then(({portfolios})=>{if(!controller.signal.aborted){const key=new URLSearchParams(location.search).get('reportPortfolio');setReports(portfolios);setSelected(key?portfolios.find(p=>p.id===key)?.id??'':portfolios[0]?.id??'');}})
      .catch(e=>{if(!controller.signal.aborted){if(e instanceof ApiError&&e.status===404)setUnavailable(true);else setFailed(true);}});
    return()=>controller.abort();
  },[study]);
  const report=reports?.find(p=>p.id===selected);
  const parents=report?.parents.filter(p=>!filter||p.molecule_id===filter)??[];
  return <><StudyStageReports key={study} study={study} en={en}/><section className="research-section"><h2>{en?'Multi-parent optimization outcomes':'多母体优化结果'}</h2>
    {failed?<p role="alert">{en?'The registered portfolio report could not be read.':'暂时无法读取登记的优化组合。'}</p>:unavailable?
      <p>{en?'Portfolio reporting is unavailable on the connected server.':'当前后端尚未提供组合报告。'}</p>:!reports?
      <p role="status">{en?'Loading registered outcomes…':'正在读取登记结果…'}</p>:!reports.length?
      <div className="selection-empty"><p>{en?'No optimization portfolio has been registered for this study.':'本研究尚无已登记的优化组合。'}</p><a className="research-link" href={'/syncraft/?'+new URLSearchParams({research:study,portfolioView:'portfolio'})}>{en?'Open optimization portfolio':'打开优化组合'} →</a></div>:<>
      <div className="selection-filters"><label>{en?'Portfolio':'优化组合'}<select value={selected} onChange={e=>{setSelected(e.target.value);selectInUrl('reportPortfolio',e.target.value);selectInUrl('portfolioSnapshot','');setFilter('');}}>
        {reports.map((p,i)=><option key={p.id} value={p.id}>{en?'Portfolio':'组合'} {i+1} · {p.parents.length} {en?'parents':'个母体'}</option>)}</select></label>
        <label>{en?'Parent':'母体'}<select value={filter} onChange={e=>setFilter(e.target.value)}><option value="">{en?'All parents':'全部母体'}</option>
          {report?.parents.map((p,i)=><option key={p.molecule_id} value={p.molecule_id}>{p.display_name??((en?'Parent ':'母体 ')+(i+1))}</option>)}</select></label></div>
      {parents.map((p,i)=>{
        const origins=report?.lineages.filter(o=>o.parent_id===p.molecule_id)??[];
        return <article className="selection-row" key={p.molecule_id}><h3>{p.display_name??((en?'Parent ':'母体 ')+(i+1))}</h3>
          <p>{en?'Registered derivative origins':'已登记衍生物来源'} · {p.registered_origins}　{en?'Bound evaluations':'已绑定评价'} · {p.bound_evaluations}</p>
          {p.hold_reason&&<p>{en?'Execution qualification pending.':'执行资格待核验。'} <small>{p.hold_reason==='BOUND_GENERATION_BATCH_REQUIRED'?(en?'Generation batch pending.':'尚未绑定生成批次。'):''}</small></p>}
          {origins.map(o=><details key={o.derivative_record_id}><summary>{en?'Derivative from proposal':'提案产生的衍生物'} {o.ordinal}</summary>
            {o.objective_assessment?<table><caption>{en?'Registered objective comparisons':'已登记目标比较'}</caption><thead><tr><th>{en?'Endpoint':'端点'}</th><th>{en?'Parent':'母体'}</th><th>{en?'Derivative':'衍生物'}</th><th>Δ</th><th>{en?'Outcome':'结果'}</th></tr></thead>
              <tbody>{o.objective_assessment.objectives.map(g=><tr key={g.objective}><td>{g.endpoint} {g.unit}</td><td>{g.parent_value??'—'}</td><td>{g.value??'—'}</td><td>{g.delta_child_minus_parent??'—'}</td><td>{g.status==='MET'?(en?'Met':'达成'):g.status==='NOT_MET'?(en?'Not met':'未达成'):g.status==='DESCRIPTIVE_MODEL_DELTA'?(en?'Descriptive model difference':'模型描述性差值'):(en?'Not evaluable':'不可评价')}</td></tr>)}</tbody></table>:<p>{en?'Objective assessment unavailable.':'暂无目标评价。'}</p>}
            <details><summary>{en?'Evidence identity':'证据身份'}</summary><code>{o.canonical_record_id}</code></details></details>)}
        </article>;
      })}
      {report&&<details><summary>{en?'Frozen contract':'冻结合同'}</summary><code>{report.sha256}</code></details>}
      {report&&<PortfolioExport key={report.id} study={study} portfolio={report.id}/>}
    </>}
  </section></>;
}
