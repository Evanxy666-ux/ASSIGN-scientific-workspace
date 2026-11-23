'use client';
import {useScientificLabels} from './scientific-labels';
import {useEffect,useState} from 'react';
import {useWorkspaceLanguage} from './workspace-language';
import {api,mutate,type Research} from '@/lib/platform-api';
import {formatScientificValue} from '@/lib/research-format';
import type {DrugclipHandoff as Handoff} from '@/lib/discovery-workflow';
type Molecule={id:string;external_id:string;batch_id:string;role?:string};
type Obj=Record<string,unknown>;
const err=(e:unknown)=>e instanceof Error?e.message:'请求未完成';
export async function uploadCsv(research:string,file:File){
  if(file.size>2_000_000)throw new Error('CSV exceeds 2 MB');
  const bytes=new Uint8Array(await file.arrayBuffer());
  const sha=async (data:BufferSource)=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',data)),b=>b.toString(16).padStart(2,'0')).join('');
  const key='csv-'+await sha(new TextEncoder().encode(JSON.stringify([research,file.name,await sha(bytes)])));
  let text='';
  for(let i=0;i<bytes.length;i+=32768)text+=String.fromCharCode(...bytes.subarray(i,i+32768));
  return mutate<{id:string}>('/inputs',{research_id:research,filename:file.name,content_base64:btoa(text),media_type:'text/csv'},key);
}
function Stages({items,current}:{items:string[];current:number}){return <ol className="research-stage-list" aria-label="工作流程">{items.map((title,i)=><li key={title} data-active={i===current} aria-current={i===current?'step':undefined}><b>{i+1}. {title}</b><span>{i<current?'已登记':i===current?'当前阶段':'等待前序证据'}</span></li>)}</ol>}
function ErrorLine({error}:{error:string}){return error?<p className="research-error" role="alert">{error}</p>:null}
export {NewResearchWizard} from './study-registration';
type Plan={id:string;kind:string;plan_sha256:string;plan:{status?:string;execution_status?:string;seeds?:number[];hold_reasons?:string[];required_evidence?:string[];reuse_semantics?:string;scientific_protocol?:{seeds?:number[]}}};
function SavedPlan({item}:{item:Plan}){
 const tx=useScientificLabels();
 const en=useWorkspaceLanguage().language==='en';
 const plan=item.plan;
 const seeds=Array.isArray(plan.seeds)?plan.seeds:plan.scientific_protocol?.seeds;
 return <article className="research-result-status"><div>
   <h3>{item.kind}{plan.status&&' · '+plan.status}</h3>
   {Array.isArray(seeds)&&seeds.length>0&&<p>Seeds {seeds.join(' / ')}</p>}
   <p>{plan.execution_status??(en?'Execution status was not recorded for this plan.':'此计划未登记执行状态。')}</p>
   {Array.isArray(plan.hold_reasons)&&plan.hold_reasons.length>0&&<p>HOLD：{plan.hold_reasons.join('；')}</p>}
   <details><summary>{tx("所需证据与计划来源")}</summary>
     {Array.isArray(plan.required_evidence)&&<p>{plan.required_evidence.join('；')}</p>}
     <code>{item.plan_sha256}</code>{plan.reuse_semantics&&<p>{plan.reuse_semantics}</p>}
   </details>
 </div></article>;
}
export function EvaluationPlans({research,molecules,targetPanel,handoffId}:{research:string;molecules:Molecule[];targetPanel:string;handoffId?:string}){
 const tx=useScientificLabels();

 const [items,setItems]=useState<Plan[]>([]),[selected,setSelected]=useState<string[]>([]),[kind,setKind]=useState('B1_SINGLE_SEED'),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 useEffect(()=>{const controller=new AbortController();setItems([]);setSelected([]);api<{items:Plan[]}>(`/researches/${research}/evaluation-plans`,{signal:controller.signal}).then(r=>{if(!controller.signal.aborted)setItems(r.items)}).catch(e=>{if(!controller.signal.aborted)setError(err(e))});return()=>controller.abort()},[research]);
 async function create(){setBusy(true);setError('');try{const plan=await mutate<Plan>(`/researches/${research}/evaluation-plans`,{kind,molecule_ids:selected,...(targetPanel?{target_panel_id:targetPanel}:{}),...(handoffId?{handoff_id:handoffId}:{})});setItems(old=>[plan,...old])}catch(e){setError(err(e))}finally{setBusy(false)}}
 return <div className="research-lane"><h3>{tx("统一评价计划")}</h3><p>B1 为单 Seed 探索；C 为正式三 Seed 计划。冻结计划不会启动外部任务。</p><div className="research-native-form"><label>{tx("计划类型")}<select value={kind} onChange={e=>setKind(e.target.value)}><option value="B1_SINGLE_SEED">{tx("B1 · 单 Seed 探索（17）")}</option><option value="FORMAL_C_THREE_SEED">{tx("C · 正式三 Seed 比较（17 / 29 / 43）")}</option></select></label><label>{tx("登记分子（多选）")}<select multiple aria-label={tx("评价计划分子")} value={selected} onChange={e=>setSelected(Array.from(e.target.selectedOptions,o=>o.value))} size={Math.min(5,Math.max(2,molecules.length))}>{molecules.map(m=><option key={m.id} value={m.id}>{m.external_id}</option>)}</select></label><p className="research-muted">{tx("B1 选择 1 个分子；C 选择至少 2 个不同化学身份的分子。")}</p><button className="research-button" disabled={busy||(kind==='B1_SINGLE_SEED'?selected.length!==1:selected.length<2)} onClick={create}>{tx("冻结可审阅计划")}</button></div><ErrorLine error={error}/>{items.map(p=><SavedPlan key={p.id} item={p}/>)}</div>;
}

