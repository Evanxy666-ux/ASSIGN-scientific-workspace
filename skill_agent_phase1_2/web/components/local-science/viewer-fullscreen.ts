'use client';
import {useEffect,useRef,useState} from 'react';

export function useViewerFullscreen(resize?:()=>void){
  const node=useRef<HTMLElement|null>(null),[active,setActive]=useState(false),[fallback,setFallback]=useState(false);
  const update=useRef(resize);update.current=resize;
  useEffect(()=>{
    const fit=()=>requestAnimationFrame(()=>{update.current?.();window.dispatchEvent(new Event('resize'));});
    const changed=()=>{setActive(document.fullscreenElement===node.current||fallback);fit();};
    const key=(e:KeyboardEvent)=>{if(e.key==='Escape'&&fallback){setFallback(false);setActive(false);fit();}};
    changed();document.addEventListener('fullscreenchange',changed);window.addEventListener('keydown',key);
    return ()=>{document.removeEventListener('fullscreenchange',changed);window.removeEventListener('keydown',key);};
  },[fallback]);
  async function toggle(){
    if(fallback){setFallback(false);setActive(false);return;}
    if(document.fullscreenElement===node.current){await document.exitFullscreen();return;}
    if(!node.current)return;
    try{await node.current.requestFullscreen();}catch{setFallback(true);setActive(true);}
  }
  return {node,active,fallback,toggle};
}
