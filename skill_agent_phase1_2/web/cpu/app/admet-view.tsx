'use client';
import {useState} from 'react';
import {filePayload,metric} from './science-types';
import type {Candidate,Submit,Translate} from './science-types';
export type AdmetResult={id:string;version_id:string;identity_hash:string;provenance:string;model:string;model_version:string;source_sha256:string;endpoints:{endpoint_id:string;value:number;units:string;status:string}[]};
export function Admet({base,version,localAvailable,candidate,results,submit,busy,t}:{base:string;version:string;localAvailable:boolean;candidate:Candidate;results:AdmetResult[];submit:Submit;busy:boolean;t:Translate}){
  const [file,setFile]=useState<File|null>(null),[issue,setIssue]=useState('');
  const rows=results.filter(r=>r.version_id===version&&r.identity_hash===candidate.identity_hash);
  async function upload(){if(!file)return;setIssue('');
    if(file.size===0||file.size>1000000){setIssue(t('请提供不超过 1 MB 的非空结果文件。','Select a nonempty result file of up to 1 MB.'));return;}
    try{await submit('/admet-results',{version_id:version,identity_hash:candidate.identity_hash,content_base64:await filePayload(file)},t('已登记 ADMET 文件及其来源。','ADMET evidence and source registered.'));}
    catch{setIssue(t('无法读取文件。','Could not read the file.'));}
  }
  return <details><summary>{t('已有 ADMET 结果','Existing ADMET results')} ({rows.length})</summary><p>{t('导入与此分子匹配的 ADMET-AI 2.0.1 结果文件。回放和合成结果分别标注。','Import an ADMET-AI 2.0.1 result matching this molecule. Replays and synthetic values retain separate labels.')}</p>
    <button disabled={busy||!localAvailable} onClick={()=>void submit('/admet-predictions',{version_id:version,identity_hash:candidate.identity_hash},t('本地 ADMET 预测已登记。','Local ADMET prediction saved.'))}>{t('本地 ADMET 预测','Run local ADMET prediction')}</button>
    {!localAvailable&&<small>{t('如需本地预测，请在本地科学工具页面核对模型、权重及 CPU 环境。','For local prediction, check the model, weights and CPU environment in Local tools.')}</small>}
    <form onSubmit={e=>{e.preventDefault();void upload();}}><label>{t('已有 ADMET 结果 JSON','Existing ADMET result JSON')}<input type="file" accept=".json" required onChange={e=>setFile(e.target.files?.[0]||null)}/></label><button disabled={!file||busy}>{t('导入 ADMET 结果','Import ADMET result')}</button></form>
    {issue&&<p className="error" role="alert">{issue}</p>}{rows.map(r=><article className="report" key={r.id}><strong>{r.model} {r.model_version} · {r.provenance}</strong><p>{r.provenance==='REAL_COMPUTED'?t('本地 CPU 接受的模型输出；适用性待验证。','Model output computed on the local CPU; applicability remains unverified.'):t('用户提供的模型输出；适用性待验证。','User-supplied model output; applicability remains unverified.')}</p><div className="table-wrap"><table><thead><tr><th>{t('指标','Endpoint')}</th><th>{t('数值','Value')}</th><th>{t('单位','Unit')}</th><th>{t('范围检查','Range check')}</th></tr></thead><tbody>{r.endpoints.map(e=><tr key={e.endpoint_id}><td>{e.endpoint_id}</td><td>{metric(e.value)}</td><td>{e.units}</td><td>{e.status==='SOURCE_RANGE_VALID'?t('来源范围内','In source range'):t('超出有效范围','Outside valid range')}</td></tr>)}</tbody></table></div><a download href={'/api/v1'+base+'/admet-results/'+encodeURIComponent(r.id)+'/source'}>{t('下载 ADMET 原件','Download original ADMET file')}</a></article>)}</details>;
}
