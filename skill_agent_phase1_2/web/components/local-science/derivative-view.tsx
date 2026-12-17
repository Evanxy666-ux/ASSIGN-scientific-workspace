'use client';
import {useEffect,useState} from 'react';
import type {ReactNode} from 'react';
import {metric} from './science-types';
import type {Derivative,Translate} from './science-types';

const changes:Record<string,[number,number,string]>={TERMINAL_F_TO_CL:[9,17,'F → Cl'],TERMINAL_CL_TO_F:[17,9,'Cl → F'],ALCOHOL_OH_TO_F:[8,9,'OH → F'],
  TERMINAL_F_TO_BR:[9,35,"F → Br"], TERMINAL_CL_TO_BR:[17,35,"Cl → Br"], TERMINAL_BR_TO_CL:[35,17,"Br → Cl"], TERMINAL_BR_TO_F:[35,9,"Br → F"], TERMINAL_F_TO_OH:[9,8,"F → OH"], TERMINAL_CL_TO_OH:[17,8,"Cl → OH"], AROMATIC_CH_TO_N:[6,7,"Aryl CH → N"]};
const properties=[['Formula','Formula',''],['MW','MW','Da'],['cLogP','cLogP',''],['TPSA','TPSA','Å²'],['HBD','HBD',''],['HBA','HBA','']] as const;
function depiction(svg:string|undefined,index:number){
  if(!svg||svg.length>500000||!Number.isInteger(index)||index<0||/<!DOCTYPE|<!ENTITY/i.test(svg))return null;
  const doc=new DOMParser().parseFromString(svg,'image/svg+xml');
  if(doc.documentElement.localName!=='svg'||doc.querySelector('parsererror,script,foreignObject,use,image,style,animation,animate,animateTransform,set'))return null;
  if(Array.from(doc.querySelectorAll('*')).some(e=>Array.from(e.attributes).some(a=>/^on|href$/i.test(a.name)||/url\s*\(/i.test(a.value))))return null;
  const atom='atom-'+index;
  const paths=Array.from(doc.querySelectorAll('path')).filter(p=>p.classList.contains(atom));
  const bonds=paths.filter(p=>Array.from(p.classList).some(s=>/^bond-\d+$/.test(s)));
  const labels=paths.filter(p=>!bonds.includes(p));
  const neighbors=new Set(bonds.flatMap(p=>Array.from(p.classList).filter(s=>/^atom-\d+$/.test(s)&&s!==atom)));
  const bondIds=new Set(bonds.flatMap(p=>Array.from(p.classList).filter(s=>/^bond-\d+$/.test(s))));
  if(!labels.length||neighbors.size!==1||bondIds.size!==1)return null;
  for(const path of labels){path.setAttribute('fill','#b14612');path.style.setProperty('fill','#b14612');path.style.setProperty('stroke','#b14612');path.style.setProperty('stroke-width','0.6px');}
  for(const path of bonds){path.style.setProperty('stroke','#b14612');path.style.setProperty('stroke-width','3px');}
  return {url:'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(new XMLSerializer().serializeToString(doc)),neighbor:Number([...neighbors][0].slice(5)),bond:[...bondIds][0]};
}
function compare(r:Derivative){
  const change=changes[r.rule],mapping=r.atom_mapping;
  if(r.status!=='PASS'||!change||!Array.isArray(mapping)||r.element_change?.before_atomic_number!==change[0]||
     r.element_change?.after_atomic_number!==change[1]||r.parent?.identity?.identity_hash!==r.parent_identity_hash||
     r.child?.identity?.identity_hash!==r.child_identity_hash)return null;
  const childIndex=mapping.find(p=>p.parent_index===r.atom_index)?.child_index;
  if(childIndex===undefined)return null;
  if(r.parent.highlighted_svg && r.child.highlighted_svg){
    const image=(svg:string)=>({url:'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(svg),bond:undefined});
    return {parent:image(r.parent.highlighted_svg),child:image(r.child.highlighted_svg),childIndex};
  }
  const parent=depiction(r.parent.svg,r.atom_index),child=depiction(r.child.svg,childIndex);
  if(!parent||!child||!mapping.some(p=>p.parent_index===parent.neighbor&&p.child_index===child.neighbor))return null;
  return {parent,child,childIndex};
}
export function DerivativeView({record:r,t,parentAdmet}:{record:Derivative;t:Translate;parentAdmet:ReactNode}){
  const [marked,setMarked]=useState<ReturnType<typeof compare>>(null);
  useEffect(()=>{setMarked(compare(r));},[r]);
  const figures=[{label:t('母体','Parent'),profile:r.parent,mark:marked?.parent,index:r.atom_index,test:'edited-parent-structure'},
                 {label:t('衍生物','Derivative'),profile:r.child,mark:marked?.child,index:marked?.childIndex,test:'edited-child-structure'}];
  return <article className="report" data-testid="derivative-evidence" data-version={r.version_id} data-parent={r.parent_identity_hash} data-child={r.child_identity_hash}>
    <h3>{t('母体与衍生物','Parent and derivative')} · {changes[r.rule]?.[2]??r.rule}</h3>
    <small>{t('确定性结构编辑','Deterministic structure edit')} · {r.method} · {r.origin==='RULE'?t('规则枚举','Rule enumeration'):t('人工选择','Manual selection')}</small>
    <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(min(100%,240px),1fr))',gap:'1rem'}}>
      {figures.map(f=><figure key={f.test} style={{margin:'0.5rem 0'}}><figcaption><strong>{f.label}</strong> · {metric(f.profile?.descriptors?.Formula)}</figcaption>
      {f.profile?.svg&&<img className="mol-image" data-testid={f.test} data-atom-index={f.mark?f.index:undefined} data-bond-index={f.mark?.bond} style={{width:'100%',height:'180px'}}
      src={f.mark?.url??'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(f.profile.svg)} alt={f.label+' · '+(f.mark?t('标注了编辑原子和连接键','mapped edit atom and connecting bond highlighted'):t('二维结构','2D structure'))}/>}
      <small className="mono">{f.profile?.identity?.canonical_isomeric_smiles??'—'}</small></figure>)}
    </div>
    {marked?<p>{t('橙色标注替换原子及其连接键。原子索引从 0 开始。','Orange marks the substituted atom and its connecting bond. Atom indices start at zero.')} {r.atom_index} → {marked.childIndex}</p>:<p>{t('该记录的原子与连接键图示映射尚未核验。','The atom and bond depiction mapping could not be verified for this record.')}</p>}
    {parentAdmet}
    <div className="table-wrap"><table><thead><tr><th>{t('描述符','Descriptor')}</th><th>{t('母体','Parent')}</th><th>{t('衍生物','Derivative')}</th><th>Δ</th></tr></thead>
      <tbody>{properties.map(([key,label,unit])=>{const p=r.parent?.descriptors?.[key],c=r.child?.descriptors?.[key];return <tr key={key}><th scope="row">{label}{unit?' ('+unit+')':''}</th><td>{metric(p)}</td><td>{metric(c)}</td><td>{typeof p==='number'&&typeof c==='number'?metric(c-p):'—'}</td></tr>;})}</tbody></table></div>
    <small>{t('该编辑记录仅提供结构和计算描述符。','This edit records the structure and computed descriptors.')}</small>
  </article>;
}
