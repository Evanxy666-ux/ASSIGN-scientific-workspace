'use client';
import Link from 'next/link';
import {useState} from 'react';
import {Admet} from './admet-view';
import type {AdmetResult} from './admet-view';
import {useRecord} from './syncraft-data';
import {destination} from './navigation';
import {updateLocation} from './research-context';
import {metric} from './science-types';
import type {Translate,Version,Workspace,Submit} from './science-types';
import type {Endpoint,Reference} from './literature-workspace';

type Profile={key:string;name:string;records:{model:string;version:string;provenance:string;endpoints:Endpoint[]}[]};
const csv=(x:unknown)=>{const s=String(x??'');return '"'+(/^[=+@\t\r]/.test(s)?"'":'')+s.replace(/"/g,'""')+'"';};
export function AdmetWorkspace({base,study,version,results,edits,search,available,submit,busy,t}:{base:string;study:string;version:Version;results:AdmetResult[];edits:NonNullable<Workspace['ai_derivatives']>;search:URLSearchParams;available:boolean;submit:Submit;busy:boolean;t:Translate}){
  const catalog=useRecord<{groups:Record<string,string>}>(base+'/admet-endpoints',0);
  const subjects=useRecord<{name:string;role:string;identity_hash:string;version_id:string;parent_identity_hash?:string}[]>(base+'/fishing/handoffs/subjects',results.length);
  const lineage=(subjects.data||[]).filter(s=>s.role==='DERIVATIVE'&&s.version_id===version.id);
  const [group,setGroup]=useState('');
  const refs=useRecord<{items:Reference[]}>(base+'/references?version_id='+encodeURIComponent(version.id),0);
  const [filter,setFilter]=useState(''),[sort,setSort]=useState('endpoint'),[compare,setCompare]=useState(false);
  const identity=search.get('derivative')||search.get('candidate')||version.candidates[0]?.identity_hash;
  const candidate=version.candidates.find(c=>c.identity_hash===identity),edit=edits.find(e=>e.child_identity_hash===identity);
  const names=new Map(version.candidates.map(c=>[c.identity_hash,c.mol_id]));
  for(const e of edits) names.set(e.child_identity_hash,t('改构分子','Derivative')+' '+(edits.indexOf(e)+1));
  for(const child of lineage) names.set(child.identity_hash,child.name);
  const profiles:Profile[]=Array.from(names,([key,name])=>({key,name,records:results.filter(r=>r.identity_hash===key).map(r=>({model:r.model,version:r.model_version,provenance:r.provenance,endpoints:r.endpoints}))}));
  const refProfiles:Profile[]=(refs.data?.items||[]).filter(r=>r.admet).map(r=>({key:r.id,name:r.name,records:[{model:r.admet!.model||'ADMET',version:r.admet!.model_version||'',provenance:r.admet!.provenance||t('来源记录','Source record'),endpoints:r.admet!.endpoints}]}));
  const ref=refProfiles.find(r=>r.key===search.get('reference'));
  const shown=compare?[...profiles.filter(p=>p.records.length),...refProfiles]:[...profiles.filter(p=>p.key===identity),...(ref?[ref]:[])];
  const allRows=shown.flatMap(p=>p.records.flatMap(r=>r.endpoints.map(e=>({...e,group:e.group||catalog.data?.groups[e.endpoint_id]||'',molecule:p.name,model:r.model+' '+r.version,provenance:r.provenance}))));
  const groups=[...new Set(allRows.map(r=>r.group).filter(Boolean))].sort();
  const rows=allRows.filter(r=>!group||r.group===group)
    .filter(r=>[r.endpoint_id,r.group,r.units,r.status,r.task_type,r.molecule].some(v=>v?.toLowerCase().includes(filter.toLowerCase())))
    .sort((a,b)=>sort==='molecule'?a.molecule.localeCompare(b.molecule)||a.endpoint_id.localeCompare(b.endpoint_id):a.endpoint_id.localeCompare(b.endpoint_id)||a.molecule.localeCompare(b.molecule));
  const selection=(id:string)=>{
    const d=edits.find(e=>e.child_identity_hash===id);
    const child=lineage.find(s=>s.identity_hash===id);
    updateLocation({source:version.source_id,version:version.id,derivative:d||child?id:null,candidate:d||child?null:id,parent:d?.parent_identity_hash??child?.parent_identity_hash??null,generation:d?.generation_id??null,proposal:d?.proposal_id??null,pose:null,construct:null});
  };
  function download(){
    const fields=['endpoint_id','group','molecule','value','units','task_type','status','model','provenance'] as const;
    const body=[fields.join(','),...rows.map(row=>fields.map(k=>csv(row[k])).join(','))].join('\r\n');
    const url=URL.createObjectURL(new Blob(['\ufeff',body],{type:'text/csv;charset=utf-8'}));
    const link=document.createElement('a');link.href=url;link.download='ADMET-'+study+'-'+version.id+'.csv';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  return <section className="panel" data-testid="admet-workspace"><div className="fields"><label>{t('研究分子','Study molecule')}<select value={identity||''} onChange={e=>selection(e.target.value)}>{profiles.map(p=><option value={p.key} key={p.key}>{p.name}</option>)}</select></label>
    <label>{t('参考化合物','Reference compound')}<select value={ref?.key||''} onChange={e=>updateLocation({reference:e.target.value||null,pose:null,construct:null})}><option value="">{t('未选择','None selected')}</option>{refProfiles.map(p=><option key={p.key} value={p.key}>{p.name}</option>)}</select></label>
    <button aria-pressed={compare} onClick={()=>setCompare(!compare)}>{t('比较全部已计算分子','Compare all computed molecules')}</button></div>
    <h2>{compare?t('多分子 ADMET','Multi-molecule ADMET'):profiles.find(p=>p.key===identity)?.name||'ADMET'}</h2>
    {edit&&<div className="actions"><Link href={destination('syncraft',study,{tab:'comparison',candidate:null,parent:edit.parent_identity_hash,generation:edit.generation_id,proposal:edit.proposal_id,derivative:edit.child_identity_hash})}>SynCraft</Link><Link href={destination('syncraft',study,{tab:'exports',candidate:null,parent:edit.parent_identity_hash,generation:edit.generation_id,proposal:edit.proposal_id,derivative:edit.child_identity_hash})}>{t('分子导出','Molecule exports')}</Link></div>}
    <div className="fields"><label>{t('筛选端点','Filter endpoints')}<input type="search" value={filter} onChange={e=>setFilter(e.target.value)} placeholder={t('端点、类别或单位','Endpoint, class or unit')}/></label>
      <label>{t('科学分类','Endpoint class')}<select value={groups.includes(group)?group:''} onChange={e=>setGroup(e.target.value)}><option value="">{t('全部','All classes')}</option>{groups.map(g=><option key={g}>{g}</option>)}</select></label><label>{t('排序','Sort')}<select value={sort} onChange={e=>setSort(e.target.value)}><option value="endpoint">{t('端点','Endpoint')}</option><option value="molecule">{t('分子','Molecule')}</option></select></label><button disabled={!rows.length} onClick={download}>{t('下载所示结果','Download displayed results')}</button></div>
    {refs.error&&<p role="alert">{t('参考物证据','Reference evidence')} · {refs.error}</p>}
    {rows.length?<><p>{t('各来源保留原始单位和异常标记。模型适用域尚未确立。','Each source retains its original units and range flags. Model applicability remains unestablished.')}</p><div className="table-wrap"><table><thead><tr>{['Endpoint',t('分子','Molecule'),t('预测值','Prediction'),t('单位','Unit'),t('类型','Type'),t('范围检查','Range check'),t('模型','Model'),t('来源','Provenance')].map(h=><th key={h}>{h}</th>)}</tr></thead><tbody>{rows.map((r,i)=><tr key={i}><th>{r.endpoint_id}</th><td>{r.molecule}</td><td>{metric(r.value)}</td><td>{r.units}</td><td>{r.task_type}</td><td>{r.status}</td><td>{r.model}</td><td>{r.provenance==='REAL_COMPUTED'?t('本地计算','Local calculation'):r.provenance==='SIMULATED'?t('模拟示例','Simulation'):t('已登记来源','Registered source')}</td></tr>)}</tbody></table></div></>:<p>{t('当前分子和筛选条件没有可显示的预测。','No predictions for the selected molecule and filter.')}</p>}
    {candidate&&<details open={!profiles.find(p=>p.key===identity)?.records.length}><summary>{t('运行、导入及查看原始结果','Run, import and inspect source results')}</summary><Admet key={identity} base={base} version={version.id} localAvailable={available} candidate={candidate} results={results} submit={submit} busy={busy} t={t}/></details>}
  </section>;
}
