'use client';
import {useEffect,useRef,useState} from 'react';
import {enterNativeFullscreen} from '../../lib/native-fullscreen';

export function useViewerFullscreen(resize?:()=>void){
  const node=useRef<HTMLElement|null>(null);
  const [active,setActive]=useState(false),[fallback,setFallback]=useState(false);
  const wanted=useRef(false),native=useRef(false),request=useRef(0);
  const update=useRef(resize);
  update.current=resize;
  useEffect(()=>{
    const changed=()=>{
      if(node.current && document.fullscreenElement===node.current){
        if(!wanted.current){void document.exitFullscreen().catch(()=>{});return;}
        native.current=true;
        setFallback(false);setActive(true);
      }else if(native.current){
        native.current=false;wanted.current=false;
        setActive(false);setFallback(false);
      }
    };
    const key=(e:KeyboardEvent)=>{
      if(e.key==='Escape' && wanted.current){
        wanted.current=false;request.current++;setFallback(false);setActive(false);
        if(node.current && document.fullscreenElement===node.current)void document.exitFullscreen().catch(()=>{});
      }
    };
    document.addEventListener('fullscreenchange',changed);window.addEventListener('keydown',key);
    return ()=>{request.current++;wanted.current=false;document.removeEventListener('fullscreenchange',changed);window.removeEventListener('keydown',key);};
  },[]);
  useEffect(()=>{
    const frame=requestAnimationFrame(()=>{update.current?.();window.dispatchEvent(new Event('resize'));});
    return ()=>cancelAnimationFrame(frame);
  },[active,fallback]);
  useEffect(()=>{
    const target=node.current;
    if(!fallback || !target)return;
    const viewport=window.visualViewport;
    const fit=()=>{
      target.style.setProperty('--immersive-width', (viewport?.width ?? document.documentElement.clientWidth)+'px');
      target.style.setProperty('--immersive-height', (viewport?.height ?? document.documentElement.clientHeight)+'px');
      update.current?.();
    };
    fit();
    viewport?.addEventListener('resize',fit);
    window.addEventListener('resize',fit);
    return ()=>{
      viewport?.removeEventListener('resize',fit);
      window.removeEventListener('resize',fit);
      target.style.removeProperty('--immersive-width');
      target.style.removeProperty('--immersive-height');
    };
  },[fallback]);
  async function toggle(){
    const target=node.current;
    if(!target)return;
    const id=++request.current;
    if(wanted.current || document.fullscreenElement===target){
      wanted.current=false;setFallback(false);setActive(false);
      if(document.fullscreenElement===target)await document.exitFullscreen().catch(()=>{});
      return;
    }
    wanted.current=true;
    const entered=await enterNativeFullscreen(target,document);
    if(request.current!==id || node.current!==target)return;
    native.current=entered && document.fullscreenElement===target;
    setFallback(!native.current);setActive(true);
  }
  return {node,active,fallback,toggle};
}
