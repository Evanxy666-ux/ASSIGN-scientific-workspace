'use client';

import Link from 'next/link';
import {useEffect,useState} from 'react';
import {get,post,explain} from './api-client';
import css from './full-loop.module.css';

type SeedGroup={name:string;protocol:string;role:string;accession:string;construct_id:string;molecule_id:string;
  median_nm:number|null;total:number;n:number;q25:number|null;q75:number|null;binder_median:number|null;
  threshold:number;stereo_pass:number|null;retention_pct:number|null;consensus:number[];contact_n:number;
  seeds:{seed:number;nm:number|null}[];references:{name:string;jaccard:number|null}[]};
const number=(n?:number|null)=>n==null?'—':Number(n.toPrecision(4)).toString();
type Translate=(zh:string,en:string)=>string;

export function SeedConsensus({base,en}:{base:string;en:boolean}){
  const [data,set]=useState<SeedGroup[]>([]);
  const t:Translate=(z,e)=>en?e:z;
  useEffect(()=>{const c=new AbortController();set([]);
    void get<{groups:SeedGroup[]}>(base+'/m3/consensus',c.signal).then(r=>{if(!c.signal.aborted)set(r.groups)}).catch(()=>{});
    return ()=>c.abort()},[base]);
  if(!data.length)return null;
  return <section className={'panel '+css.section} data-testid="seed-consensus">
    <h2>{t('多 Seed 证据与多数接触','Seed distributions and majority contacts')}</h2>
    <p>{t('种子反映模型波动，不代表生物学重复。仅同构建体、协议和冻结 MSA 可比较。','Seeds reflect model variation, not biological replication. Compare matched constructs, protocols and alignments only.')}</p>
    {['PRIMARY_TARGET','OFF_TARGET'].map(role=>{const rows=data.filter(r=>r.role===role);return rows.length>0&&<div key={role}>
      <h3>{role==='PRIMARY_TARGET'?t('主靶点','Primary target'):t('脱靶窗口 · 探索性假设','Off-target windows · exploratory hypotheses')}</h3>
      <div className="table-wrap"><table><thead><tr>{[t('分子','Ligand'),t('范围','Scope'),'Predicted IC50-like (nM)','Q25–Q75','P(binder)',t('立体保真','Stereo'),t('接触共识','Contacts'),t('锚点保留','Retention')].map(s=><th key={s}>{s}</th>)}</tr></thead><tbody>
      {rows.map((r,i)=><tr key={i}><th>{r.name}</th><td>{r.accession} · {r.protocol}</td>
        <td><details><summary>{number(r.median_nm)} · {r.n}/{r.total}</summary>{r.seeds.map(s=><p key={s.seed}>Seed {s.seed} · {number(s.nm)}</p>)}</details></td>
        <td>{number(r.q25)}–{number(r.q75)}</td><td>{number(r.binder_median)}</td>
        <td>{r.stereo_pass==null?'—':r.stereo_pass+'/'+r.total}</td><td><details><summary>≥ {r.threshold}/{r.total} · {r.contact_n?r.consensus.length:'—'}</summary>{r.consensus.join(', ')}
        {r.references.map((ref,j)=><p key={j}>{ref.name} Jaccard {number(ref.jaccard)}</p>)}</details></td><td>{r.retention_pct==null?'—':number(r.retention_pct)+'%'}</td></tr>)}
      </tbody></table></div></div>})}
  </section>
}

type Product={origin?:string;id:string;name:string;arm:string;score?:number;admet?:Record<string,number>;qc:{status:string;qed?:number;sa?:number;pains?:boolean}};
type Campaign={can_recover?:boolean;local_recovery?:string;reason?:string;supplemental?:number;id:string;identity_hash:string;total_slots:number;status:string;done:number;valid:number;items:Product[];
  geometry:number;admet:number;top8:string[];charged_cny:number;held_cny:number;unknown:number;arm_progress:Record<string,number>;stage?:string};
