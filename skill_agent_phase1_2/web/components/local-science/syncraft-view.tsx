'use client';
import Link from 'next/link';
import {useState,useSyncExternalStore} from 'react';
import {AiEditing,reasonText} from './ai-editing';
import type {Generation,Proposal} from './ai-editing';
import {Chemistry} from './chemistry-view';
import {useRecord} from './syncraft-data';
import {ResultPanel} from './syncraft-result';
import {updateLocation} from './research-context';
import {currentContext,destination} from './navigation';
import type {Version,Selection,Derivative,Submit,Translate} from './science-types';
import type {AdmetResult} from './admet-view';

const event='assign-syncraft-view';
function listen(callback:()=>void){
  window.addEventListener(event,callback);window.addEventListener('popstate',callback);
  return ()=>{window.removeEventListener(event,callback);window.removeEventListener('popstate',callback);};
}
function navigate(changes:Record<string,string|null>){
  const url=new URL(window.location.href);
  for(const [key,value] of Object.entries(changes)){
    if(value)url.searchParams.set(key,value);else url.searchParams.delete(key);
  }
  if(url.href!==location.href){updateLocation(changes);window.dispatchEvent(new Event(event));}
}
export function History({rows,t,show}:{rows:Generation[];t:Translate;show:(g:Generation,p:Proposal)=>void}){
  return <section className="panel" data-testid="generation-history"><h2>{t('生成历史','Generation history')}</h2>
    {!rows.length&&<p>{t('此母体暂无生成记录。','No generations for this parent.')}</p>}
    {rows.map((g,i)=><article className="sc-history" key={g.id} data-testid="ai-generation"><div><strong>{t('生成','Generation')} {rows.length-i}</strong><span>{g.response_model??g.model}</span>{g.usage?.total_tokens!=null&&<span>{g.usage.total_tokens} tokens</span>}<span>{g.status}</span></div>
    <p>{g.objective}</p>{g.reason&&<p>{reasonText(g.reason,t)} <code>{g.reason}</code></p>}
    {g.proposals?.map(p=><div key={p.proposal_id}><b>{p.status}</b>{p.reason&&<span>{reasonText(p.reason,t)} <code>{p.reason}</code></span>}{p.receipt&&<button onClick={()=>show(g,p)}>{t('查看结果','View result')}</button>}</div>)}</article>)}</section>;
}
type Props={edits?:{generation_id:string;proposal_id:string;child_identity_hash:string}[];base:string;version:Version;selections:Selection[];derivatives:Derivative[];admetResults:AdmetResult[];admetAvailable:boolean;submit:Submit;busy:boolean;t:Translate;en:boolean};
const tabs=[
 ['comparison','结构比较','Comparison'],['validation','科学验证','Scientific validation'],['admet','ADMET','ADMET'],['exports','导出与候选','Exports & candidates'],
 ['new','新建改构','New generation'],['history','生成历史','Generation history'],['evidence','技术证据','Technical evidence']
] as const;
import {CampaignPanel} from './ai-editing';

