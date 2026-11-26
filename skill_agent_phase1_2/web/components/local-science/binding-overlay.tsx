'use client';
import {useEffect,useRef,useState} from 'react';
import type {Translate} from './science-types';
import {metric} from './science-types';
import {get,getFile,post} from './api-client';
import {CoordinateView,digestHex,downloadFile,downloadJson} from './coordinate-view';
import type {OverlayRuntime,OverlayVisibility} from './mol-runtime';
import molstar from 'molstar/package.json';

type Pose={id:string;label:string;role:string;format:string;seed:number|null;scope_sha256:string;source_sha256:string;
  model:number;ligand:{chain:string;resname:string;auth_seq_id:number;insertion_code:string};construct_id:string|null};
type Fit={rmsd_angstrom:number|null;fit_count:number;coverage:number};
type Pair={left:string;right:string;centroid_distance_angstrom:number;mapped_rmsd_angstrom:number|null;occupancy:Record<string,{value:number|null;status:string}>};
type Frame={domain_equivalence?:{frame_id:string;new_fits:number};id:string;mode:'GLOBAL'|'POCKET';anchor_id:string;inputs:Record<string,Pose>;common_ca_count:number;fit_sets_differ:boolean;
  common_framespace_status:string;fit_summary:Record<string,Fit>;coordinates:Record<string,string>;metrics_sha256:string;spatial_metrics:Pair[]};
type Details={members:Record<string,{display_sites:[string,number,string,number][]}>;common_ca_positions:number[]};
type Props={base:string;study:string;t:Translate;en:boolean;registryRevision:number};
const errorText=(e:unknown)=>e instanceof Error?e.message:'Operation failed';
async function verified(path:string,hash:string){
  const response=await getFile(path),data=await response.arrayBuffer();
  if(data.byteLength>16*1024**2||response.headers.get('X-Content-SHA256')!==hash||await digestHex(data)!==hash)throw Error('Scientific artifact digest mismatch');
  return new TextDecoder('utf-8',{fatal:true}).decode(data);
}
const color=(p:Pose,order:number)=>p.role==='PARENT'?0x236a88:p.role.includes('REFERENCE')?0xc78526:[0x729642,0x945685,0x3a8490,0x8b6952][order%4];

