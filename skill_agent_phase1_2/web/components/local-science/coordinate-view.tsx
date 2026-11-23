'use client';
import {useEffect,useRef,useState} from 'react';
import {getFile} from './api-client';
import type {Translate} from './science-types';
type Atom={x:number;y:number;z:number;kind:'protein'|'ligand'|'backbone'};
function coordinates(pdb:string):Atom[] {
  const atoms:Atom[]=[];
  for(const line of pdb.split(/\r?\n/)){
    const record=line.slice(0,6).trim();
    if(record!=='ATOM'&&record!=='HETATM')continue;
    const values=[30,38,46].map(i=>line.slice(i,i+8).trim());
    if(values.some(s=>!/^[-+]?\d+(?:\.\d+)?$/.test(s)))throw Error('Invalid coordinate');
    const [x,y,z]=values.map(Number);
    atoms.push({x,y,z,kind:record==='HETATM'?'ligand':line.slice(12,16).trim()==='CA'?'backbone':'protein'});
    if(atoms.length>50000)throw Error('Coordinate limit');
  }
  if(!atoms.length)throw Error('No atoms');
  const sum=atoms.reduce((p,a)=>[p[0]+a.x,p[1]+a.y,p[2]+a.z],[0,0,0]);
  for(const a of atoms){a.x-=sum[0]/atoms.length;a.y-=sum[1]/atoms.length;a.z-=sum[2]/atoms.length;}
  return atoms;
}
function render(canvas:HTMLCanvasElement,atoms:Atom[],yaw:number,pitch:number){
  const ctx=canvas.getContext('2d');if(!ctx)return;
  const radius=Math.max(1,atoms.reduce((r,a)=>Math.max(r,Math.hypot(a.x,a.y,a.z)),0)),scale=170/radius;
  const u=yaw*Math.PI/180,v=pitch*Math.PI/180,cu=Math.cos(u),su=Math.sin(u),cv=Math.cos(v),sv=Math.sin(v);
  const points=atoms.map(a=>{const x=a.x*cu+a.z*su,z=-a.x*su+a.z*cu;return {kind:a.kind,x:300+scale*x,y:185-scale*(a.y*cv-z*sv),depth:a.y*sv+z*cv};}).sort((a,b)=>a.depth-b.depth);
  ctx.fillStyle='#f5f8f7';ctx.fillRect(0,0,600,370);
  for(const p of points){ctx.beginPath();ctx.fillStyle=p.kind==='ligand'?'#af4319':p.kind==='backbone'?'#174f55':'#a4bcba';ctx.arc(p.x,p.y,p.kind==='ligand'?4:p.kind==='backbone'?2.8:1.65,0,2*Math.PI);ctx.fill();}
}
export function CoordinateView({path,expected,t}:{path:string;expected:string;t:Translate}){
  const [atoms,setAtoms]=useState<Atom[]|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState(false);
  const [yaw,setYaw]=useState(0),[pitch,setPitch]=useState(0);const ref=useRef<HTMLCanvasElement>(null);
  async function load(){
    setBusy(true);setError(false);setAtoms(null);
    try{
      const r=await getFile(path);
      if(!/^[0-9a-f]{64}$/.test(expected)||r.headers.get('X-Content-SHA256')!==expected)throw Error('Hash mismatch');
      const buf=await r.arrayBuffer();if(buf.byteLength>5000000)throw Error('Size limit');
      const sha=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',buf)),v=>v.toString(16).padStart(2,'0')).join('');
      if(sha!==expected)throw Error('Hash mismatch');
      setAtoms(coordinates(new TextDecoder('utf-8',{fatal:true}).decode(buf)));
    }catch{setError(true);}finally{setBusy(false);}
  }
  useEffect(()=>{if(ref.current&&atoms)render(ref.current,atoms,yaw,pitch);},[atoms,yaw,pitch]);
  return <div className="coord"><button type="button" disabled={busy} onClick={()=>void load()}>{t('查看已核验的三维坐标','View verified 3D coordinates')}</button>
    {error&&<p className="error" role="alert">{t('坐标文件读取或校验失败，暂时无法显示。','The coordinate file could not be read or verified.')}</p>}
    {atoms&&<figure><canvas ref={ref} width={600} height={370} style={{width:'100%',maxWidth:600,height:'auto'}} aria-label={t('受体与配体的三维原子坐标','3D receptor and ligand atom coordinates')} data-testid="verified-coordinate-preview" data-yaw={yaw} data-pitch={pitch}/>
    <figcaption>{t('规范 PDB 原子坐标','Registered PDB atom coordinates')} · {atoms.length} {t('个原子','atoms')} · {t('青灰：蛋白；深绿：Cα；橙色：配体','Grey: protein; teal: Cα; orange: ligand')}</figcaption>
    <div className="fields"><label>{t('水平旋转','Horizontal rotation')} ({yaw}°)<input type="range" min="-180" max="180" step="1" value={yaw} onChange={e=>setYaw(Number(e.target.value))}/></label>
    <label>{t('垂直旋转','Vertical rotation')} ({pitch}°)<input type="range" min="-90" max="90" step="1" value={pitch} onChange={e=>setPitch(Number(e.target.value))}/></label></div></figure>}</div>;
}
