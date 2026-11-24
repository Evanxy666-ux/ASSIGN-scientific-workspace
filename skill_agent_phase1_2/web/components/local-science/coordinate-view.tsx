'use client';
import {useEffect,useRef,useState} from 'react';
import {getFile} from './api-client';
import type {Translate} from './science-types';

export type ResidueSite={chain:string;auth_seq_id:number;insertion_code:string};
const residueKey=(chain:string,pos:number,code:string)=>JSON.stringify([chain,pos,code]);
export type ContactLine={ligand_serial:number; protein_serial:number; canonical_position:number};
type Atom={serial:number;x:number;y:number;z:number;name:string;element:string;residue:number;chain:string;insertion:string;ligand:boolean};
type Model={atoms:Atom[];bonds:[number,number][];trace:[number,number][]};
const emptyContacts:ContactLine[]=[];
const emptyResidues:number[]=[];

function parsePdb(pdb:string):Model{
  const atoms:Atom[]=[], bonds:[number,number][]=[], trace:[number,number][]=[];
  const ids=new Set<number>(), bondKeys=new Set<string>();
  let lastCa:Atom|undefined;
  for(const line of pdb.split(/\r?\n/)){
    const record=line.slice(0,6).trim();
    if(record==='TER'){lastCa=undefined;continue;}
    if(record==='CONECT'){
      const fields=line.slice(6).match(/.{1,5}/g)?.map(n=>Number(n.trim()))||[];
      for(const other of fields.slice(1)){
        const from=fields[0], key=[Math.min(from,other),Math.max(from,other)].join('-');
        if(from&&other&&from!==other&&!bondKeys.has(key)){bonds.push([from,other]);bondKeys.add(key);}
      }
      continue;
    }
    if(record!=='ATOM'&&record!=='HETATM')continue;
    const coords=[30,38,46].map(i=>line.slice(i,i+8).trim());
    if(coords.some(n=>!/^[-+]?\d+(?:\.\d+)?$/.test(n)))throw Error('Invalid coordinate');
    const [x,y,z]=coords.map(Number),serial=Number(line.slice(6,11));
    if(!Number.isInteger(serial)||!serial||ids.has(serial)||atoms.length>=50000)throw Error('Invalid atom');
    const a={serial,x,y,z,name:line.slice(12,16).trim(),element:line.slice(76,78).trim().toUpperCase(),
      residue:Number(line.slice(22,26)),chain:line[21],insertion:line[26].trim(),ligand:record==='HETATM'};
    ids.add(serial);atoms.push(a);
    if(!a.ligand&&a.name==='CA'){
      if(lastCa&&a.chain===lastCa.chain&&a.residue===lastCa.residue+1&&Math.hypot(a.x-lastCa.x,a.y-lastCa.y,a.z-lastCa.z)<4.6)
        trace.push([lastCa.serial,a.serial]);
      lastCa=a;
    }
  }
  if(!atoms.length||bonds.some(([a,b])=>!ids.has(a)||!ids.has(b)))throw Error('Invalid model');
  return {atoms,bonds,trace};
}

