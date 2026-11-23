'use client';
import {useMemo} from 'react';
import type {Derivative,Translate} from './science-types';
import {metric} from './science-types';

function atomImage(svg:string|undefined,index:number|undefined){
  if(!svg||index===undefined||!Number.isInteger(index)||index<0||svg.length>500000||/<!DOCTYPE|<!ENTITY/i.test(svg))return null;
  const parser=new DOMParser();
  const doc=parser.parseFromString(svg,'image/svg+xml');
  if(doc.documentElement.localName!=='svg'||doc.querySelector('parsererror,script,foreignObject,use,image,style,animation,animate,animateTransform,set'))return null;
  const nodes=Array.from(doc.querySelectorAll('*'));
  if(nodes.some(e=>Array.from(e.attributes).some(a=>/^on|href$/i.test(a.name)||/url\s*\(/i.test(a.value))))return null;
  const paths=Array.from(doc.querySelectorAll('path')).filter(p=>p.getAttribute('class')?.split(/\s+/).includes('atom-'+index)&&!p.getAttribute('class')?.split(/\s+/).some(c=>c.startsWith('bond-')));
  if(!paths.length)return null;
  for(const p of paths){p.setAttribute('fill','#b14612');p.setAttribute('stroke','#b14612');p.setAttribute('stroke-width','0.8');p.removeAttribute('style');}
  return 'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(new XMLSerializer().serializeToString(doc));
}
export function DerivativeView({record:r,t}:{record:Derivative;t:Translate}){
  const from=r.atom_index, to=r.atom_mapping?.find(pair=>pair.parent_index===from)?.child_index;
  const image=useMemo(()=>typeof DOMParser==='undefined'?null:atomImage(r.child?.svg,to),[r.child?.svg,to]);
  const label=r.rule==='ALCOHOL_OH_TO_F'?'OH → F':r.rule==='TERMINAL_F_TO_CL'?'F → Cl':r.rule==='TERMINAL_CL_TO_F'?'Cl → F':r.rule;
  return <article className="report" data-testid="derivative-evidence"><strong>{t('登记的衍生物','Registered derivative')} · {label}</strong>
    <p className="mono">{r.child?.identity?.canonical_isomeric_smiles||r.child_identity_hash}</p>
    {to!==undefined&&<p>{t('编辑原子索引（从 0 开始）','Edited atom indices (zero-based)')} · {t('母体','Parent')} {from} → {t('子代','Child')} {to}</p>}
    {image&&<figure><img className="mol-image" data-testid="edited-child-structure" data-atom-index={to} src={image} alt={t('子代二维结构，橙色标注编辑原子','Child 2D structure, edited atom highlighted in orange')+' '+to}/><figcaption>{t('橙色：完成编辑的子代原子','Orange: edited child atom')} {to}</figcaption></figure>}
    <p>{t('子代分子量','Child molecular weight')} · {metric(r.child?.descriptors?.MW)} Da　cLogP · {metric(r.child?.descriptors?.cLogP)}</p>
  </article>;
}
