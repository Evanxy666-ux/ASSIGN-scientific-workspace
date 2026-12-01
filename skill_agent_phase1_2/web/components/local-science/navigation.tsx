'use client';
import {useEffect,useRef,useState} from 'react';
import type {ReactNode} from 'react';
import {Icon} from '../icons';
import type {Translate} from './science-types';
import {scopeKeys,useSearch} from './research-context';
export {contextEvent} from './research-context';

const routes={
  overview:['研究工作台','Research workspace','dashboard'],
  'research-agent':['研究 Agent','Research Agent','search'],
  cases:['科研案例库','Case library','report'],
  tasks:['任务中心','Task center','workflow'],
  research:['研究管理','Study management','table'],
  workflow:['科研流程','Scientific workflow','workflow'],
  candidates:['候选筛选','Candidate screening','table'],
  nominations:['母体优选','Parent prioritization','molecule'],
  'binding-predictions':['结合预测','Binding prediction','molecule'],
  constructs:['结构与构建体','Structure and construct','molecule'],
  interactions:['结构接触','Structure contacts','molecule'],
  admet:['ADMET','ADMET','table'],
  'target-fishing':['靶点反钓','Target fishing','search'],
  syncraft:['SynCraft 化学编辑','SynCraft editing','molecule'],
  reports:['科研报告','Research reports','report'],
  evidence:['科学证据','Scientific evidence','report'],
  history:['研究历史','Research history','workflow'],
  literature:['文献证据','Literature evidence','search'],
  approvals:['执行授权','Execution authorization','lock'],
  replay:['预测与回放','Predictions and replay','workflow'],
  system:['本地科学工具','Local scientific tools','lock'],
  'historical-record':['历史记录','Historical record','report']
} as const;
export type View=keyof typeof routes;
export function label(view:View,t:Translate){return t(routes[view][0],routes[view][1]);}
export function currentContext(){
  const {search,pathname}=window.location;
  const query=new URLSearchParams(search);
  const ids=['study','research',...scopeKeys];
  const invalid=ids.some(k=>query.has(k)&&(query.getAll(k).length!==1||!query.get(k)?.trim())) ||
    (query.has('study')&&query.has('research')&&query.get('study')!==query.get('research')) ||
    query.has('run')||query.has('task')||(scopeKeys.some(k=>query.has(k))&&!query.get('study')&&!query.get('research'));
  return {study:query.get('study')||query.get('research')||'',source:query.get('source')||'',version:query.get('version')||'',invalid,pathname,tools:query.get('view')==='tools'};
}
export function contextToken(){
  const {pathname,study,source,version,invalid,tools}=currentContext();
  return JSON.stringify([pathname,study,source,version,invalid,tools]);
}

export function scopedDate(value:string|undefined,en:boolean){
  if(!value||!Number.isFinite(Date.parse(value)))return en?'Date unavailable':'时间未登记';
  return new Date(value).toLocaleString(en?'en':'zh-CN');
}
export function destination(view:View,study:string,changes:Record<string,string|null>={}){
  const path=view==='overview'?'/':'/'+view;
  if(!study||view==='cases')return path;
  const query=new URLSearchParams({study});
  if(typeof window!=='undefined'){
    const here=new URLSearchParams(window.location.search);
    if(!currentContext().invalid&&(here.get('study')||here.get('research'))===study){
      const structureKeys=view==='constructs'||view==='interactions'?['comparePose','contactMethod','threshold','publicPose','publicEntry','publicLigand','publicChain']:[];
      for(const key of [...scopeKeys,'generation','proposal',...structureKeys]){const value=here.get(key);if(value)query.set(key,value);}
    }
  }
  for(const [key,val] of Object.entries(changes))if(val)query.set(key,val);else query.delete(key);
  return path+'?'+query.toString();
}
export function Navigation({view,study,studyName,resolvingStudy=false,t,en,onLanguage,onStudies,children}:{view:View;study:string;studyName?:string;resolvingStudy?:boolean;t:Translate;en:boolean;onLanguage:()=>void;onStudies:()=>void;children:ReactNode}){
  useSearch();
  const [open,setOpen]=useState(false);
  const menu=useRef<HTMLButtonElement>(null),drawer=useRef<HTMLElement>(null);
  useEffect(()=>{
    if(!open)return;
    const previous=document.body.style.overflow; document.body.style.overflow='hidden';
    drawer.current?.querySelector<HTMLElement>('.research-close')?.focus();
    function key(e:KeyboardEvent){
      if(e.key==='Escape'){setOpen(false);menu.current?.focus();}
      if(e.key==='Tab'){const links=drawer.current?.querySelectorAll<HTMLElement>('a,button');
        if(!links?.length)return; const first=links[0],last=links[links.length-1];
        if(e.shiftKey&&document.activeElement===first){e.preventDefault();last.focus();}
        else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first.focus();}}
    }
    window.addEventListener('keydown',key);return()=>{document.body.style.overflow=previous;window.removeEventListener('keydown',key);};
  },[open]);
  // Wait for study authorization before exposing links that would otherwise drop its ID on reload.
  const link = (item:View) => resolvingStudy
    ? {role:'link' as const,'aria-disabled':true as const,tabIndex:-1}
    : {href:destination(item,study)};
  const groups:View[][]=[['overview',...(study?['research-agent' as const]:[]),'cases','tasks','research','workflow'],['candidates','nominations'],['constructs','binding-predictions','interactions','admet'],['target-fishing','syncraft'],['reports','evidence'],['history','literature','approvals','replay','system']];
  return <div className="research-shell"><a href="#main" className="skip-link">{t('跳到内容','Skip to content')}</a>
    {open&&<button className="research-scrim" aria-label={t('关闭菜单','Close navigation')} onClick={()=>{setOpen(false);menu.current?.focus();}}/>}
    <aside className={'research-nav '+(open?'is-open':'')} id="research-navigation" ref={drawer}>
      <div className="research-brand"><a {...link('overview')}>ASSIGN<span>Scientific Workspace</span></a><button className="research-close" onClick={()=>{setOpen(false);menu.current?.focus();}} aria-label={t('关闭菜单','Close navigation')}>×</button></div>
      <nav aria-busy={resolvingStudy} aria-label={t('科研导航','Research navigation')}>{groups.map(group=><div className="unified-nav-group" key={group[0]}>{group.map(item=><a key={item} {...link(item)} aria-current={view===item?'page':undefined}><Icon name={routes[item][2]} size={17}/>{label(item,t)}</a>)}</div>)}</nav>
    </aside><div className="research-main"><header className="research-topbar">
      <button className="research-menu" ref={menu} aria-label={t('打开菜单','Open navigation')} aria-controls="research-navigation" aria-expanded={open} onClick={()=>setOpen(true)}>☰</button>
      <span className="context-crumb">{studyName??t('科研工作区','Research')} <span aria-hidden="true">/</span> <b>{label(view,t)}</b></span>
      <div className="context-controls"><button onClick={onStudies}>{t('全部研究','Studies')}</button><a {...link('system')}>{t('工具状态','Local tools')}</a><button onClick={onLanguage} lang={en?'zh-CN':'en'}>{en?'中文':'English'}</button></div>
    </header><main id="main" tabIndex={-1}>{children}</main></div></div>;
}
