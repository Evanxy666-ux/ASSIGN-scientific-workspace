'use client';
import {createContext,useContext,useEffect,useState} from 'react';
import {availableLanguage,label,languageKey,type LabelKey,type Language} from '@/lib/workspace-language';

const LocaleContext=createContext<{language:Language;setLanguage:(language:Language)=>void}>({language:'zh-CN',setLanguage:()=>{}});
export function WorkspaceLanguage({children}:{children:React.ReactNode}){
  const [language,changeLanguage]=useState<Language>('zh-CN');
  useEffect(()=>{
    let saved:Language|null=null;
    try{saved=availableLanguage(window.localStorage.getItem(languageKey));}catch{}
    const requested=availableLanguage(new URLSearchParams(location.search).get('lang'));
    const initial=requested??saved??'zh-CN';
    changeLanguage(initial);
    document.documentElement.lang=initial;
    if(requested){try{localStorage.setItem(languageKey,requested);}catch{}}
    function external(event:StorageEvent){
      if(event.key===languageKey){const next=availableLanguage(event.newValue)??'zh-CN';changeLanguage(next);document.documentElement.lang=next;}
    }
    window.addEventListener('storage',external);
    return()=>window.removeEventListener('storage',external);
  },[]);
  function setLanguage(next:Language){
    changeLanguage(next);
    document.documentElement.lang=next;
    try{localStorage.setItem(languageKey,next);}catch{}
    const url=new URL(location.href);
    url.searchParams.set('lang',next);
    history.replaceState(history.state,'',url);
    window.dispatchEvent(new Event('research-state'));
  }
  return <LocaleContext.Provider value={{language,setLanguage}}>{children}</LocaleContext.Provider>;
}
export function useWorkspaceLanguage(){
  const context=useContext(LocaleContext);
  return {...context,t:(key:LabelKey)=>label(context.language,key)};
}
