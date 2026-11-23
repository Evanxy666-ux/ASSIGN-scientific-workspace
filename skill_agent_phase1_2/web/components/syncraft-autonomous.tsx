'use client';
import {useScientificLabels} from './scientific-labels';
import {useEffect,useState} from 'react';
import {api,synCraftApi} from '@/lib/platform-api';
import type {Analysis} from '@/lib/research-views';
import {catalogsForSource,defaultCatalogSource,validateCatalog,type SynCraftBatch,type SynCraftCatalog,type SynCraftMode,type RegisteredDerivative} from '@/lib/syncraft-autonomous';
import {SynCraftCatalogView} from './syncraft-catalog';
import {SynCraftBatchPanel} from './syncraft-batch';

type Props={research:string;sourceRun:string;onSourceRun:(run:string)=>void;sourceRuns:Analysis[];configs:Record<string,unknown>[];catalogId?:string;onCatalog?:(id:string)=>void;candidateId?:string;onCandidate?:(id:string)=>void;onRefreshRecords?:()=>void};
export function SynCraftAutonomous({research,sourceRun,onSourceRun,sourceRuns,configs,catalogId='',onCatalog,candidateId='',onCandidate,onRefreshRecords}:Props) {
 const tx=useScientificLabels();

 const [catalogs,setCatalogs]=useState<SynCraftCatalog[]>([]),[batches,setBatches]=useState<SynCraftBatch[]>([]),[catalogError,setCatalogError]=useState(''),[batchError,setBatchError]=useState(''),[loaded,setLoaded]=useState(false),[revision,setRevision]=useState(0),[mode,setMode]=useState<SynCraftMode>('B');
 const [derivatives,setDerivatives]=useState<RegisteredDerivative[]>([]),[derivativeError,setDerivativeError]=useState('');
 const [catalogConfigs,setCatalogConfigs]=useState<Record<string,unknown>[]>([]),[configError,setConfigError]=useState('');
 useEffect(()=>{const controller=new AbortController();setLoaded(false);setCatalogError('');setBatchError('');setCatalogs([]);setBatches([]);setDerivatives([]);setDerivativeError('');
  Promise.allSettled([synCraftApi.catalogs(research,controller.signal),synCraftApi.batches(research,controller.signal),api<{items:RegisteredDerivative[]}>('/derivatives',{signal:controller.signal})]).then(([catalogResult,batchResult,derivativeResult])=>{
   if(controller.signal.aborted)return;
   if(catalogResult.status==='fulfilled'){try {const items=catalogResult.value.items.map(row=>validateCatalog(row,research));setCatalogs(items)}catch(e){setCatalogError(String(e))}}else setCatalogError(String(catalogResult.reason));
   if(batchResult.status==='fulfilled'){if(batchResult.value.items.some(row=>row.research_id&&row.research_id!==research))setBatchError('批次研究绑定不一致');else setBatches(batchResult.value.items)}else setBatchError(String(batchResult.reason));
   if(derivativeResult.status==='fulfilled'){if(Array.isArray(derivativeResult.value.items))setDerivatives(derivativeResult.value.items.filter(row=>row.research_id===research));else setDerivativeError('衍生物登记响应格式无效')}else setDerivativeError(String(derivativeResult.reason));
   setLoaded(true);
  });return()=>controller.abort();
 },[research,revision]);
 useEffect(()=>{if(loaded&&!catalogError&&!sourceRun){const source=defaultCatalogSource(catalogs,sourceRuns);if(source)onSourceRun(source)}},[loaded,catalogError,sourceRun,catalogs,sourceRuns,onSourceRun]);
 const sourceCatalogs=catalogsForSource(catalogs,sourceRun),catalog=catalogId?sourceCatalogs.find(row=>row.artifact_id===catalogId)??null:sourceCatalogs[0]??null;
 useEffect(()=>{if(catalog&&!catalogId)onCatalog?.(catalog.artifact_id)},[catalog,catalogId,onCatalog]);
 const catalogRun=catalog?.source_run_id??'';
 useEffect(()=>{setCatalogConfigs([]);setConfigError('');if(!catalogRun||catalogRun===sourceRun)return;const controller=new AbortController();api<{items:Record<string,unknown>[]}>(`/runs/${encodeURIComponent(catalogRun)}/provider-configs`,{signal:controller.signal}).then(result=>{if(!controller.signal.aborted)setCatalogConfigs(result.items.filter(row=>row.purpose==='SYNCRAFT_GENERATION'))}).catch(error=>{if(!controller.signal.aborted)setConfigError(String(error))});return()=>controller.abort()},[catalogRun,sourceRun]);
 const sourceBatches=batches.filter(row=>row.source_run_id===(catalogRun||sourceRun));
 const otherSources=catalogs.filter(row=>!sourceCatalogs.includes(row));
 const refresh=()=>{setRevision(r=>r+1);onRefreshRecords?.()};
 return <div className="syncraft-autonomous"><div className="research-section-head"><div><h2>{tx("受控分子编辑")}</h2><p>{tx("从真实规则目录开始，逐项查看结构、减重参考与本地资格，再准备模型批次。")}</p></div><button className="research-button" type="button" disabled={!loaded} onClick={refresh}>{tx("刷新登记结果")}</button></div><div className="syncraft-mode-switch" role="group" aria-label={tx("SynCraft 生成策略")}><button type="button" aria-pressed={mode==='B'} onClick={()=>setMode('B')}><b>{tx("B · 规则生成 / 模型辅助选择")}</b><span>{tx("本地规则构建候选，模型后续选择与解释")}</span></button><button type="button" aria-pressed={mode==='C'} onClick={()=>setMode('C')}><b>{tx("C · 模型提出受控编辑")}</b><span>{tx("模型提出允许的编辑，再经相同本地资格核验")}</span></button></div><div className="research-inline-controls"><label>{tx("已登记母体来源")}<select value={sourceRun} onChange={e=>{onSourceRun(e.target.value)}}><option value="">{tx("选择来源 Run")}</option>{sourceRuns.map(row=><option key={row.run_id} value={row.run_id}>{row.recipe} · {row.status} · {row.run_id.slice(0,8)}</option>)}</select></label>{sourceCatalogs.length>1?<label>{tx("本地目录")}<select value={catalog?.artifact_id??''} onChange={e=>onCatalog?.(e.target.value)}>{sourceCatalogs.map(row=><option key={row.artifact_id} value={row.artifact_id}>{row.catalog_id}</option>)}</select></label>:null}</div>{mode==='C'?<div className="syncraft-mode-explanation"><h3>{tx("模型提出编辑，必须落在受控规则内")}</h3><p>受控编辑语言记录位点、锚点、氢数与允许的操作。每份提案仍须通过连通性、化学价、完整身份、立体保留、目标与去重核验。</p><p>{tx("当前未执行新的 C 模式模型调用。下方目录是本地规则证据，可用于对照与审阅，不是模型生成结果。")}</p></div>:null}{!loaded?<p role="status" className="research-loading">{tx("正在读取本地登记目录与批次…")}</p>:catalogError?<p className="research-error" role="alert">目录 API 读取失败：{catalogError}<br/>未使用冻结页面或示例数据代替。</p>:catalog?<SynCraftCatalogView key={catalog.artifact_id} catalog={catalog} selectedId={candidateId} onSelect={onCandidate}/>:<div className="research-empty"><h3>{tx("所选来源尚无已登记规则目录")}</h3><p>{tx("没有可展示的目录计数或候选结构。")}{otherSources.length?'其他来源存在目录，请切换对应 Run。':'目录准备后将在此读取实际产物。'}</p></div>}{configError?<p className="research-error" role="alert">目录执行配置读取失败：{configError}</p>:null}{loaded?(batchError?<p className="research-error" role="alert">批次 API 读取失败：{batchError}<br/>调用次数与执行状态 UNKNOWN。</p>:<><SynCraftBatchPanel key={`${sourceRun}:${catalog?.artifact_id??''}`} catalog={catalog} batches={sourceBatches} mode={mode} configs={catalogRun===sourceRun?configs:catalogConfigs} onChange={refresh}/></>):null}</div>;
}