export function CampaignPanel({base,version,parent,t}:{base:string;version:string;parent:string;t:Translate}){
  const path=base+'/syncraft/campaigns';
  const [campaign,setCampaign]=useState<Campaign|null>(null),[error,fail]=useState(''),[busy,setBusy]=useState(false);
  const [arm,filter]=useState(''),[minimum,setMin]=useState(''),[maximum,setMax]=useState('');
  const [clean,onlyClean]=useState(false),[tested,onlyTested]=useState(false);
  const [images,setImages]=useState<Record<string,string>>({});
  const en=t('zh','en')==='en';
  useEffect(()=>{const abort=new AbortController();
    void get<{campaign:Campaign|null}>(path,abort.signal).then(r=>{if(r.campaign?.identity_hash===parent)setCampaign(r.campaign)}).catch(()=>{});
    return ()=>abort.abort()},[path,parent]);
  const cid=campaign?.id,status=campaign?.status;
  useEffect(()=>{if(!cid)return;const c=new AbortController();
    if(status!=='RUNNING'){
      void get<{molecules:{id:string;edit_svg?:string}[]}>(base+'/nominations',c.signal).then(r=>setImages(Object.fromEntries(r.molecules.map(m=>[m.id,m.edit_svg||''])))).catch(()=>{});
      return ()=>c.abort()
    }
    const timer=setInterval(()=>void get<Campaign>(path+'/'+cid,c.signal).then(v=>{if(!c.signal.aborted)setCampaign(v)}).catch(e=>{if(!c.signal.aborted)fail(explain(e,en))}),2500);
    return ()=>{c.abort();clearInterval(timer)}
  },[cid,status,path,base,en]);
  const r=campaign;
  const items=r?.items.filter(p=>(!arm||p.arm===arm)&&(!minimum||(p.qc.qed!=null&&p.qc.qed>=Number(minimum)))&&(!maximum||(p.qc.sa!=null&&p.qc.sa<=Number(maximum)))&&(!clean||p.qc.pains===false)&&(!tested||p.admet));
  return <section data-testid="campaign" className={css.section}>
    <h3>{t('批量改构初筛漏斗与 Top 8 上云优选台','Campaign funnel and cloud shortlist')}</h3>
    <p>{t('使用已登记的主靶点 5 Seed 共识。AI 提案计入 ¥100 账本，随后在本机核对结构并批量计算 ADMET。','Uses the registered five-seed primary consensus. AI proposals count towards the ¥100 ledger. Structure checks and ADMET run locally.')}</p>
    <form onSubmit={e=>{e.preventDefault();const form=new FormData(e.currentTarget);setBusy(true);fail('');
      void post<Campaign>(path,{version_id:version,identity_hash:parent,total_slots:Number(form.get('slots')),objective:form.get('goal')},crypto.randomUUID()).then(setCampaign).catch(e=>fail(explain(e,en))).finally(()=>setBusy(false))}}>
      <label>{t('候选槽位','Proposal slots')}<input type="number" name="slots" min={10} max={50} defaultValue={38} required/></label>
      <label>{t('目标','Objective')}<input name="goal" maxLength={360} required defaultValue={t('保留多数接触锚点，兼顾溶解度与代谢稳定性','Retain consensus anchors and consider solubility and metabolic stability')}/></label>
      <button className="primary" disabled={busy||status==='RUNNING'}>{t('确认计费并开始批量改构','Confirm charges and start campaign')}</button>
    </form>
    {error&&<p role="alert">{error}</p>}
    {r&&<><div className={css.metrics} data-status={r.status}>
      {[t('尝试','Attempts'),t('合法','Valid'),t('唯一新结构','Novel'),'3D / Stereo','ADMET','Top 8'].map((label,i)=><div key={label}><small>{label}</small><strong>{[r.done+'/'+r.total_slots,r.valid,r.items.length,r.geometry,r.admet,r.top8.length][i]}</strong></div>)}
    </div><progress max={r.total_slots} value={r.done}/><p>{r.stage||r.status} · ¥{r.charged_cny.toFixed(4)} · {t('待核账','Unsettled')} {r.unknown} (¥{r.held_cny.toFixed(4)})</p>
    {r.can_recover&&<div className="actions">
      <button type="button" className="primary" disabled={busy} onClick={()=>{
        setBusy(true);fail('');
        void post<Campaign>(path+'/local-recovery',{campaign_id:r.id},crypto.randomUUID())
          .then(setCampaign).catch(e=>fail(explain(e,en))).finally(()=>setBusy(false))
      }}>{t('仅用本地规则补位','Fill rejected slots locally')}</button>
      <span>{t('只补已结算且明确拒绝的槽位。保留原记录，待核账项不重发，不产生模型费用。','Only accounted rejections qualify. Unsettled calls stay on hold. No new model charges.')}</span>
    </div>}
    {r.local_recovery==='FAILED'&&<p role="alert">{t('本地补位未完成，请复核。','Local recovery needs review.')} {r.reason}</p>}
    {!!r.supplemental&&<p>{t('其中本地规则补位','Local rule replacements')} · {r.supplemental} · {t('保留原策略臂记录','Original arm receipts retained')}</p>}
    <div className="actions">{['A · k2','B · k5','C · Explore','D · Simplify'].map(a=><span key={a}>{a} · {Object.entries(r.arm_progress).find(([k])=>k.startsWith('ARM_'+a[0]))?.[1]??0}</span>)}</div>
    <p>{t('本地初筛启发式排序，非实验活性证明。','Local heuristic ranking only. Experimental validation is required.')}</p>
    {r.top8.length===8&&<Link className="primary" href={'/research-agent?study='+encodeURIComponent(base.split('/')[2])+'&shortlist=1'}>{t('带入优选 Top 8 前往第 ②/⑤ 步创建 5-Seed Full D2 云端方案','Draft a five-seed Full D2 plan with the top eight')}</Link>}
    <div className="actions"><select aria-label="Arm" value={arm} onChange={e=>filter(e.target.value)}><option value="">{t('全部策略','All arms')}</option>{Object.keys(r.arm_progress).map(k=><option key={k}>{k}</option>)}</select>
    <input aria-label="QED" type="number" placeholder="QED ≥" step=".05" value={minimum} onChange={e=>setMin(e.target.value)}/>
    <input aria-label="SA" type="number" placeholder="SA ≤" value={maximum} onChange={e=>setMax(e.target.value)}/>
    <label><input type="checkbox" checked={clean} onChange={e=>onlyClean(e.target.checked)}/>PAINS −</label>
    <label><input type="checkbox" checked={tested} onChange={e=>onlyTested(e.target.checked)}/>ADMET ✓</label></div>
    <div className="table-wrap"><table><thead><tr>{['2D',t('衍生物','Product'),'Arm','3D','QED','SA','PAINS','hERG','HIA','Top 8'].map(k=><th key={k}>{k}</th>)}</tr></thead>
    <tbody>{items?.map(p=><tr key={p.id}><td>{images[p.id]&&<img data-research-figure alt={p.name} width="96" height="68" src={'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(images[p.id])}/>}</td>
    <th>{p.name}</th><td>{p.arm.slice(4,5)}{p.origin==='LOCAL_RULE'?' · RULE':''}</td><td>{p.qc.status}</td><td>{number(p.qc.qed)}</td><td>{number(p.qc.sa)}</td>
    <td>{p.qc.pains==null?'—':p.qc.pains?'!':'−'}</td><td>{number(p.admet?.hERG)}</td><td>{number(p.admet?.HIA_Hou)}</td><td>{r.top8.indexOf(p.id)+1||'—'}</td></tr>)}</tbody></table></div></>}
  </section>
}

type Protein={accession:string;count:number;rank:number;gene_symbol?:string;length?:number;advice?:{start:number;end:number;basis:string}};
type Panel={proteins:Protein[];count:number;pockets:number;accession:string;in_top100:boolean;windows:{accession:string;start:number;end:number;groups:SeedGroup[]}[]};
export function FishingPanel({path,t}:{path:string;t:Translate}){
  const [panel,set]=useState<Panel|null>(null),[update,tick]=useState(0),[busy,setBusy]=useState(false),[error,fail]=useState('');
  useEffect(()=>{const c=new AbortController();let timer:ReturnType<typeof setTimeout>;let attempts=0;
    const load=()=>void get<{panel:Panel|null}>(path+'/proteins',c.signal).then(({panel})=>{
      if(c.signal.aborted)return;set(panel);
      if(busy&&panel?.proteins.some(r=>!r.length)){
        if(++attempts<30)timer=setTimeout(load,3500);
        else {setBusy(false);fail(t('部分编号未返回注释，可重试缺失项。','Some annotations are unavailable. Retry missing records.'))}
      }else setBusy(false);
    }).catch(()=>setBusy(false));load();return ()=>{c.abort();clearTimeout(timer)}},[path,update,busy]);
  if(!panel)return null;
  return <section className={css.section} data-testid="fishing-proteins">
    <h3>{t('脱靶选择性复核（切窗 + 3-Seed Full D2）','Off-target window review · 3-seed Full D2')}</h3>
    <strong>{panel.pockets} {t('口袋','pockets')} → {panel.count} {t('唯一蛋白','unique proteins')}</strong>
    <p>{panel.accession} · {t('探索性靶点假设。未进 Top-100 不等于无结合，安全靶点命中不等于确证毒性。','Exploratory target hypotheses. Top-100 absence does not exclude binding. Hits do not establish toxicity.')}</p>
    <button type="button" disabled={busy} onClick={()=>{setBusy(true);fail("");void post(path+'/proteins/annotate',{},crypto.randomUUID()).then(()=>tick(v=>v+1)).catch(e=>{fail(explain(e,false));setBusy(false)})}}>{t('仅用公开编号补全 UniProt 功能域','Annotate from public UniProt identifiers')}</button>
    {error&&<p role="alert">{error}</p>}
    <div className={css.scroll}><table><thead><tr>{['#','UniProt',t('基因','Gene'),'aa',t('口袋','Pockets'),t('连续区间与依据','Window and basis'),'MSA','Predicted IC50-like (nM)'].map(h=><th key={h}>{h}</th>)}</tr></thead>
    <tbody>{panel.proteins.map(p=>{const window=panel.windows.find(w=>w.accession===p.accession);return <tr key={p.accession} data-accession={p.accession}>
    <td>{p.rank}</td><th>{p.accession}</th><td>{p.gene_symbol||'—'}</td><td>{p.length||'—'}</td><td>{p.count}</td>
    <td>{p.advice&&p.length&&p.length>500?p.advice.start+'–'+p.advice.end+' · '+p.advice.basis:'—'}</td>
    <td>{window?.groups.length?t('已冻结','Frozen'):'—'}</td><td>{window?.groups.map(g=>number(g.median_nm)).join(' / ')||'—'}</td></tr>})}</tbody></table></div>
  </section>
}
