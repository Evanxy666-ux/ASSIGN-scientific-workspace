'use client';
import {useEffect,useState} from 'react';
import {ApiError,get} from './api-client';
type Remote<T>={path:string;data?:T;error?:string};
export function useRecord<T>(path:string,revision:number){
  const [row,setRow]=useState<Remote<T>>({path:''});
  useEffect(()=>{
    let active=true;
    if(path)get<T>(path).then(data=>{if(active)setRow({path,data});}).catch(err=>{if(active)setRow({path,error:err instanceof ApiError?err.code:'LOCAL_SERVICE_UNAVAILABLE'});});
    return ()=>{active=false;};
  },[path,revision]);
  return row.path===path?row:{path};
}
