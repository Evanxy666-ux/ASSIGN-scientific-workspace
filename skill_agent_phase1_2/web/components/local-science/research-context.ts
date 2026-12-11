'use client';
import {useEffect,useState,useSyncExternalStore} from 'react';
import {usePathname,useSearchParams} from 'next/navigation';
import {ApiError,get,post} from './api-client';

export const scopeKeys=['source','version','candidate','parent','derivative','reference','construct','pose'] as const;
export type ScopeKey=typeof scopeKeys[number];
export type Scope=Partial<Record<ScopeKey,string>>;
export const contextEvent='assign-study-context';
// Notify the existing study views when the Next router commits a search-only navigation.
export function RouteContextObserver() {
  const pathname=usePathname();
  const search=useSearchParams().toString();
  useEffect(()=>{window.dispatchEvent(new Event(contextEvent));},[pathname,search]);
  return null;
}

function subscribe(change:()=>void){
  window.addEventListener('popstate',change);window.addEventListener(contextEvent,change);
  return ()=>{window.removeEventListener('popstate',change);window.removeEventListener(contextEvent,change);};
}
export function useSearch(){
  return useSyncExternalStore(subscribe,()=>location.search,()=>'');
}
export function updateLocation(values:Record<string,string|null>,replace=false){
  const url=new URL(location.href);
  const previous=new URLSearchParams(url.search);
  for(const [key,value] of Object.entries(values))if(value)url.searchParams.set(key,value);else url.searchParams.delete(key);
  if(url.href===location.href)return;
  if(replace)history.replaceState(history.state,'',url);else history.pushState(null,'',url);
  window.dispatchEvent(new Event(contextEvent));
  const study=url.searchParams.get('study')||url.searchParams.get('research');
  if(!replace&&study&&scopeKeys.some(k=>previous.get(k)!==url.searchParams.get(k)))rememberScope(study,queryScope(url.searchParams));
}
export function queryScope(params:URLSearchParams):Scope {
  return Object.fromEntries(scopeKeys.flatMap(k=>params.get(k)?[[k,params.get(k)!]]:[]));
}
type Checked={research_id:string;selection:Scope;invalid:string[]};
export function useScopedSelection(study:string,base:string,search:string){
  const query=new URLSearchParams(search),scope=queryScope(query),signature=new URLSearchParams(scope).toString();
  const [state,setState]=useState<{key:string;issue:string}>({key:'',issue:''});
  const key=base+'?'+signature;
  useEffect(()=>{
    const ctl=new AbortController(),path=base+'/context'+(signature?'?'+signature:'');
    async function verify(){
      for(let attempt=0;attempt<2;attempt++){
        try{
          const rec=await get<Checked>(path,ctl.signal);
          if(ctl.signal.aborted)return;
          if(rec.research_id!==study || rec.invalid.length){
            setState({key,issue:'INVALID_RESEARCH_CONTEXT'});return;
          }
          if(!signature && Object.values(rec.selection||{}).some(Boolean))updateLocation(rec.selection,true);
          setState({key,issue:''});return;
        }catch(error){
          if(ctl.signal.aborted)return;
          const transient=error instanceof TypeError || error instanceof DOMException && error.name==='AbortError' ||
            error instanceof ApiError && (error.status>=500 || error.status===408 || error.status===429);
          if(attempt===0 && transient)continue;
          setState({key,issue:'CONTEXT_UNAVAILABLE'});return;
        }
      }
    }
    void verify();
    return ()=>ctl.abort();
  },[base,study,signature,key]);
  return {ready:state.key===key,issue:state.key===key?state.issue:''};
}
let pending:Promise<unknown>=Promise.resolve();
export function rememberScope(study:string,selection:Scope){
  const send=()=>post('/researches/'+encodeURIComponent(study)+'/cpu/context',selection,crypto.randomUUID());
  pending=pending.then(send,send).catch(()=>{
    if(new URLSearchParams(location.search).get('study')===study)
      window.dispatchEvent(new CustomEvent('assign-context-write-error',{detail:study}));
  });
}
