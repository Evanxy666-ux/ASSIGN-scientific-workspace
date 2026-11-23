'use client';
import {useScientificLabels} from './scientific-labels';
import {useEffect,useState} from 'react';
import {api} from '@/lib/platform-api';
import type {Snapshot} from '@/lib/api';
import {SectionTitle,Hash} from './ui';
import {Icon} from './icons';
import {CasePairedResults} from './case-paired-results';
export type CaseReportArtifact={id:string;run_id:string;kind:string;sha256:string;size_bytes:number;media_type:string;created_at:string};
const caseReportFormats:Record<string,string>={REPORT_CASE_JSON:'JSON',REPORT_CASE_CSV:'CSV',REPORT_CASE_HTML:'HTML',REPORT_CASE_PDF:'PDF',REPORT_CASE_ZIP:'ZIP',REPORT_CASE_FINAL_VIEW:'最终比较图表数据'};
export function caseReportArtifacts(items:CaseReportArtifact[],run:string):CaseReportArtifact[] {
 if(!Array.isArray(items))throw new Error('CASE_REPORT_LIST_REQUIRED');
 const selected=items.filter(item=>Object.hasOwn(caseReportFormats,item.kind));
 if(selected.some(item=>item.run_id!==run||!/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(item.id)
  ||!/^[a-f0-9]{64}$/.test(item.sha256)||!Number.isSafeInteger(item.size_bytes)||item.size_bytes<0||!item.created_at)
  ||new Set(selected.map(item=>item.id)).size!==selected.length)throw new Error('CASE_REPORT_BINDING_MISMATCH');
 return selected;
}
export function CaseReportFiles({items,run}:{items:CaseReportArtifact[];run:string}) {
 const tx=useScientificLabels();

 const files=caseReportArtifacts(items,run);
 return files.length?<ul aria-label={tx("已发布案例报告文件")}>{files.map(item=><li key={item.id}><a href={`/api/v1/artifacts/${item.id}/download`} download>{tx("下载")} {caseReportFormats[item.kind]}</a> · {item.size_bytes} {tx("bytes · 登记于")} {item.created_at}<details><summary>文件 SHA256</summary><code>{item.sha256}</code></details></li>)}</ul>:<p className="research-inline-empty">当前 Run 尚未发布案例交付文件；缺失或 HOLD 状态保留。</p>;
}
export async function readCaseReports(research:string,run:string,signal?:AbortSignal):Promise<CaseReportArtifact[]> {
 if(!research||!run)throw new Error('CASE_REPORT_RESEARCH_RUN_REQUIRED');
 const bound=await api<{id:string;research_id:string}>(`/runs/${encodeURIComponent(run)}`,{signal});
 if(bound.id!==run||bound.research_id!==research)throw new Error('CASE_REPORT_RESEARCH_RUN_MISMATCH');
 const response=await api<{items:CaseReportArtifact[]}>(`/exports?run_id=${encodeURIComponent(run)}`,{signal});
 return caseReportArtifacts(response.items,run);
}
export function PublishedCaseReports({research,run,revision=0}:{research:string;run:string;revision?:number}) {
 const tx=useScientificLabels();

 const key=`${research}|${run}`;
 const [result,setResult]=useState<{key:string;items:CaseReportArtifact[];error:boolean}|null>(null);
 useEffect(()=>{const controller=new AbortController();setResult(null);
  async function load(){try{
   const items=await readCaseReports(research,run,controller.signal);if(!controller.signal.aborted)setResult({key,items,error:false});
  }catch{if(!controller.signal.aborted)setResult({key,items:[],error:true})}}
  if(research&&run)void load();return()=>controller.abort();
 },[research,run,key,revision]);
 const current=result?.key===key?result:null;
 return <section className="research-section" data-testid="published-case-reports"><h2>{tx("已发布案例报告 · 所选 Run")}</h2>{current&&!current.error&&<CasePairedResults items={current.items} run={run} research={research}/>}<p>{tx("下载内容以报告内的范围和状态为准；页面的 Seed 筛选不会改写已发布文件。")}</p>{current?.error?<p className="research-error" role="alert">{tx("已发布报告读取失败，未展示未核验的文件。")}</p>:current?<CaseReportFiles items={current.items} run={run}/>:<p role="status">{tx("正在读取该 Run 已发布的案例报告…")}</p>}</section>;
}
export function ReportViewer({snapshot:s}:{snapshot:Snapshot}){
 const tx=useScientificLabels();
const [tab,setTab]=useState<'report'|'sources'>('report');return <><div className="report-tabs" role="tablist" aria-label={tx("报告视图")}><button role="tab" id="tab-report" aria-controls="report-panel" aria-selected={tab==='report'} onClick={()=>setTab('report')}>{tx("原始冻结报告")}</button><button role="tab" id="tab-sources" aria-controls="sources-panel" aria-selected={tab==='sources'} onClick={()=>setTab('sources')}>{tx("文件与来源哈希")}</button></div>{tab==='report'?<section id="report-panel" role="tabpanel" aria-labelledby="tab-report" className="panel"><SectionTitle title="historical-study Skill 集成证据报告" description="原文只读展示，Markdown 文件与历史 Artifact 字节一致" action={<a href="/artifacts/EVIDENCE_REPORT.md" download className="button"><Icon name="download" size={16}/>{tx("下载报告")}</a>}/><pre className="report-text">{s.report}</pre></section>:<section id="sources-panel" role="tabpanel" aria-labelledby="tab-sources" className="panel"><SectionTitle title={tx("可追溯的文件副本")} description="仅下载隔离快照；不开放任意本机路径。SHA-256 对应原始字节。"/><div className="artifact-list">{s.artifacts.map(a=><div key={a.name}><span className="artifact-icon"><Icon name="file"/></span><div><b>{a.name}</b><small>{a.bytes.toLocaleString('en-US')} bytes</small><Hash value={a.sha256}/></div><a href={a.url} download className="button" aria-label={`下载 ${a.name}`}><Icon name="download" size={16}/>{tx("下载")}</a></div>)}</div></section>}</>;}