function Viewer({root,frame,t}:{root:string;frame:Frame;t:Translate}){
  const ids=Object.keys(frame.coordinates);
  const initial=()=>Object.fromEntries(ids.map(k=>[k,{protein:k===frame.anchor_id,ligand:true,surface:false}]));
  const [visibility,mark]=useState<Record<string,OverlayVisibility>>(initial);
  const [run,setRun]=useState<OverlayRuntime|null>(null),[error,setError]=useState(''),[view,setView]=useState<'whole'|'pocket'>('whole');
  const [active,select]=useState(''),[sites,setSites]=useState<number[]>([]),[busy,setBusy]=useState(false);
  const [manifest,setManifest]=useState<Record<string,unknown>|null>(null);
  const canvas=useRef<HTMLCanvasElement>(null),host=useRef<HTMLDivElement>(null),current=useRef<OverlayRuntime|null>(null);
  const queue=useRef(Promise.resolve());
  useEffect(()=>{
    const ctl=new AbortController();let instance:OverlayRuntime|undefined;
    void(async()=>{
      const reader=await import('./mol-runtime');
      const meta=JSON.parse(await verified(root+'/alignments/'+frame.id+'/metrics',frame.metrics_sha256)) as Details;
      const entries=await Promise.all(Object.keys(frame.coordinates).map(async(k,i)=>({
        id:k,label:frame.inputs[k].label,coordinates:await verified(root+'/alignments/'+frame.id+'/coordinates/'+k,frame.coordinates[k]),
        color:color(frame.inputs[k],i),model:frame.inputs[k].model,sites:meta.members[k].display_sites,ligand:frame.inputs[k].ligand,anchor:k===frame.anchor_id
      })));
      if(ctl.signal.aborted||!canvas.current||!host.current)return;
      instance=await reader.startOverlayViewer(canvas.current,host.current,entries,ctl.signal);
      if(ctl.signal.aborted){instance.close();return;}
      current.current=instance;setRun(instance);setSites(meta.common_ca_positions);
    })().catch(e=>{if(!ctl.signal.aborted)setError(errorText(e));});
    return ()=>{ctl.abort();current.current=null;instance?.close();};
  },[root,frame]);
  function command(f:(rt:OverlayRuntime)=>Promise<void>){
    const rt=current.current;if(!rt)return;
    queue.current=queue.current.catch(()=>{}).then(async()=>{if(current.current===rt)await f(rt);}).catch(e=>{if(current.current===rt)setError(errorText(e));});
  }
  function toggle(k:string,field:keyof OverlayVisibility){
    const v={...visibility[k],[field]:!visibility[k][field]};mark({...visibility,[k]:v});setManifest(null);command(rt=>rt.show(k,v));
  }
  async function png(){
    const rt=current.current;if(!rt||busy)return;
    setBusy(true);setError('');
    try{
      await queue.current;const {uri,camera}=await rt.png();
      if(current.current!==rt)return;
      const encoded=uri.split(',')[1],bytes=Uint8Array.from(atob(encoded),s=>s.charCodeAt(0));
      const sha=await digestHex(bytes.buffer);
      const receipt={frame_id:frame.id,view,camera,png_sha256:sha,coordinates:frame.coordinates,renderer:'Mol* '+molstar.version,visibility,
        selected_position:active?Number(active):null,width:3200,height:2500,metrics_sha256:frame.metrics_sha256};
      downloadFile(new Blob([bytes],{type:'image/png'}),'ASSIGN-M2-'+frame.mode+'-'+view+'-'+sha.slice(0,12)+'.png');
      setManifest(receipt);
      await post(root+'/alignments/'+frame.id+'/figures',{view,camera,png_sha256:sha,coordinates:frame.coordinates,renderer:receipt.renderer,visibility,
        selected_position:receipt.selected_position,png_base64:encoded},crypto.randomUUID());
    }catch(e){if(current.current===rt)setError(errorText(e));}
    finally{if(current.current===rt)setBusy(false);}
  }
  return <section className="mol-pane"><div className="mol-viewport" ref={host} onContextMenu={e=>e.preventDefault()}>
    <canvas ref={canvas} aria-label={t('蛋白共同坐标系','Shared protein coordinate frame')} data-state={run?'ready':error?'error':'loading'}/>
    {!run&&!error&&<p role="status">{t('正在加载已对齐坐标','Loading aligned coordinates')}</p>}</div>
    {error&&<p role="alert">{error}</p>}
    <fieldset disabled={!run||busy} className="mol-toolbar">
      <button onClick={()=>{run?.focus('whole');setView('whole');setManifest(null);}}>{t('全景','Whole complex')}</button>
      <button onClick={()=>{run?.focus('pocket');setView('pocket');setManifest(null);}}>{t('口袋特写','Pocket close-up')}</button>
      <select aria-label={t('高亮标准残基','Highlight canonical residue')} value={active} onChange={e=>{const v=e.target.value;select(v);setManifest(null);command(rt=>rt.select(v?Number(v):null));}}>
        <option value="">{t('选择残基','Select residue')}</option>{sites.map(n=><option key={n}>{n}</option>)}</select>
      <button onClick={()=>void png()}>{t('导出高清 PNG','Export high-resolution PNG')}</button>
      {manifest&&<button onClick={()=>downloadJson(manifest,'ASSIGN-M2-figure-'+String(manifest.png_sha256).slice(0,10)+'.json')}>{t('下载图件来源','Download figure provenance')}</button>}
      {ids.map(k=><div key={k}><strong style={{color:'#'+color(frame.inputs[k],ids.indexOf(k)).toString(16).padStart(6,'0')}}>{frame.inputs[k].label}</strong>
        {(['protein','ligand','surface'] as const).map(field=><label key={field}><input type="checkbox" checked={visibility[k][field]} onChange={()=>toggle(k,field)}/>
          {field==='protein'?t('受体','Receptor'):field==='ligand'?t('配体','Ligand'):t('表面','Surface')}</label>)}</div>)}
    </fieldset></section>;
}

