'use client';
import {useState} from 'react';
import {filePayload,metric} from './science-types';
import type {Candidate,Submit,Translate} from './science-types';

export type AdmetResult={id:string;version_id:string;identity_hash:string;full_inchikey?:string;provenance:string;execution_origin?:string;model:string;model_version:string;source_sha256:string;endpoints:{endpoint_id:string;value:number|null;units:string;status:string;task_type?:string}[]};
const statusLabels:Record<string,[string,string]>={
  SOURCE_RANGE_VALID:['通过来源范围检查','Passed source range check'],
  INVALID_OUTPUT_RANGE:['超出来源范围','Outside source range'],
  NONFINITE_OUTPUT:['非有限输出','Nonfinite output']
};
export function moleculeResults(results:AdmetResult[],version:string,candidate:Candidate){
  return results.filter(r=>r.version_id===version&&r.identity_hash===candidate.identity_hash&&(!r.full_inchikey||r.full_inchikey===candidate.identity.full_inchikey));
}
export function ParentAdmetSummary({results,version,candidate,t}:{results:AdmetResult[];version:string;candidate:Candidate;t:Translate}){
  const matches=moleculeResults(results,version,candidate);
  const result=matches.find(r=>r.provenance==='REAL_COMPUTED')??matches.find(r=>r.provenance==='REPLAYED')??matches[0];
  if(!result)return <p data-testid="parent-admet-summary">{t('母体暂无已登记的 ADMET 结果。','No registered ADMET results for this parent.')}</p>;
  const endpoints=result.endpoints.slice(0,3);
  return <div data-testid="parent-admet-summary" data-identity={candidate.identity_hash} data-version={version}>
    <strong>{t('母体 ADMET','Parent ADMET')} · {candidate.mol_id}</strong>
    <small>{result.model} {result.model_version} · {result.provenance==='SIMULATED'?t('合成示例','Synthetic example'):result.provenance==='REAL_COMPUTED'?t('本地 CPU 预测','Local CPU prediction'):t('导入的模型结果','Imported model output')}</small>
    <dl className="metrics">{endpoints.map(e=><div key={e.endpoint_id}><dt>{e.endpoint_id}</dt><dd>{metric(e.value)} <small>{e.task_type==='classification'?t('概率（无量纲）','Probability (unitless)'):e.units}</small></dd><small>{statusLabels[e.status]?t(...statusLabels[e.status]):t('未核验','Unverified')}</small></div>)}</dl>
  </div>;
}

export function Admet({base,version,localAvailable,candidate,results,submit,busy,t}:{base:string;version:string;localAvailable:boolean;candidate:Candidate;results:AdmetResult[];submit:Submit;busy:boolean;t:Translate}){
  const [file,setFile]=useState<File|null>(null),[issue,setIssue]=useState('');
  const rows=moleculeResults(results,version,candidate);
  async function upload(){if(!file)return;setIssue('');
    if(file.size===0||file.size>1000000){setIssue(t('请提供不超过 1 MB 的非空结果文件。','Select a nonempty result file of up to 1 MB.'));return;}
    try{await submit('/admet-results',{version_id:version,identity_hash:candidate.identity_hash,content_base64:await filePayload(file)},t('已登记 ADMET 文件及其来源。','ADMET evidence and source registered.'));}
    catch{setIssue(t('无法读取文件。','Could not read the file.'));}
  }
  return <section data-testid="admet-panel" data-version={version} data-identity={candidate.identity_hash}>
    <h3>{t('已有 ADMET 结果','Existing ADMET results')} · {candidate.mol_id}</h3>
    {rows.length===0&&<p>{t('此版本的当前分子暂无 ADMET 结果。','No ADMET result for this molecule in this screening version.')}</p>}
    {rows.map(r=>{
      const provenance=r.provenance==='SIMULATED'?t('合成示例','Synthetic example'):r.provenance==='REAL_COMPUTED'?t('本地 CPU 模型预测','Local CPU model prediction'):t('导入的模型结果','Imported model output');
      return <article className="report" data-testid="admet-result" data-provenance={r.provenance} key={r.id}><strong>{r.model} {r.model_version} · {r.provenance} · {provenance}</strong>
      <p>{r.provenance==='SIMULATED'?t('下表为合成演示数值。','The following values are synthetic demonstration data.'):t('模型预测值。对该分子的适用性尚待验证。','Model predictions. Applicability to this molecule remains unverified.')}</p>
      <div className="table-wrap"><table><thead><tr><th>{t('指标','Endpoint')}</th><th>{t('数值','Value')}</th><th>{t('单位','Unit')}</th><th>{t('范围检查','Range check')}</th></tr></thead><tbody>{r.endpoints.map(e=><tr key={e.endpoint_id}><td>{e.endpoint_id}</td><td>{metric(e.value)}</td><td>{e.task_type==='classification'?t('概率（无量纲）','Probability (unitless)'):e.units}</td><td>{statusLabels[e.status]?t(...statusLabels[e.status]):t('未核验','Unverified')}</td></tr>)}</tbody></table></div>
      <a download href={'/api/v1'+base+'/admet-results/'+encodeURIComponent(r.id)+'/source'}>{t('下载 ADMET 原件','Download original ADMET file')}</a></article>;
    })}
    <button disabled={busy||!localAvailable} onClick={()=>void submit('/admet-predictions',{version_id:version,identity_hash:candidate.identity_hash},t('本地 ADMET 预测已登记。','Local ADMET prediction saved.'))}>{t('本地 ADMET 预测','Run local ADMET prediction')}</button>
    {!localAvailable&&<small>{t('本地工具页可查看模型、权重与 CPU 环境的就绪状态。','Check model, weight and CPU availability in Local tools.')}</small>}
    <form onSubmit={e=>{e.preventDefault();void upload();}}><label>{t('已有 ADMET 结果 JSON','Existing ADMET result JSON')}<input type="file" accept=".json" required onChange={e=>setFile(e.target.files?.[0]||null)}/></label><button disabled={!file||busy}>{t('导入 ADMET 结果','Import ADMET result')}</button></form>
    {issue&&<p className="error" role="alert">{issue}</p>}
  </section>;
}