export function HandoffResult({handoff,name,historical=false}:{handoff:Handoff;name:string;historical?:boolean}){
 const tx=useScientificLabels();

 const [page,setPage]=useState(0),payload=handoff.result?.payload as Obj|undefined,discovery=payload?.discovery as Obj|undefined,rows=(discovery?.records??[]) as Obj[];
 useEffect(()=>setPage(0),[handoff.id]);
 const size=25,pages=Math.max(1,Math.ceil(rows.length/size));
 const en=useWorkspaceLanguage().language==='en';
 const v2=handoff.manifest.contract_version==='2.0',bound=v2?handoff.current_query_verification?.status==='VERIFIED':payload?.query_binding_verified===true;
 const title=rows.length?`${rows.length} 条已登记命中`:payload?'已登记返回，未解析到命中':handoff.state==='EXPORTED'?`${v2?'3D':'交接'}文件已就绪，等待网站提交`:handoff.state==='WAITING_EXTERNAL_DRUGCLIP_RESULT'?(en?'Awaiting DrugCLIP website results':'等待DrugCLIP网站结果'):(en?'No registered result yet':'尚无已登记外部结果');
 const note=rows.length?'这些命中来自已登记的外部 DrugCLIP 返回；分值不是结合亲和力。查询绑定通过也不等于目标构建体、选择性或毒性已验证。':payload?'已登记外部返回，当前没有可显示命中。':'尚未登记外部 DrugCLIP 返回。提交与结果导入后再核验查询绑定及目标构建体资格。';
 return <div className="research-lane" aria-label={historical?'历史交接结果':'当前交接结果'}><h3>{historical?'历史 · ':''}{name} · {title}</h3><dl className="research-properties"><div><dt>交接状态</dt><dd>{handoff.state}</dd></div><div><dt>查询身份绑定</dt><dd>{bound?'已核验当前交接输入':payload?'HOLD · 尚未核验':'尚无结果'}</dd></div><div><dt>{tx("目标构建体资格")}</dt><dd>{String(handoff.qualification?.status??'尚未核验')}</dd></div><div><dt>{tx("来源范围")}</dt><dd>{historical?tx("历史 v1 交接"):tx("本研究独立 v2 交接")}</dd></div></dl><p className="research-muted">{note}</p>{rows.length?<details className="research-limitations"><summary>查看{historical?tx("历史"):tx("当前")} {rows.length} 条命中 · 保留来源顺序</summary><div className="research-table-scroll"><table><caption>{name} {historical?tx("历史"):tx("当前")}交接命中 · 第 {page+1} / {pages} 页</caption><thead><tr><th>{tx("来源序号")}</th><th>{tx("模型 / 口袋")}</th><th>{tx("原始 score")}</th><th>{tx("目标提示")}</th><th>{tx("构建体资格")}</th></tr></thead><tbody>{rows.slice(page*size,(page+1)*size).map((r,i)=><tr key={String(r.discovery_record_id??i)}><td>{String(r.source_ordinal??'未记录')}</td><td>{String(r.model_pocket_identifier??'未记录')}</td><td title={String(r.score??'')}>{formatScientificValue(r.score,'score')}</td><td>{String(r.target_accession_hint??'未知')}</td><td>{String(r.construct_qualification??'HOLD')}</td></tr>)}</tbody></table></div><div className="research-actions"><button className="research-button" disabled={page===0} onClick={()=>setPage(p=>p-1)}>{tx("上一页")}</button><button className="research-button" disabled={page+1>=pages} onClick={()=>setPage(p=>p+1)}>{tx("下一页")}</button></div></details>:null}</div>;
}