type Display={protein:boolean;ligand:boolean;contacts:boolean;zoom:number;focus:boolean};
const defaultDisplay:Display={protein:true,ligand:true,contacts:true,zoom:1,focus:false};
function draw(canvas:HTMLCanvasElement,model:Model,yaw:number,pitch:number,view:Display,links:ContactLine[],residues:number[],active:number|null,sites?:ResidueSite[],selected?:ResidueSite){
  const context=canvas.getContext('2d');if(!context)return;
  const ctx:CanvasRenderingContext2D=context;
  const {atoms}=model,ligand=atoms.filter(a=>a.ligand);
  const focused=selected?atoms.filter(a=>!a.ligand&&a.chain===selected.chain&&a.residue===selected.auth_seq_id&&a.insertion===selected.insertion_code):[];
  const centerAtoms=focused.length?focused:view.focus&&ligand.length?ligand:atoms;
  const center=centerAtoms.reduce((p,a)=>[p[0]+a.x,p[1]+a.y,p[2]+a.z],[0,0,0]).map(v=>v/centerAtoms.length);
  const radius=Math.max(4,...centerAtoms.map(a=>Math.hypot(a.x-center[0],a.y-center[1],a.z-center[2])));
  const scale=(view.focus||focused.length?152:181)*view.zoom/(focused.length?Math.max(10,radius):radius);
  const u=yaw*Math.PI/180,v=pitch*Math.PI/180,cu=Math.cos(u),su=Math.sin(u),cv=Math.cos(v),sv=Math.sin(v);
  const points=atoms.map(a=>{
    const x=a.x-center[0],y=a.y-center[1],z=a.z-center[2],rotZ=-x*su+z*cu;
    return {...a,sx:360+scale*(x*cu+z*su),sy:210-scale*(y*cv-rotZ*sv),depth:y*sv+rotZ*cv};
  }).sort((a,b)=>a.depth-b.depth);
  const index=new Map(points.map(p=>[p.serial,p]));
  ctx.fillStyle='#f1f7f6';ctx.fillRect(0,0,720,420);ctx.lineCap='round';
  function segment(from:number,to:number,color:string,width:number){
    const a=index.get(from),b=index.get(to);if(!a||!b)return;
    ctx.strokeStyle=color;ctx.lineWidth=width;ctx.beginPath();ctx.moveTo(a.sx,a.sy);ctx.lineTo(b.sx,b.sy);ctx.stroke();
  }
  function dot(x:number,y:number,r:number,color:string){
    ctx.fillStyle=color;ctx.beginPath();ctx.arc(x,y,r,0,2*Math.PI);ctx.fill();
  }
  if(view.protein){
    for(const p of points)if(!p.ligand)dot(p.sx,p.sy,p.name==='CA'?1.8:0.8,p.name==='CA'?'#3c676c':'#b8cece');
    for(const [a,b] of model.trace)segment(a,b,'#4c7d80',2.3);
    if(view.contacts){
      const marked=new Set(residues);
      const markedSites=new Set(sites?.map(r=>residueKey(r.chain,r.auth_seq_id,r.insertion_code)));
      for(const p of points)if(!p.ligand&&p.name==='CA'&&(sites?markedSites.has(residueKey(p.chain,p.residue,p.insertion)):marked.has(p.residue)))dot(p.sx,p.sy,4.5,'#13668f');
    }
  }
  if(view.ligand){
    for(const [a,b] of model.bonds)if(index.get(a)?.ligand&&index.get(b)?.ligand)segment(a,b,'#775634',2.2);
    const colors:Record<string,string>={C:'#bd6025',O:'#c73b46',N:'#395eaa',S:'#b88c0a',CL:'#388758'};
    for(const p of points)if(p.ligand)dot(p.sx,p.sy,3.6,colors[p.element]||'#735544');
  }
  if(view.contacts&&view.protein&&view.ligand){
    for(const l of links){
      const selected=active===null||active===l.canonical_position;
      if(!selected)continue;
      const p=index.get(l.protein_serial);if(!p)continue;
      ctx.setLineDash([4,3]);segment(l.protein_serial,l.ligand_serial,'#7848ac',2);ctx.setLineDash([]);
      dot(p.sx,p.sy,3.1,'#13668f');
    }
  }
}

