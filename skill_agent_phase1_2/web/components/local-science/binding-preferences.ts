'use client';
import {useCallback,useEffect,useSyncExternalStore} from 'react';
import {contextEvent,updateLocation} from './research-context';

function subscribe(change:()=>void){
  window.addEventListener('popstate',change);
  window.addEventListener(contextEvent,change);
  return ()=>{window.removeEventListener('popstate',change);window.removeEventListener(contextEvent,change);};
}

export function useBindingPreference(study:string,key:string,fallback:string):[string,(value:string)=>void]{
  const storageKey='assign/binding-view/'+study+'/'+key;
  const read=useCallback(()=>{
    const query=new URLSearchParams(location.search);
    if((query.get('study')||query.get('research'))!==study)return fallback;
    if(query.has(key))return query.get(key)||fallback;
    try{return sessionStorage.getItem(storageKey)||localStorage.getItem(storageKey)||fallback;}catch{return fallback;}
  },[study,key,storageKey,fallback]);
  const value=useSyncExternalStore(subscribe,read,()=>fallback);
  useEffect(()=>{
    const params=new URLSearchParams(location.search);
    if((params.get('study')||params.get('research'))!==study)return;
    try{
      const remembered=params.get(key)||sessionStorage.getItem(storageKey)||localStorage.getItem(storageKey);
      if(remembered)sessionStorage.setItem(storageKey,remembered);
    }catch{/* Storage can be unavailable in restricted browser profiles. */}
  },[study,key,storageKey,value]);
  const change=useCallback((next:string)=>{
    const url=new URL(location.href);
    if((url.searchParams.get('study')||url.searchParams.get('research'))!==study)return;
    const previous=read();
    if(key==='bpTab'&&!url.searchParams.has(key)&&previous){
      url.searchParams.set(key,previous);
      history.replaceState(history.state,'',url);
    }
    try{
      for(const store of [sessionStorage,localStorage]){
        if(next)store.setItem(storageKey,next);else store.removeItem(storageKey);
      }
    }catch{/* Browser history still carries the selection when storage is unavailable. */}
    updateLocation({[key]:next||null},key!=='bpTab');
    if(!next)window.dispatchEvent(new Event(contextEvent));
  },[study,key,storageKey,read]);
  return [value,change];
}
