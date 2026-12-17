'use client';

import {useCallback,useEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {get} from './api-client';
import {autoIntro,duration,Facts,INTRO_SEEN,LOCKED_ASSIGN_TITLE,Mode,plateNames,VIDEO_ROOT} from './showcase-data';
import script from './showcase-narration.json';
import {ShowcaseAudio,type AudioTrack} from './showcase-audio';
import {drawShowcase,Plates} from './showcase-scene';

declare global {
  interface Window { __ASSIGN_SHOWCASE_SEEK__?:(ms:number)=>number }
}
type Status={audios:Record<'full'|'intro'|'bgm',boolean>;subtitles?:Record<'en'|'zh',boolean>;videos:Record<'full'|'intro'|'poster',boolean>;plates:string[];facts?:Facts};
const sec=(ms:number)=>Math.floor(ms/60000)+':'+String(Math.floor(ms/1000)%60).padStart(2,'0');

async function loadPlates(status:Status,images:Plates){
  images.facts=status.facts;
  const names=plateNames.filter(name=>status.plates.includes(name)&&!images.has(name));
  await Promise.all(names.map(async name=>{
    const image=new Image();
    image.src=VIDEO_ROOT+'/plate/'+name;
    try{await image.decode();images.set(name,image);}catch{/* A missing local plate uses the vector illustration. */}
  }));
}

export function ShowcaseEntry({home,en}:{home:boolean;en:boolean}){
  const [open,setOpen]=useState(false);
  useEffect(()=>{
    if(!home)return;
    try{
      if(autoIntro(location.pathname,location.search,matchMedia('(prefers-reduced-motion: reduce)').matches,
        localStorage.getItem(INTRO_SEEN)))setOpen(true);
    }catch{/* No persistent storage: manual playback only. */}
  },[home]);
  const close=useCallback(()=>{
    try{localStorage.setItem(INTRO_SEEN,'1');}catch{/* Storage may be unavailable. */}
    setOpen(false);
  },[]);
  return <>
    <button type="button" data-testid="open-showcase-theater" className="showcase-open" onClick={()=>setOpen(true)}>
      {en?'▶ Concept film':'▶ 概念片头'}</button>
    {open&&createPortal(<AssignShowcaseTheater en={en} onClose={close}/>,document.body)}
  </>;
}

export function AssignShowcaseTheater({en=true,renderOnly=false,onClose}:{en?:boolean;renderOnly?:boolean;onClose?:()=>void}){
  const [mode,setMode]=useState<Mode>('intro15');
  const [muted,setMuted]=useState(true),[playing,setPlaying]=useState(!renderOnly);
  const [ms,setMs]=useState(0),[status,setStatus]=useState<Status>();
  const [track,setTrack]=useState<AudioTrack>('narrated');
  const [subtitle,setSubtitle]=useState(0);
  const [audio]=useState(()=>new ShowcaseAudio());
  const canvas=useRef<HTMLCanvasElement>(null),dialog=useRef<HTMLDivElement>(null);
  const images=useRef<Plates>(new Map()),at=useRef(0);
  const limit=duration(mode);
  const key=mode==='full75'?'full':'intro';
  const video=useRef<HTMLVideoElement>(null);
  const [failed,setFailed]=useState<Partial<Record<typeof key,boolean>>>({});
  const streaming=!renderOnly&&!!status?.videos[key]&&!failed[key];
  const sync=useCallback((pos:number,force=false)=>{
    const el=video.current;
    if(!el||el.readyState<1)return;
    const drift=pos-el.currentTime*1000;
    if(force||(!el.seeking&&Math.abs(drift)>23)){
      el.playbackRate=1;
      el.currentTime=pos/1000;
    }else if(!el.seeking&&!el.paused){
      // Correct small clock skew continuously. A hard seek discards the decoded GOP.
      const rate=Math.abs(drift)<10?1:1+Math.max(-.08,Math.min(.08,drift/225));
      if(Math.abs(el.playbackRate-rate)>.007)el.playbackRate=rate;
    }
  },[]);
  useEffect(()=>{
    const el=video.current;
    if(!el||!streaming)return;
    let mounted=true;
    const start=()=>{
      sync(at.current,Math.abs(el.currentTime*1000-at.current)>12);
      if(playing)void el.play().catch(error=>{
        if(mounted&&error.name!=='AbortError')setFailed(f=>({...f,[key]:true}));
      });
      else el.pause();
    };
    if(el.readyState>=1)start();
    else el.addEventListener('loadedmetadata',start,{once:true});
    return()=>{mounted=false;el.removeEventListener('loadedmetadata',start);el.pause();};
  },[streaming,key,playing,sync]);
  const paint=useCallback((pos:number)=>{
    const ctx=canvas.current?.getContext('2d',{alpha:false});
    return ctx?drawShowcase(ctx,pos,images.current):0;
  },[]);
  useEffect(()=>{
    let live=true;
    const query=new URLSearchParams(location.search);
    const clip:Mode=query.get('mode')==='full75'?'full75':'intro15';
    if(renderOnly)setMode(clip);
    async function prepare(){
      const info=await get<Status>('/showcase/status').catch(()=>undefined);
      if(!live)return;
      if(info){setStatus(info);if(!renderOnly)audio.configure(info.audios);}
      if(renderOnly){
        if(info&&query.get('plates')==='1'&&clip==='full75')await loadPlates(info,images.current);
        await document.fonts.ready;
        if(!live||!canvas.current)return;
        canvas.current.dataset.plates=String(images.current.size);
        canvas.current.dataset.measured=String(!!images.current.facts);
        window.__ASSIGN_SHOWCASE_SEEK__=value=>paint(Math.max(0,Math.min(duration(clip),value)));
        paint(0);
      }
    }
    void prepare();
    return()=>{live=false;if(renderOnly)delete window.__ASSIGN_SHOWCASE_SEEK__;};
  },[audio,paint,renderOnly]);
  useEffect(()=>{
    if(renderOnly||streaming||mode!=='full75'||!status)return;
    let live=true;
    void loadPlates(status,images.current).then(()=>{if(live)paint(at.current);});
    return()=>{live=false;};
  },[mode,paint,renderOnly,status,streaming]);
  useEffect(()=>{
    if(renderOnly)return;
    const previous=document.activeElement,overflow=document.body.style.overflow;
    const el=dialog.current!;
    document.body.style.overflow='hidden';
    el.focus({preventScroll:true});
    function key(e:KeyboardEvent){
      if(e.key==='Escape'){e.preventDefault();e.stopPropagation();onClose?.();}
      if(e.key==='Tab'){
        const items=el.querySelectorAll<HTMLElement>('button,input,a[href]');
        if(e.shiftKey&&(document.activeElement===items[0]||document.activeElement===el)){
          e.preventDefault();items[items.length-1]?.focus();
        }else if(!e.shiftKey&&document.activeElement===items[items.length-1]){e.preventDefault();items[0]?.focus();}
      }
    }
    function hidden(){if(document.hidden){audio.pause();setPlaying(false);}}
    document.addEventListener('keydown',key,true);document.addEventListener('visibilitychange',hidden);
    return()=>{
      document.removeEventListener('keydown',key,true);document.removeEventListener('visibilitychange',hidden);
      document.body.style.overflow=overflow;audio.close();
      if(previous instanceof HTMLElement)previous.focus({preventScroll:true});
    };
  },[audio,renderOnly,onClose]);
  const clock=useRef(0);
  useEffect(()=>{
    if(renderOnly)return;
    if(!playing){audio.pause();paint(at.current);return;}
    clock.current=performance.now()-at.current;audio.play(at.current,limit);
    let raf=0,last=-100;
    function tick(now:number){
      const native=video.current;
      const fallback=native&&!native.paused&&audio.source==='silent'
        ?(native.ended?limit:native.currentTime*1000):now-clock.current;
      const pos=Math.max(0,Math.min(limit,audio.time(fallback)));
      clock.current=now-pos;
      sync(pos);
      const data=(video.current??canvas.current)?.dataset;
      if(data){
        data.audioSource=audio.source;
        data.audioMs=String(audio.time(pos));
        data.videoMs=String(video.current?video.current.currentTime*1000:pos);
      }
      at.current=pos;paint(pos);
      if(now-last>=32||pos===limit){setMs(Math.round(pos));last=now;}
      if(pos===limit){setPlaying(false);if(mode==='intro15')onClose?.();return;}
      raf=requestAnimationFrame(tick);
    }
    tick(performance.now());
    return()=>{cancelAnimationFrame(raf);audio.pause();};
  },[audio,mode,limit,playing,renderOnly,onClose,paint,sync]);
  function seek(pos:number){
    at.current=pos;clock.current=performance.now()-pos;setMs(pos);
    audio.seek(pos,limit,playing);sync(pos,true);paint(pos);
  }
  function choose(clip:Mode){
    if(clip==='intro15'){
      audio.setTrack('narrated');
      setTrack('narrated');setSubtitle(0);
    }
    if(mode===clip)seek(0);
    else{at.current=0;setMs(0);setMode(clip);}
    setPlaying(true);
  }
  const showText=mode==='full75'&&track==='narrated'&&subtitle!==0;
  const cue=showText&&script.cues.find(c=>ms>=c.start*1000&&ms<c.speechEnd*1000);
  const screen=<>
    {streaming?<video key={key} ref={video} data-testid="showcase-video" className="showcase-video"
      data-audio-track={track} muted playsInline preload="auto"
      poster={status?.videos.poster?VIDEO_ROOT+'/video/poster':undefined}
      src={VIDEO_ROOT+'/video/'+key} onError={()=>setFailed(f=>({...f,[key]:true}))}
      aria-label={en?'ASSIGN research film':'ASSIGN 科研工作流影片'}/>:<canvas width={1920} height={1080} ref={canvas} data-audio-track={track} data-testid="showcase-canvas" aria-label={en?'ASSIGN workflow preview':'ASSIGN 科研工作流概念影片'}/>}
    <span className="showcase-title" data-testid="showcase-title">{LOCKED_ASSIGN_TITLE}</span>
  </>;
  if(renderOnly)return <div className="showcase-render">{screen}</div>;
  return <div ref={dialog} role="dialog" aria-modal="true" aria-label={en?'ASSIGN concept film':'ASSIGN 概念片头'} tabIndex={-1}
    data-testid="showcase-theater" data-mode={mode} data-playing={playing} data-muted={muted} className="showcase-theater">
    <div className="showcase-bar">
      <button data-testid="showcase-intro" aria-pressed={mode==='intro15'} onClick={()=>choose('intro15')}>{en?'15s Concept Opener':'15 秒概念片头'}</button>
      <button data-testid="showcase-full" aria-pressed={mode==='full75'} onClick={()=>choose('full75')}>{en?'75s Full Walkthrough':'75 秒完整介绍大片'}</button>
      <span className="showcase-heading">{LOCKED_ASSIGN_TITLE}</span>
      <button data-testid="showcase-skip" onClick={onClose}>{en?'Enter Workspace · Esc':'跳过进入工作台 · Esc'}</button>
    </div>
    <div className="showcase-picture" data-captions={showText}>
      {screen}
      {showText&&<div className="showcase-caption-lane">
        {cue&&<div data-testid="showcase-subtitle-overlay" className="showcase-captions">
          {subtitle!==3&&<div lang="en-GB">{cue.en}</div>}
          {subtitle!==1&&<div lang="zh-CN">{cue.zh}</div>}
        </div>}
      </div>}
    </div>
    <div className="showcase-bar">
      <button data-testid="showcase-play" onClick={()=>{if(at.current>=limit)seek(0);setPlaying(!playing);}}>{en?(playing?'Ⅱ Pause':'▶ Play'):(playing?'Ⅱ 暂停':'▶ 播放')}</button>
      <span>{sec(ms)} / {sec(limit)}</span>
      <input aria-label={en?'Playback time':'影片进度'} type="range" data-testid="showcase-time" min={0} max={limit} step={1} value={ms} onChange={e=>seek(Number(e.target.value))}/>
      {mode==='full75'&&<>
        <button data-testid="showcase-track" title={en?'Switch audio track':'切换讲解与配乐'} aria-pressed={track==='narrated'} onClick={()=>{
          const next=track==='narrated'?'bgm':'narrated';
          audio.setTrack(next);setTrack(next);
        }}>{en?(track==='narrated'?'British Narration':'Instrumental Score'):(track==='narrated'?'英式讲解':'纯享配乐')}</button>
        <button data-testid="showcase-subtitles" title={en?'Narration subtitles':'讲解字幕'} aria-pressed={showText}
          onClick={()=>setSubtitle(v=>(v+1)%4)}>{en?'Subtitles: ':'字幕: '}{[en?'Off':'关','EN','EN+ZH',en?'ZH':'中文'][subtitle]}</button>
      </>}
      <button data-testid="showcase-sound" onClick={()=>{
        try{audio.setMuted(!muted);audio.seek(at.current,limit,playing);setMuted(!muted);}catch{setMuted(true);}
      }}>{en?(muted?'Sound On':'Mute'):(muted?'开启音效':'静音')}</button>
      {status?.videos[key]&&<a download data-testid="showcase-download" href={VIDEO_ROOT+'/video/'+key+'?download=1'}>{en?'Download 1080p60 MP4':'下载 1080p60 MP4'}</a>}
    </div>
  </div>;
}
