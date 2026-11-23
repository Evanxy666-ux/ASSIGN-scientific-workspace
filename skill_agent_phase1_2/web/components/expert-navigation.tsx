'use client';
import {useEffect,useState} from 'react';
import {useWorkspaceLanguage} from './workspace-language';

const links = [
  ['/constructs/', '蛋白构建体', 'Protein constructs'],
  ['/approvals/', '授权与预算', 'Approvals & budgets'],
  ['/tasks/', '任务与运行', 'Tasks & runs'],
  ['/history/', '冻结历史', 'Frozen history'],
  ['/workflow/', '工作流', 'Workflow'],
];

export function ExpertNavigation() {
  const {language}=useWorkspaceLanguage();
  const [query,setQuery]=useState('');
  useEffect(()=>{
    const read=()=>setQuery(location.search);
    read();
    window.addEventListener('research-state',read);
    window.addEventListener('popstate',read);
    return ()=>{window.removeEventListener('research-state',read);window.removeEventListener('popstate',read);};
  },[]);
  return <nav className="research-system-links" aria-label={language==='en'?'Expert tools':'专家工具'}>
    {links.map(([path,zh,en])=><a key={path} href={path+query}>{language==='en'?en:zh}</a>)}
  </nav>;
}