export function SynCraft(props:Props){
  const {base,version,selections,t,en}=props;
  const search=useSyncExternalStore(listen,()=>window.location.search,()=>'');
  const q=new URLSearchParams(search);
  const [revision,refresh]=useState(0);
  const history=useRecord<{items:Generation[]}>(base+'/syncraft/generations?version_id='+encodeURIComponent(version.id),revision);
  const inventory=useRecord<{molecules:{name:string;role:string;identity_hash:string;version_id:string;full_inchikey:string}[]}>(base+'/nominations',revision+props.derivatives.length);
  const parentHash=q.get('candidate')??q.get('parent')??selections.find(s=>version.candidates.some(c=>c.identity_hash===s.identity_hash))?.identity_hash;
  const c=version.candidates.find(c=>c.identity_hash===parentHash);
  const rows=(history.data?.items||[]).filter(g=>g.identity_hash===c?.identity_hash);
  const accepted=rows.flatMap(g=>(g.proposals||[]).filter(p=>p.receipt?.child?.identity&&['ACCEPTED','DUPLICATE','REGISTERED'].includes(p.status)).map(p=>({g,p})));
  const choices=accepted.filter((a,i)=>accepted.findIndex(b=>b.p.receipt?.child?.identity?.full_inchikey===a.p.receipt?.child?.identity?.full_inchikey)===i);
  const explicit=q.has('generation')||q.has('proposal');
  const derivativeFor=(g:Generation,p:Proposal)=>props.edits?.find(e=>e.generation_id===g.id&&e.proposal_id===p.proposal_id)?.child_identity_hash||p.receipt?.child?.identity?.identity_hash;
  const local=props.derivatives.filter(d=>d.parent_identity_hash===c?.identity_hash);
  const rule=local.find(d=>d.id===q.get('localChild'));
  const readable=(hash:string|undefined,i:number,ai:boolean)=>{
    const entry=inventory.data?.molecules.find(m=>m.role==='DERIVATIVE'&&m.identity_hash===hash&&m.version_id===version.id);
    return (entry?.name||((c?.mol_id||'')+(ai?'-SC':'-R')+(i+1)))+'（'+(ai?t('AI 辅助改构','AI-assisted'):t('本地规则改构','Local rule'))+'）';
  };
  const item=rule&&!explicit?undefined:explicit?accepted.find(a=>a.g.id===q.get('generation')&&a.p.proposal_id===q.get('proposal')&&(!q.get('derivative')||derivativeFor(a.g,a.p)===q.get('derivative'))):
    q.get('derivative')?choices.find(a=>derivativeFor(a.g,a.p)===q.get('derivative')):choices[0];
  const childHash=item?derivativeFor(item.g,item.p):undefined;
  const mode=q.get('mode')??(item?'AI':'LOCAL'),tab=q.get('tab')??(item?'comparison':'new');
  const invalid=(parentHash&&!c)||((explicit||q.has('derivative'))&&history.data&&!item)||['parent','generation','proposal','mode','tab'].some(k=>q.getAll(k).length>1);
  function select(g:Generation,p:Proposal){navigate({localChild:null,candidate:null,parent:g.identity_hash,derivative:derivativeFor(g,p)||null,pose:null,construct:null,generation:g.id,proposal:p.proposal_id,tab:'comparison'});}
  const reset=()=>navigate({candidate:null,parent:null,derivative:null,pose:null,construct:null,generation:null,proposal:null,tab:null,mode:null});
  return <div className="sc-workbench" data-testid="syncraft-results">
    <div className="sc-controls"><label>{t('选择母体','Selected parent')}<select aria-label={t('选择母体','Selected parent')} value={c?.identity_hash||''} onChange={e=>navigate({candidate:e.target.value,parent:null,derivative:null,pose:null,construct:null,generation:null,proposal:null,tab:null,mode:null})}><option disabled value="">{t('选择合格母体','Choose a qualified parent')}</option>{version.candidates.map(m=><option key={m.identity_hash} value={m.identity_hash}>{m.mol_id}</option>)}</select></label>
      {!!(choices.length+local.length)&&<label>{t('已接纳衍生物','Accepted derivative')}<select aria-label={t('已接纳衍生物','Accepted derivative')} value={rule?.id||item?.p.proposal_id||''} onChange={e=>{
        const a=choices.find(x=>x.p.proposal_id===e.target.value);
        if(a)select(a.g,a.p);else navigate({localChild:e.target.value,mode:'LOCAL',tab:'new',derivative:null,generation:null,proposal:null,pose:null});
      }}><option disabled value="">{t('选择衍生物','Choose derivative')}</option>
      {choices.map(({g,p},i)=><option key={p.proposal_id} value={p.proposal_id}>{readable(derivativeFor(g,p),i,true)}</option>)}
      {local.map((d,i)=><option key={d.id} value={d.id}>{readable(d.child_identity_hash,i,false)}</option>)}</select></label>}
      {rule&&<p>{readable(rule.child_identity_hash,local.indexOf(rule),false)} · {rule.rule}</p>}
      {c&&!invalid&&<Link href={destination('literature',currentContext().study,{version:version.id,source:version.source_id,candidate:c.identity_hash,parent:null,derivative:null,generation:null,proposal:null,pose:null,construct:null,tab:'comparison'})}>{t('母体与参考物比较','Compare parent with references')}</Link>}
      {c&&<small>{selections.some(s=>s.identity_hash===c.identity_hash)?t('已保存的母体选择','Saved parent selection'):t('筛选候选','Screened candidate')} · {choices.length+local.length} {t('个已登记衍生物','registered derivatives')}</small>}
    </div>
    {item&&childHash&&<nav className="actions" aria-label={t('衍生物分析','Derivative analyses')}>{([['admet','ADMET','ADMET'],['literature','参考物比较','Reference comparison'],['constructs','可用结构','Available structures']] as const).map(([view,z,en])=><Link key={view} href={destination(view,currentContext().study,{version:version.id,source:version.source_id,parent:item.g.identity_hash,candidate:null,derivative:childHash,pose:null,construct:null,generation:item.g.id,proposal:item.p.proposal_id,tab:view==='literature'?'comparison':null})}>{t(z,en)}</Link>)}</nav>}
    {invalid?<div role="alert">{t('此选择与当前研究或筛选版本不一致。','This selection is unavailable in the current study or screening version.')} <button onClick={reset}>{t('恢复已登记结果','Restore saved selection')}</button></div>:
    !c?<p>{t('选择合格分子后可查看改构记录或开始本地编辑。','Select a qualified parent to review results or start editing.')}</p>:
    history.error?<p role="alert">{history.error} <button onClick={()=>refresh(n=>n+1)}>{t('重新读取','Reload')}</button></p>:
    !history.data?<p role="status">{t('正在读取登记记录…','Loading registered results…')}</p>:
    <><div className="sc-tabs" aria-label={t('SynCraft 工作区','SynCraft workspace')}>{tabs.filter(([id])=>item||id==='new'||id==='history').map(([id,zh,eng])=><button key={id} aria-pressed={tab===id} onClick={()=>navigate({tab:id})}>{t(zh,eng)}</button>)}</div>
      {tab==='history'?<History rows={rows} t={t} show={select}/>:tab==='new'?<section className="panel sc-generate"><label>{t('优化模式','Optimization mode')}<select aria-label={t('优化模式','Optimization mode')} value={mode} onChange={e=>navigate({mode:e.target.value})}><option value="LOCAL">{t('本地编辑','Local editing')}</option><option value="AI">{t('单次精调（1–3 个）','Single edit (1–3)')}</option><option value="CAMPAIGN">{t('批量多策略改构战役（36–40 候选 · 推荐）','Multi-arm campaign (36–40 proposals)')}</option></select></label>
       {mode==='CAMPAIGN'?<CampaignPanel key={c.identity_hash} parent={c.identity_hash} version={version.id} base={base} t={t}/>:mode==='AI'?<AiEditing key={c.identity_hash} candidate={c} version={version.id} base={base} t={t} onSaved={()=>refresh(n=>n+1)}/>:<Chemistry key={c.identity_hash} view="local-edit" fixedParent={c} {...props}/>}</section>:
       item?<ResultPanel key={item.p.proposal_id} path={base+'/syncraft/generations/'+encodeURIComponent(item.g.id)+'/proposals/'+encodeURIComponent(item.p.proposal_id)} base={base} tab={tab} parent={c} generation={item.g} proposal={item.p} versionId={version.id} admetAvailable={props.admetAvailable} en={en} t={t}/>:<p>{t('暂无已登记的衍生物。','No registered derivative available.')}</p>}</>}
  </div>;
}
