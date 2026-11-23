'use client';
import {useEffect, useState} from 'react';
import {api} from '@/lib/platform-api';
import {taskUrl} from '@/lib/task-navigation';
import type {ResearchState} from '@/lib/research-views';

type Row = {seed:number; molecule_id:string; target:string; status:'VERIFIED'|'UNVERIFIED';
  predicted_nm?:number; binder_probability?:number; qc_artifact_id?:string;
  construct_sha256?:string; protocol_sha256?:string};
type Stage = {study:string; run:string; rows:Row[]};

export function StagePredictions({state,en,refresh}:{state:ResearchState;en:boolean;refresh:number}) {
  const [result,setResult]=useState<Stage|null>(null);
  const [failed,setFailed]=useState(false);
  const {research,run}=state;
  useEffect(()=>{
    const controller=new AbortController();
    setFailed(false);
    api<Stage>(`/researches/${encodeURIComponent(research)}/executions/${encodeURIComponent(run)}/stage-predictions`,
      {signal:controller.signal}).then(reply=>{
      if(reply.study!==research || reply.run!==run || !Array.isArray(reply.rows)) throw Error();
      if(!controller.signal.aborted) setResult(reply);
    }).catch(()=>{if(!controller.signal.aborted) setFailed(true);});
    return ()=>controller.abort();
  },[research,run,refresh]);
  const current=result?.study===research && result.run===run ? result : null;
  const rows=current?.rows.filter(row=>(!state.molecule||row.molecule_id===state.molecule) &&
    (!state.seed||String(row.seed)===state.seed) && (!state.target||row.target===state.target) &&
    (!state.protocol||row.protocol_sha256===state.protocol) && (!state.construct||row.construct_sha256===state.construct));
  const fmt=(n:number)=>n.toLocaleString(en?'en':'zh-CN',{maximumSignificantDigits:6});
  return <section className="research-section" aria-label={en?'Individual seed results':'逐 Seed 阶段结果'}>
    <h2>{en?'Individual seed results':'逐 Seed 阶段结果'}</h2>
    {failed?<p role="alert">{en?'The latest results could not be verified.':'暂时无法核实最新阶段结果。'}</p>:
      !current?<p role="status">{en?'Reading structure QC…':'正在读取结构 QC…'}</p>:
      !rows?.length?<p>{en?'No completed structure QC matches this selection.':'当前选区尚无已完成的结构 QC。'}</p>:
      <div className="research-table-scroll"><table>
        <caption>{en?'Exploratory predictions before the complete evidence package':'完整证据包发布前的探索性预测'}</caption>
        <thead><tr><th>{en?'Molecule':'分子'}</th><th>{en?'Target':'靶点'}</th><th>Seed</th>
          <th>Predicted IC50-like (nM)</th><th>{en?'Predicted binder probability':'预测结合概率'}</th>
          <th>{en?'Source':'来源'}</th></tr></thead>
        <tbody>{rows.map(row=><tr key={JSON.stringify([row.molecule_id,row.target,row.seed,row.qc_artifact_id])}>
          <td>{row.molecule_id}</td><td>{row.target}</td><td>{row.seed}</td>
          {row.status==='VERIFIED' && Number.isFinite(row.predicted_nm) && Number.isFinite(row.binder_probability) && row.qc_artifact_id?
            <><td>{fmt(row.predicted_nm!)}</td><td>{fmt(row.binder_probability!)}</td><td>
              <a href={'/api/v1/artifacts/'+encodeURIComponent(row.qc_artifact_id)+'/download'}>{en?'Structure QC':'结构 QC'}</a></td></>:
            <td colSpan={3}>{en?'Evidence verification pending':'证据绑定待核验'}</td>}
        </tr>)}</tbody></table></div>}
    <a href={taskUrl(research,run)+'&lang='+(en?'en':'zh-CN')}>{en?'View contacts and progress for this run':'查看本轮接触分析与任务进展'}</a>
  </section>;
}
