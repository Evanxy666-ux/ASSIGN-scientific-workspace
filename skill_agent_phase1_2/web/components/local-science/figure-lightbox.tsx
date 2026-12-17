'use client';
import {useEffect,useRef,useState} from 'react';
import styles from './figure-lightbox.module.css';

type Figure={src:string;title:string};
const selector='main img[src^="data:image/"],main img[data-research-figure],main figure img,main figure svg,main svg[data-research-figure],main [data-figure-gallery] img,article img[data-research-figure]';
function source(node:Element):Figure|null{
  if(node instanceof HTMLImageElement && (node.currentSrc || node.getAttribute('src'))){
    return {src:node.currentSrc || node.src,title:node.alt||node.closest('figure')?.querySelector('figcaption')?.textContent||'Figure'};
  }
  if(node instanceof SVGSVGElement){
    const clone=node.cloneNode(true) as SVGSVGElement;
    clone.setAttribute('xmlns','http://www.w3.org/2000/svg');
    return {src:'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(new XMLSerializer().serializeToString(clone)),
      title:node.getAttribute('aria-label')||node.querySelector('title')?.textContent||'Figure'};
  }
  return null;
}
function save(blob:Blob,name:string){
  const url=URL.createObjectURL(blob),a=document.createElement('a');
  a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
export function FigureLightbox(){
  const [gallery,setGallery]=useState<Figure[]>([]),[index,setIndex]=useState(0),[zoom,setZoom]=useState(1),[error,setError]=useState('');
  const dialog=useRef<HTMLDialogElement>(null),trigger=useRef<HTMLElement|null>(null);
  const fig=gallery[index],[en,setEn]=useState(false),[natural,setNatural]=useState(0);
  const viewport=useRef<HTMLDivElement>(null),drag=useRef<{x:number;y:number;left:number;top:number}|null>(null);
  const clamp=(v:number)=>Math.max(.5,Math.min(3,v));
  const t=(zh:string,english:string)=>en?english:zh;
  const close=()=>{dialog.current?.close();setGallery([]);trigger.current?.focus();};
  useEffect(()=>{
    const triggers=new Map<HTMLElement,HTMLButtonElement>();
    const english=()=>document.documentElement.lang.startsWith('en')||localStorage.getItem('assign-m1-language')==='en';
    const decorate=()=>document.querySelectorAll<HTMLElement>(selector).forEach(el=>{
      if(el.closest('dialog,button,a,[data-no-lightbox]')||el.dataset.figureOpen)return;
      el.dataset.figureOpen='1';el.tabIndex=0;el.setAttribute('role','button');el.style.cursor='zoom-in';
      el.setAttribute('aria-haspopup','dialog');
      const btn=document.createElement('button');btn.type='button';btn.dataset.figureTrigger='1';
      btn.textContent=english()?'Enlarge figure':'放大查看';btn.setAttribute('aria-haspopup','dialog');
      el.after(btn);triggers.set(el,btn);
    });
    decorate();const observer=new MutationObserver(decorate);
    observer.observe(document.body,{childList:true,subtree:true});
    function open(event:MouseEvent|KeyboardEvent){
      if(event instanceof KeyboardEvent && !['Enter',' '].includes(event.key))return;
      if(event.target instanceof Element&&event.target.closest('[data-residue-position]'))return;
      const clicked=event.target instanceof Element?event.target.closest<HTMLElement>('[data-figure-open],[data-figure-trigger]'):null;
      const el=clicked?.dataset.figureTrigger?clicked.previousElementSibling as HTMLElement:clicked;
      if(!el)return;
      event.preventDefault();
      const group=el.closest('[data-figure-gallery]')||el.closest('section,article,main')||document.body;
      const elements=Array.from(group.querySelectorAll('[data-figure-open]'));
      const visible=elements.map(node=>({node,item:source(node)})).filter(entry=>entry.item!==null);
      const at=visible.findIndex(entry=>entry.node===el);
      if(at<0)return;
      setEn(english());setNatural(0);trigger.current=clicked;setGallery(visible.map(entry=>entry.item!));setIndex(at);setZoom(1);setError('');
    }
    document.addEventListener('click',open);document.addEventListener('keydown',open);
    return()=>{observer.disconnect();for(const [el,btn] of triggers){btn.remove();delete el.dataset.figureOpen;}document.removeEventListener('click',open);document.removeEventListener('keydown',open);};
  },[]);
  useEffect(()=>{if(gallery.length&&!dialog.current?.open)dialog.current?.showModal();},[gallery]);
  function page(delta:number){setIndex(i=>(i+delta+gallery.length)%gallery.length);setNatural(0);setZoom(1);setError('');}
  async function download(kind:'svg'|'png'){
    if(!fig)return;
    try{
      if(!fig.src.startsWith('data:image/')&&new URL(fig.src,location.href).origin!==location.origin)throw Error();
      const resp=await fetch(fig.src);if(!resp.ok)throw Error();const blob=await resp.blob();
      const name=(fig.title.replace(/[^\p{L}\p{N}._-]/gu,'_').slice(0,72)||'figure')+'.'+kind;
      if(kind==='svg' && blob.type.startsWith('image/svg+xml')){save(blob,name);return;}
      const img=new Image();img.src=fig.src;await img.decode();
      const canvas=document.createElement('canvas'),ratio=3000/Math.max(img.naturalWidth,img.naturalHeight);
      canvas.width=Math.max(1,Math.round(img.naturalWidth*ratio));canvas.height=Math.max(1,Math.round(img.naturalHeight*ratio));
      const ctx=canvas.getContext('2d');if(!ctx)throw Error();ctx.fillStyle='#fff';ctx.fillRect(0,0,canvas.width,canvas.height);ctx.drawImage(img,0,0,canvas.width,canvas.height);
      if(kind==='svg'){
        const doc='<svg xmlns="http://www.w3.org/2000/svg" width="'+canvas.width+'" height="'+canvas.height+'"><image width="100%" height="100%" href="'+canvas.toDataURL('image/png')+'"/></svg>';
        save(new Blob([doc],{type:'image/svg+xml'}),name);
      }else{const png=await new Promise<Blob|null>(resolve=>canvas.toBlob(resolve,'image/png'));if(!png)throw Error();save(png,name);}
    }catch{setError(t('图件导出失败。','Figure export failed.'));}
  }
  return <dialog ref={dialog} className={styles.lightbox} aria-modal="true" aria-label={t('科研图件查看器','Scientific figure viewer')}
    onCancel={e=>{e.preventDefault();close();}} onClick={e=>{if(e.target===e.currentTarget)close();}}
    onKeyDown={e=>{if(gallery.length>1&&e.key==='ArrowLeft')page(-1);if(gallery.length>1&&e.key==='ArrowRight')page(1);}}>
    {fig&&<div className={styles.inner}><header><strong>{fig.title}</strong><button autoFocus onClick={close}>{t('关闭','Close')} · Esc</button></header>
    <div ref={viewport} className={styles.viewport}
      onWheel={e=>setZoom(v=>clamp(v*(e.deltaY<0?1.1:1/1.1)))}
      onPointerDown={e=>{if(e.button!==0)return;const pane=e.currentTarget;pane.setPointerCapture(e.pointerId);drag.current={x:e.clientX,y:e.clientY,left:pane.scrollLeft,top:pane.scrollTop};}}
      onPointerMove={e=>{if(drag.current){e.currentTarget.scrollLeft=drag.current.left+drag.current.x-e.clientX;e.currentTarget.scrollTop=drag.current.top+drag.current.y-e.clientY;}}}
      onPointerUp={()=>{drag.current=null;}} onPointerCancel={()=>{drag.current=null;}}>
      <img key={fig.src} draggable={false} alt={fig.title} src={fig.src} onLoad={e=>{const width=e.currentTarget.naturalWidth;setNatural(width);setZoom(clamp(Math.min(1,(viewport.current?.clientWidth||width)/width)));}} style={{width:natural?natural*zoom:'100%'}}/></div>
    <footer>
      <button disabled={gallery.length<2} onClick={()=>page(-1)}>{t('上一张','Previous')}</button>
      <span>{index+1} / {gallery.length}</span><button disabled={gallery.length<2} onClick={()=>page(1)}>{t('下一张','Next')}</button>
      <button disabled={zoom<=0.5} onClick={()=>setZoom(v=>clamp(v/1.25))}>{t('缩小','Zoom out')}</button>
      <button onClick={()=>setZoom(1)}>1:1</button><button disabled={zoom>=3} onClick={()=>setZoom(v=>clamp(v*1.25))}>{t('放大','Zoom in')}</button>
      {(fig.src.startsWith('data:image/svg')||/\.svg(?:$|[?#])/i.test(fig.src))&&<button onClick={()=>void download('svg')}>{t('下载 SVG','Download SVG')}</button>}<button onClick={()=>void download('png')}>{t('高清 PNG','High-resolution PNG')}</button>
    </footer>{error&&<p role="alert">{error}</p>}</div>}</dialog>;
}