export function BindingOverlay(props:Props){return <Workspace key={props.study+props.base} {...props}/>;}
function Workspace({base,t,registryRevision}:Props){
  const root=base+'/binding-predictions';
  const [items,setItems]=useState<Pose[]>([]),[frames,setFrames]=useState<Frame[]>([]),[ids,setIds]=useState<string[]>([]);
  const [anchor,setAnchor]=useState(''),[region,setRegion]=useState(''),[mode,setMode]=useState('GLOBAL'),[show,setShow]=useState('overlay');
  const [frameId,setFrame]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState(false),[epoch,reload]=useState(0);
  const mounted=useRef(true);
  const initialized=useRef(false);
  useEffect(()=>{mounted.current=true;return ()=>{mounted.current=false;};},[]);
  useEffect(()=>{
    const ctl=new AbortController();
    void get<{inputs:Pose[];frames:Frame[]}>(root+'/alignment-inputs',ctl.signal).then(({inputs,frames:found})=>{
      if(ctl.signal.aborted)return;
      const selected=inputs.filter(p=>p.seed===17||p.seed==null||p.role==='REFERENCE').slice(0,4);
      setItems(inputs);setFrames(found);setError('');
      if(inputs.length&&!initialized.current){
        initialized.current=true;
        setIds(selected.map(x=>x.id));setAnchor(selected.find(p=>p.role==='PARENT')?.id||'');
        setRegion(selected.find(p=>p.role==='PREDICTED_REFERENCE')?.id||'');
        setFrame((found.find(f=>f.mode==='GLOBAL')||found[0])?.id||'');
      }else{
        setFrame(current=>found.some(f=>f.id===current)?current:'');
      }
    }).catch(e=>{if(!ctl.signal.aborted)setError(errorText(e));});
    return ()=>ctl.abort();
  },[root,epoch,registryRevision]);
  const frame=frames.find(f=>f.id===frameId),chosen=items.filter(p=>ids.includes(p.id));
  function changed(fn:()=>void){fn();setFrame('');setError('');}
  async function compute(){
    setBusy(true);setError('');
    try{
      const answer=await post<Frame&{status:string;reason?:string}>(root+'/alignments',{member_ids:ids,anchor_id:anchor,mode,
        region_source:mode==='POCKET'?region:null,spatial:chosen.every(p=>!!p.construct_id)&&chosen.length===4},crypto.randomUUID());
      if(!mounted.current)return;
      if(answer.status!=='COMPLETED')throw Error(answer.reason||answer.status);
      setFrames(old=>[answer,...old.filter(x=>x.id!==answer.id)]);setFrame(answer.id);
    }catch(e){if(mounted.current)setError(errorText(e));}
    finally{if(mounted.current)setBusy(false);}
  }
  return <section><h3>{t('口袋叠合','Pocket overlay')}</h3><button disabled={busy} onClick={()=>reload(e=>e+1)}>{t('重新载入结构','Reload structures')}</button>
    {items.length>0&&<fieldset disabled={busy}><legend>{t('结构与参考框架','Structures and reference frame')}</legend>
      {items.map(p=><label key={p.id}><input type="checkbox" checked={ids.includes(p.id)} disabled={!ids.includes(p.id)&&ids.length>=4} onChange={()=>changed(()=>{
        if(ids.includes(p.id)){setIds(ids.filter(i=>i!==p.id));if(anchor===p.id)setAnchor('');if(region===p.id)setRegion('');}
        else setIds([...ids,p.id]);
      })}/>{p.label} {p.seed!==null&&p.seed!==undefined?'· Seed '+p.seed:''}</label>)}
      <label>{t('锚点','Anchor')} <select value={anchor} onChange={e=>changed(()=>setAnchor(e.target.value))}><option value="">—</option>{chosen.map(p=><option value={p.id} key={p.id}>{p.label}</option>)}</select></label>
      <label>{t('拟合区域','Fit region')} <select value={mode} onChange={e=>changed(()=>setMode(e.target.value))}><option value="GLOBAL">{t('全局','Global')}</option><option value="DOMAIN">{t('已登记功能域','Registered domain')}</option><option value="POCKET">{t('原始参考配体周围 6 Å','Original reference ligand · 6 Å')}</option></select></label>
      {mode==='POCKET'&&<label>{t('口袋来源','Pocket source')} <select value={region} onChange={e=>changed(()=>setRegion(e.target.value))}><option value="">—</option>{chosen.map(p=><option key={p.id} value={p.id}>{p.label}</option>)}</select></label>}
      <button disabled={!anchor||ids.length<2||(mode==='POCKET'&&!region)} onClick={()=>void compute()}>{busy?t('正在对齐','Aligning'):t('对齐所选复合物','Align selected complexes')}</button>
    </fieldset>}
    {error&&<p role="alert">{error}</p>}{!items.length&&<p>{t('尚无通过残基映射审核的结构。','No structures with qualified residue mappings.')}</p>}
    <label>{t('已保存的坐标系','Saved frames')} <select value={frameId} onChange={e=>setFrame(e.target.value)} disabled={busy}><option value="">—</option>{frames.map(f=><option key={f.id} value={f.id}>{f.inputs[f.anchor_id]?.label} · {f.mode} · {Object.keys(f.inputs).length}</option>)}</select></label>
    <label>{t('显示','Display')} <select value={show} onChange={e=>setShow(e.target.value)}><option value="overlay">{t('共同坐标系','Shared coordinate frame')}</option><option value="separate">{t('独立并排','Independent views')}</option></select></label>
    {show==='separate'&&<div className="pose-grid">{(frame?Object.values(frame.inputs):chosen).map(p=><div key={p.id}><h4>{p.label}</h4><CoordinateView t={t} auto compact path={base+'/poses/'+p.id+'/structure'} expected={p.scope_sha256}
      coordinates={p.format==='mmcif'?{path:base+'/poses/'+p.id+'/coordinates',sha:p.source_sha256}:undefined}/></div>)}</div>}
    {frame&&<><p>{t('锚点','Anchor')} · {frame.inputs[frame.anchor_id].label} · {frame.mode} · {t('群组共同 Cα','Group-common Cα')} {frame.common_ca_count}</p>
      {frame.domain_equivalence&&<p>{t('已登记功能域覆盖整个构建体，复用全局拟合。','The registered domain spans the full construct. This view uses the global fit.')}</p>}
      {frame.fit_sets_differ&&<p>{t('各移动结构的拟合残基集合不同。','The moving structures use different mapped fit sets.')}</p>}
      {frame.common_framespace_status==='INSUFFICIENT_GROUP_SUPPORT'&&<p>{t('群组共同范围不足。','Insufficient group-common coverage.')}</p>}
      {show==='overlay'&&<Viewer key={frame.id} root={root} frame={frame} t={t}/>}
      <table><thead><tr><th>{t('结构','Structure')}</th><th>Cα</th><th>{t('覆盖','Coverage')}</th><th>RMSD (Å)</th><th>{t('坐标文件','Coordinates')}</th></tr></thead>
        <tbody>{Object.entries(frame.fit_summary).map(([k,f])=><tr key={k}><td>{frame.inputs[k].label}</td><td>{f.fit_count}</td><td>{(f.coverage*100).toFixed(1)}%</td><td>{metric(f.rmsd_angstrom)}</td>
          <td><a download href={'/api/v1'+base+'/poses/'+k+'/'+(frame.inputs[k].format==='mmcif'?'coordinates':'structure')}>{t('原始','Original')}</a> · <a download href={'/api/v1'+root+'/alignments/'+frame.id+'/coordinates/'+k}>{t('已对齐','Aligned')}</a></td></tr>)}</tbody></table>
      {!!frame.spatial_metrics.length&&<table><thead><tr><th>{t('配体组合','Ligand pair')}</th><th>{t('中心距','Centroid distance')} (Å)</th><th>{t('占据重叠','Occupancy')} · 0.5 Å</th><th>0.25 Å</th><th>{t('保留原子 RMSD','Mapped RMSD')} (Å)</th></tr></thead>
        <tbody>{frame.spatial_metrics.map(m=><tr key={m.left+m.right}><td>{frame.inputs[m.left].label} / {frame.inputs[m.right].label}</td><td>{metric(m.centroid_distance_angstrom)}</td><td>{metric(m.occupancy['0.5']?.value)}</td><td>{metric(m.occupancy['0.25']?.value)}</td><td>{metric(m.mapped_rmsd_angstrom)}</td></tr>)}</tbody></table>}
      <a download href={'/api/v1'+root+'/alignments/'+frame.id+'/metrics'}>{t('下载拟合残基、变换和空间结果','Download fit residues, transforms and metrics')}</a></>}
  </section>;
}