export function CoordinateView({path,expected,t,links=emptyContacts,residues=emptyResidues,active=null,auto=false,sites,selected}:{
  path:string;expected:string;t:Translate;links?:ContactLine[];residues?:number[];active?:number|null;auto?:boolean;sites?:ResidueSite[];selected?:ResidueSite}){
  const [requested,setRequested]=useState(auto),[revision,setRevision]=useState(0);
  const [model,setModel]=useState<Model|null>(null),[error,setError]=useState(false);
  const [yaw,setYaw]=useState(0),[pitch,setPitch]=useState(0),[view,setView]=useState<Display>(defaultDisplay);
  const canvas=useRef<HTMLCanvasElement>(null),drag=useRef<{x:number;y:number;yaw:number;pitch:number}|null>(null);
  useEffect(()=>{
    let current=true;
    setModel(null);setError(false);
    if(requested)void (async()=>{
      try{
        const r=await getFile(path);
        if(!/^[0-9a-f]{64}$/.test(expected)||r.headers.get('X-Content-SHA256')!==expected)throw Error('Digest mismatch');
        const buf=await r.arrayBuffer();if(buf.byteLength>5000000)throw Error('Size limit');
        const hash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',buf)),v=>v.toString(16).padStart(2,'0')).join('');
        if(hash!==expected)throw Error('Digest mismatch');
        const data=parsePdb(new TextDecoder('utf-8',{fatal:true}).decode(buf));
        if(current)setModel(data);
      }catch{if(current)setError(true);}
    })();
    return ()=>{current=false;};
  },[requested,revision,path,expected]);
  useEffect(()=>{if(canvas.current&&model)draw(canvas.current,model,yaw,pitch,view,links,residues,active,sites,selected);},[model,yaw,pitch,view,links,residues,active,sites,selected]);
  return <div className="coord">
    {(!requested||error)&&<button type="button" onClick={()=>{setRequested(true);setRevision(n=>n+1);}}>{t('查看已核验的三维坐标','View verified 3D coordinates')}</button>}
    {requested&&!model&&!error&&<p role="status">{t('正在核验结构坐标…','Verifying coordinates…')}</p>}
    {error&&<p className="error" role="alert">{t('坐标文件读取或校验失败。','The coordinate file could not be read or verified.')}</p>}
    {model&&<figure style={{margin:'12px 0'}}>
      <canvas ref={canvas} width={720} height={420} data-testid="verified-coordinate-preview" data-yaw={yaw} data-pitch={pitch}
        aria-label={t('可旋转的蛋白与配体原子坐标。下方滑块可用键盘操作。','Rotatable protein and ligand coordinates. Use the sliders for keyboard control.')}
        style={{width:'100%',maxWidth:850,height:'auto',touchAction:'none',cursor:'grab',borderRadius:10}}
        onPointerDown={e=>{e.currentTarget.setPointerCapture(e.pointerId);drag.current={x:e.clientX,y:e.clientY,yaw,pitch};}}
        onPointerMove={e=>{const p=drag.current;if(p){setYaw(Math.round(((p.yaw+(e.clientX-p.x)*.6+540)%360+360)%360-180));setPitch(Math.max(-90,Math.min(90,Math.round(p.pitch+(e.clientY-p.y)*.5))));}}}
        onPointerUp={()=>{drag.current=null;}} onLostPointerCapture={()=>{drag.current=null;}}/>
      <figcaption>{model.atoms.length} {t('个原子 · 青色为蛋白 Cα 轨迹，配体按元素着色。','atoms · Teal shows the protein Cα trace. Ligand atoms are colored by element.')}{links.length>0&&t(' 紫色虚线为 PLIP 记录的原子对。',' Purple dashes connect PLIP atom pairs.')}</figcaption>
      <div className="inline">{(['protein','ligand','contacts','focus'] as const).map((key,i)=>
        <label key={key} style={{display:'inline-flex',alignItems:'center',gap:5}}><input style={{width:'auto'}} type="checkbox" checked={view[key]} onChange={e=>setView({...view,[key]:e.target.checked})}/>
          {[t('蛋白','Protein'),t('配体','Ligand'),t('接触','Contacts'),t('聚焦配体','Focus on ligand')][i]}</label>)}</div>
      <div className="fields"><label>{t('水平旋转','Horizontal rotation')} ({yaw}°)<input type="range" min="-180" max="180" step="1" value={yaw} onChange={e=>setYaw(Number(e.target.value))}/></label>
        <label>{t('垂直旋转','Vertical rotation')} ({pitch}°)<input type="range" min="-90" max="90" step="1" value={pitch} onChange={e=>setPitch(Number(e.target.value))}/></label>
        <label>{t('缩放','Zoom')} ({view.zoom.toFixed(1)}×)<input type="range" min=".5" max="3" step=".1" value={view.zoom} onChange={e=>setView({...view,zoom:Number(e.target.value)})}/></label></div>
      <button type="button" className="quiet" onClick={()=>{setYaw(0);setPitch(0);setView(defaultDisplay);}}>{t('重置视角','Reset view')}</button>
    </figure>}
  </div>;
}
