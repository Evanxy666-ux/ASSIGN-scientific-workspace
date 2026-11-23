'use client';
import {useEffect,useRef,useState} from 'react';
import {usePathname} from 'next/navigation';
import {navigationGroups,views} from '@/lib/research-views';
import type {LabelKey} from '@/lib/workspace-language';
import {useWorkspaceLanguage} from '@/components/workspace-language';
import {scientificHref,taskUrl} from '@/lib/task-navigation';
import {StudyContext} from './study-context';
import {Icon} from './icons';

const groupIcons: Record<string,string> = {
  workspace:'dashboard',screening:'table',molecular:'molecule',fishing:'search',
  syncraft:'workflow',reports:'report',expert:'lock',
};

export function ResearchShell({children}:{children:React.ReactNode}){
  const path=usePathname();
  const {language,setLanguage,t}=useWorkspaceLanguage();
  const [open,setOpen]=useState(false);
  const [query,setQuery]=useState('');
  const close=useRef<HTMLButtonElement>(null);
  const menu=useRef<HTMLButtonElement>(null);
  const drawer=useRef<HTMLElement>(null);
  useEffect(()=>{
    const update=()=>setQuery(location.search);
    update();
    window.addEventListener('popstate',update);
    window.addEventListener('research-state',update);
    return()=>{window.removeEventListener('popstate',update);window.removeEventListener('research-state',update);};
  },[]);
  function closeMenu(){setOpen(false);menu.current?.focus();}
  useEffect(()=>{
    if(!open)return;
    close.current?.focus();
    const previous=document.body.style.overflow;
    document.body.style.overflow='hidden';
    function key(e:KeyboardEvent){
      if(e.key==='Escape')closeMenu();
      if(e.key!=='Tab')return;
      const items=drawer.current?.querySelectorAll<HTMLElement>('a,button');
      if(!items?.length)return;
      const first=items[0],last=items[items.length-1];
      if(e.shiftKey&&document.activeElement===first){e.preventDefault();last.focus();}
      else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first.focus();}
    }
    window.addEventListener('keydown',key);
    return()=>{document.body.style.overflow=previous;window.removeEventListener('keydown',key);};
  },[open]);
  const current=views.find(v=>v.path==='/'?path==='/':path.startsWith(v.path.replace(/\/$/,'')));
  const isTasks=path==='/tasks'||path==='/tasks/'||path.startsWith('/research/')||path.startsWith('/runs/');
  const group=isTasks?undefined:navigationGroups.find(g=>current?g.routes.includes(current.key):g.key==='expert');
  const selected=new URLSearchParams(query).get('research')||'';
  const centerLabel=language==='en'?'Task center':'任务中心';
  function destination(key:string){
    const group=navigationGroups.find(g=>g.key===key)!;
    const route=group.routes[0];
    const pathname=route?views.find(v=>v.key===route)!.path:'/system/';
    return scientificHref(pathname,query,isTasks);
  }
  return <div className="research-shell">
    <a href="#main" className="skip-link">{t('skip')}</a>
    {open&&<button className="research-scrim" aria-label={t('close')} onClick={closeMenu}/>}
    <aside ref={drawer} id="research-navigation" className={'research-nav '+(open?'is-open':'')} aria-label={t('nav')}>
      <div className="research-brand"><a href={scientificHref('/',query,isTasks)}>ASSIGN</a>
        <button ref={close} className="research-close" onClick={closeMenu} aria-label={t('close')}>×</button></div>
      <nav>{navigationGroups.map(g=><div key={g.key}>
        {g.key==='workspace'&&<a href={taskUrl(selected)} aria-current={isTasks?'page':undefined} onClick={()=>setOpen(false)}><Icon name="workflow" size={18}/>{centerLabel}</a>}
        <a href={destination(g.key)} aria-current={group?.key===g.key?'page':undefined} onClick={()=>setOpen(false)}><Icon name={groupIcons[g.key]} size={18}/>{t(g.key as LabelKey)}</a>
        {group?.key===g.key&&g.routes.length>1&&<div className="research-subnav">{g.routes.slice(1).map(key=>{
          const v=views.find(v=>v.key===key)!;
          return <a key={key} href={scientificHref(v.path,query,isTasks)} aria-current={current?.key===key?'page':undefined}>{t(key)}</a>;
        })}</div>}
      </div>)}</nav>
      <div className="research-expert"><p>{t('predictionLimit')}</p></div>
    </aside>
    <div className="research-main"><header className="research-topbar">
      <button ref={menu} aria-controls="research-navigation" aria-expanded={open} aria-label={t('menu')} className="research-menu" onClick={()=>setOpen(true)}>☰</button>
      <span>{t('research')} / <b>{isTasks?centerLabel:t(current?.key??'expert')}</b></span>
      <label className="workspace-language"><span>{t('language')}</span><select value={language} onChange={e=>setLanguage(e.target.value==='en'?'en':'zh-CN')}>
        <option value="zh-CN" lang="zh-CN">中文</option><option value="en" lang="en">English</option></select></label>
    </header><main id="main" tabIndex={-1}>{!isTasks&&group?.key!=='expert'&&<StudyContext research={selected}/>} {children}</main><footer>ASSIGN · {t('foot')}</footer></div>
  </div>;
}

