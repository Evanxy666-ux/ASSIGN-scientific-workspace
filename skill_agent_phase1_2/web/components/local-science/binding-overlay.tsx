'use client';
import {useViewerFullscreen} from './viewer-fullscreen';
import {useEffect,useRef,useState} from 'react';
import type {Translate} from './science-types';
import {filePayload,metric} from './science-types';
import {compactReportPng,reportPngByteLimit} from '../../lib/report-png';
import {get,getFile,post} from './api-client';
import {CoordinateView,digestHex,downloadFile,downloadJson} from './coordinate-view';
import type {NativeViewScope,OverlayRuntime,OverlayVisibility} from './mol-runtime';
import {useBindingPreference} from './binding-preferences';
import {savedFrameOptions} from '../../lib/saved-frame-options';
import './binding-viewers.css';
import molstar from 'molstar/package.json';

type Pose={id:string;label:string;role:string;format:string;seed:number|null;scope_sha256:string;source_sha256:string;
  native_view_scope?:NativeViewScope;source_type?:string;molecule_id?:string;ligand_inchikey?:string;layer?:string;model:number;ligand:{chain:string;resname:string;auth_seq_id:number;insertion_code:string};construct_id:string|null};
type Fit={rmsd_angstrom:number|null;fit_count:number;coverage:number};
type Pair={left:string;right:string;centroid_distance_angstrom:number;mapped_rmsd_angstrom:number|null;occupancy:Record<string,{value:number|null;status:string}>};
type Frame={domain_equivalence?:{frame_id:string;new_fits:number};id:string;mode:'GLOBAL'|'POCKET';anchor_id:string;inputs:Record<string,Pose>;common_ca_count:number;fit_sets_differ:boolean;
  common_framespace_status:string;fit_summary:Record<string,Fit>;coordinates:Record<string,string>;metrics_sha256:string;spatial_metrics:Pair[]};
type Details={members:Record<string,{display_sites:[string,number,string,number][]}>;common_ca_positions:number[]};
export type BindingRunSource={pose_id?:string|null;seed?:number|null;adapter?:string;ligand_name?:string;label?:string;molecule_id?:string|null;poses?:{pose_id:string;sample_index:number;coordinates_sha256:string;layer:string}[]};
type NativePose={id:string;label:string;seed:number|null;sample:number|null;source_sha256:string;layer:string};
type AlignmentExecution = {state:'STANDARD'|'STAGE6_REQUIRED'|'RESTRICTED'|'EXPIRED'|'OUT_OF_SCOPE'|'PIN_MISMATCH'|'MISSING_POSE_BINDING'}
  | {state:'SCOPED';modes:string[];pose_id:string;anchor_id:string;expires_at:string};
type AlignmentInputs={inputs:Pose[];frames:Frame[];alignment_execution:AlignmentExecution};

function alignmentRestriction(access:AlignmentExecution|undefined,mode:string,ids:string[],anchor:string,region:string,t:Translate){
  if(access?.state==='STANDARD')return '';
  if(access?.state==='STAGE6_REQUIRED')return t('完成 U1 并启用 Stage 6 后可执行对齐','Complete U1 and enable Stage 6 to run alignment');
  if(access?.state==='EXPIRED'||(access?.state==='SCOPED'&&Date.now()>=Date.parse(access.expires_at)))
    return t('对齐执行授权已到期','The alignment authorization has expired');
  if(access?.state==='OUT_OF_SCOPE')return t('当前研究不在对齐执行授权范围内','This study is outside the authorized alignment scope');
  if(access?.state==='PIN_MISMATCH')return t('候选授权记录与当前部署不一致','The authorization record does not match this deployment');
  if(access?.state==='MISSING_POSE_BINDING')return t('尚未核实授权对应的已登记构象','The registered pose for this authorization could not be verified');
  if(access?.state!=='SCOPED')return t('当前没有可用的对齐执行授权','Alignment execution is unavailable under the current authorization');
  if(!access.modes.includes(mode)||ids.length!==2||!ids.includes(access.pose_id)||!ids.includes(access.anchor_id)
      ||anchor!==access.anchor_id||(mode==='POCKET'&&region!==access.anchor_id))
    return t('当前选择超出已授权的对齐范围','This selection is outside the authorized alignment scope');
  return '';
}

type Props={base:string;study:string;t:Translate;en:boolean;registryRevision:number;runs:BindingRunSource[]};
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
  const viewKey=root+'/'+frame.id+'/'+frame.metrics_sha256;
  function readState(){
    try{return JSON.parse(localStorage.getItem('assign/m21/overlay/'+viewKey)||'null');}catch{return null;}
  }
  const saved=useRef(readState());
  const [visibility,mark]=useState<Record<string,OverlayVisibility>>(()=>{
    const values=initial();
    for(const k of ids){const v=saved.current?.visibility?.[k];if(v&&[v.protein,v.ligand,v.surface].every(x=>typeof x==='boolean'))values[k]={protein:v.protein,ligand:v.ligand,surface:v.surface};}
    return values;
  });
  const [run,setRun]=useState<OverlayRuntime|null>(null),[error,setError]=useState(''),[view,setView]=useState<'whole'|'pocket'>(saved.current?.view==='pocket'?'pocket':'whole');
  const [requestedSite]=useBindingPreference(root.split('/')[2]||'','bpResidue','');
  const [active,select]=useState(requestedSite||(typeof saved.current?.active==='string'?saved.current.active:'')),[sites,setSites]=useState<number[]>([]),[busy,setBusy]=useState(false);
  const [savedFigure,setSavedFigure]=useState('');
  const [manifest,setManifest]=useState<Record<string,unknown>|null>(null);
  const canvas=useRef<HTMLCanvasElement>(null),host=useRef<HTMLDivElement>(null),current=useRef<OverlayRuntime|null>(null);
  const queue=useRef(Promise.resolve());
  useEffect(()=>{
    try{localStorage.setItem('assign/m21/overlay/'+viewKey,JSON.stringify({view,active,visibility}));}catch{/* Read-only storage. */}
  },[viewKey,view,active,visibility]);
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
      instance=await reader.startOverlayViewer(canvas.current,host.current,entries,ctl.signal,viewKey);
      if(ctl.signal.aborted){instance.close();return;}
      if(saved.current){
        for(const entry of entries){await instance.show(entry.id,visibility[entry.id]);if(ctl.signal.aborted){instance.close();return;}}
      }
      if(active&&meta.common_ca_positions.includes(Number(active)))await instance.select(Number(active));
      if(ctl.signal.aborted){instance.close();return;}
      current.current=instance;setRun(instance);setSites(meta.common_ca_positions);
    })().catch(e=>{if(!ctl.signal.aborted)setError(errorText(e));});
    return ()=>{ctl.abort();current.current=null;instance?.close();};
  },[root,frame.id,frame.metrics_sha256]);
  function command(f:(rt:OverlayRuntime)=>Promise<void>){
    const rt=current.current;if(!rt)return;
    queue.current=queue.current.catch(()=>{}).then(async()=>{if(current.current===rt)await f(rt);}).catch(e=>{if(current.current===rt)setError(errorText(e));});
  }
  function toggle(k:string,field:keyof OverlayVisibility){
    const v={...visibility[k],[field]:!visibility[k][field]};mark({...visibility,[k]:v});setManifest(null);command(rt=>rt.show(k,v));
  }
  async function png(saveToReport:boolean){
    const rt=current.current;if(!rt||busy)return;
    setBusy(true);setError('');
    try{
      await queue.current;const {uri,camera}=await rt.png();
      if(current.current!==rt)return;
      const originalEncoding=uri.split(',')[1],source=Uint8Array.from(atob(originalEncoding),s=>s.charCodeAt(0)).buffer;
      const bytes=await compactReportPng(source);
      if(saveToReport&&bytes.byteLength>reportPngByteLimit)throw new Error(t('无损图件仍超出保存上限，可导出高清 PNG。','The lossless figure exceeds the save limit. Export the high-resolution PNG.'));
      const sha=await digestHex(bytes);
      const receipt={frame_id:frame.id,view,camera,png_sha256:sha,coordinates:frame.coordinates,renderer:'Mol* '+molstar.version,visibility,
        selected_position:active?Number(active):null,width:3200,height:2500,metrics_sha256:frame.metrics_sha256,
        ...(source===bytes?{}:{source_png_sha256:await digestHex(source),encoding:'lossless-deflate'})};
      if(current.current!==rt)return;
      if(saveToReport){
        const result=await post<{id:string}>(root+'/alignments/'+frame.id+'/figures',{
          view,png_base64:source===bytes?originalEncoding:await filePayload(new File([bytes],'frame.png')),png_sha256:sha,coordinates:frame.coordinates,renderer:receipt.renderer,
          camera,visibility,selected_position:receipt.selected_position
        },crypto.randomUUID());
        if(current.current!==rt)return;
        setSavedFigure(result.id);
      }else{
        downloadFile(new Blob([bytes],{type:'image/png'}),'ASSIGN-M2-'+frame.mode+'-'+view+'-'+sha.slice(0,12)+'.png');
      }
      setManifest(receipt);
    }catch(e){if(current.current===rt)setError(errorText(e));}
    finally{if(current.current===rt)setBusy(false);}
  }
  return <section className="mol-pane"><div className="mol-viewport" ref={host} onContextMenu={e=>e.preventDefault()}>
    <canvas ref={canvas} aria-label={t('蛋白共同坐标系','Shared protein coordinate frame')} data-state={run?'ready':error?'error':'loading'}/>
    {!run&&!error&&<p role="status">{t('正在加载已对齐坐标','Loading aligned coordinates')}</p>}</div>
    {error&&<p role="alert">{error}</p>}
    <fieldset disabled={!run||busy} className="mol-toolbar bp-visibility">
      <button aria-pressed={view==='whole'} onClick={()=>{run?.focus('whole');setView('whole');setManifest(null);}}>{t('全景','Whole complex')}</button>
      <button aria-pressed={view==='pocket'} onClick={()=>{run?.focus('pocket');setView('pocket');setManifest(null);}}>{t('口袋特写','Pocket close-up')}</button>
      <select aria-label={t('高亮标准残基','Highlight canonical residue')} value={active} onChange={e=>{const v=e.target.value;select(v);setManifest(null);command(rt=>rt.select(v?Number(v):null));}}>
        <option value="">{t('选择残基','Select residue')}</option>{sites.map(n=><option key={n}>{n}</option>)}</select>
      <button type="button" onClick={()=>void png(false)}>{t('导出高清 PNG','Export high-resolution PNG')}</button>
      <button type="button" onClick={()=>void png(true)}>{t('保存为报告图件','Save figure for report')}</button>
      {savedFigure&&<span role="status">{t('已保存报告图件','Report figure saved')} · {savedFigure.slice(0,8)}</span>}
      {manifest&&<button onClick={()=>downloadJson(manifest,'ASSIGN-M2-figure-'+String(manifest.png_sha256).slice(0,10)+'.json')}>{t('下载图件来源','Download figure provenance')}</button>}

      {ids.map(k=><div key={k}><strong style={{color:'#'+color(frame.inputs[k],ids.indexOf(k)).toString(16).padStart(6,'0')}}>{frame.inputs[k].label}</strong>
        {(['protein','ligand','surface'] as const).map(field=><label key={field}><input type="checkbox" checked={visibility[k][field]} onChange={()=>toggle(k,field)}/>
          {field==='protein'?t('受体','Receptor'):field==='ligand'?t('配体','Ligand'):t('表面','Surface')}</label>)}</div>)}
    </fieldset></section>;
}

function NativeViewer({base,pose,t}:{base:string;pose:NativePose;t:Translate}){
  const host=useRef<HTMLDivElement>(null),canvas=useRef<HTMLCanvasElement>(null);
  type Runtime=Awaited<ReturnType<typeof import('./mol-runtime')['startOriginalViewer']>>;
  const [run,setRun]=useState<Runtime|null>(null),[fault,setFault]=useState('');
  const [view,setView]=useState<'whole'|'pocket'|'ligand'>('whole'),[mode,setMode]=useState<import('./mol-runtime').Mode>('cartoon');
  const [receptor,setReceptor]=useState(true),[ligand,setLigand]=useState(true),[surface,setSurface]=useState(false),[busy,setBusy]=useState(false),[receipt,setReceipt]=useState('');
  const full=useViewerFullscreen(()=>run?.resize());
  const path=base+'/poses/'+pose.id+'/coordinates';
  useEffect(()=>{
    const ctl=new AbortController();let instance:Runtime|undefined;
    void(async()=>{
      const [runtime,source]=await Promise.all([import('./mol-runtime'),verified(path,pose.source_sha256)]);
      if(ctl.signal.aborted||!host.current||!canvas.current)return;
      instance=await runtime.startOriginalViewer(canvas.current,host.current,source,pose.label,ctl.signal,path+'/'+pose.source_sha256);
      if(ctl.signal.aborted){instance.close();return;}setRun(instance);
    })().catch(e=>{if(!ctl.signal.aborted)setFault(errorText(e));});
    return ()=>{ctl.abort();instance?.close();};
  },[path,pose.source_sha256,pose.label]);
  const queue=useRef(Promise.resolve());
  useEffect(()=>{let live=true;
    queue.current=queue.current.catch(()=>{}).then(async()=>{if(live&&run)await run.display(mode,receptor,ligand,surface);}).catch(e=>{if(live)setFault(errorText(e));});
    return ()=>{live=false;};
  },[run,mode,receptor,ligand,surface]);
  async function png(saveToReport=false){
    if(!run||busy)return;setBusy(true);setFault('');
    try{await queue.current;const shot=await run.png();const blob=await (await fetch(shot.uri)).blob();const name='ASSIGN-'+pose.id.slice(0,8)+'-'+view+'.png';
      if(saveToReport){
        const hash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',await blob.arrayBuffer())),v=>v.toString(16).padStart(2,'0')).join('');
        const saved=await post<{id:string}>(base+'/poses/'+pose.id+'/report-figure',{coordinate_sha256:pose.source_sha256,png_base64:shot.uri.split(',')[1],png_sha256:hash,camera:shot.camera,
          view,representation:mode,surface,receptor,ligand},crypto.randomUUID());setReceipt(name+' · '+saved.id.slice(0,8));return;
      }
      const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1500);setReceipt(name);}
    catch(e){setFault(errorText(e));}finally{setBusy(false);}
  }
  return <section ref={full.node} className={'mol-pane'+(full.fallback?' mol-immersive':'')} data-testid="native-viewer">
    <div className="mol-viewport" ref={host}><canvas ref={canvas} aria-label={t('原生结构阶段坐标','Original structure-stage coordinates')} data-state={run?'ready':fault?'error':'loading'}/></div>
    <fieldset className="mol-toolbar" disabled={!run||busy}>{(['whole','pocket','ligand'] as const).map((v,i)=><button key={v} aria-pressed={v===view} disabled={v!=='whole'&&!run?.hasLigand} onClick={()=>{run?.focus(v);setView(v);}}>{[t('全景 / 复位','Whole / reset'),t('口袋','Pocket'),t('配体','Ligand')][i]}</button>)}
    <select aria-label={t('蛋白表示','Protein representation')} value={mode} onChange={e=>setMode(e.target.value as typeof mode)}><option value="cartoon">Cartoon</option><option value="ball-and-stick">Ball &amp; stick</option><option value="backbone">Backbone</option></select>
    <label><input type="checkbox" checked={receptor} onChange={e=>setReceptor(e.target.checked)}/>{t('受体','Receptor')}</label>
    <label><input type="checkbox" checked={ligand} onChange={e=>setLigand(e.target.checked)}/>{t('配体显隐','Show ligand')}</label>
    <label><input type="checkbox" checked={surface} onChange={e=>setSurface(e.target.checked)}/>{t('表面','Surface')}</label>
    <button aria-pressed={full.active} onClick={()=>void full.toggle()}>{full.active?t('退出全屏','Exit fullscreen'):t('全屏查看','Fullscreen view')}</button>
    <button onClick={()=>void png()}>{busy?t('正在导出…','Exporting…'):t('导出高清 PNG','Export high-resolution PNG')}</button><button onClick={()=>void png(true)}>{t('保存为报告图件','Save figure for report')}</button></fieldset>
    {receipt&&<p className="mol-receipt" role="status">{receipt}</p>}{fault&&<p role="alert">{fault}</p>}
    <p>{pose.label} · {t('结构阶段','Structure stage')} · Seed {pose.seed??'—'} · <a download href={'/api/v1'+path}>{t('下载原始结构','Download original structure')}</a></p></section>;
}
export function BindingOverlay(props:Props){return <Workspace key={props.study} {...props}/>;}
function Workspace({base,study,t,registryRevision,runs}:Props){
  const root=base+'/binding-predictions';
  const [data,setData]=useState<AlignmentInputs|null>(null);
  const [error,setError]=useState(''),[busy,setBusy]=useState(false),[epoch,reload]=useState(0);
  const [frameId,pickFrame]=useBindingPreference(study,'bpFrame','');
  const [seed,pickSeed]=useBindingPreference(study,'bpSeed','');
  const [memberId,pickMember]=useBindingPreference(study,'bpMolecule','');
  const [memberPose,pickPose]=useBindingPreference(study,'bpPose','');
  const [mode,pickMode]=useBindingPreference(study,'bpFrameMode','GLOBAL');
  const [show,setShow]=useBindingPreference(study,'bpMode','overlay');
  const [leftId,pickLeft]=useBindingPreference(study,'bpLeftPose',''),[rightId,pickRight]=useBindingPreference(study,'bpRightPose','');
  const [editIds,setIds]=useState<string[]|null>(null),[editAnchor,setAnchor]=useState(''),[region,setRegion]=useState(''),[newMode,setNewMode]=useState('GLOBAL');
  const [fullSide,setFullSide]=useState('');
  const [full,setFull]=useState(false),[expandedSide,expandSide]=useState('');
  const [immersiveSide,setImmersiveSide]=useState('');
  const screen=useViewerFullscreen();
  useEffect(()=>{const esc=(event:KeyboardEvent)=>{if(event.key==='Escape')setImmersiveSide('');};window.addEventListener('keydown',esc);return()=>window.removeEventListener('keydown',esc);},[]);
  const work=useRef<HTMLElement>(null),draft=useRef<HTMLDetailsElement>(null);
  const mounted=useRef(true);
  useEffect(()=>{mounted.current=true;return ()=>{mounted.current=false;};},[]);
  useEffect(()=>{
    const changed=()=>{
      const element=document.fullscreenElement;
      setFull(element===work.current);
      setFullSide(element instanceof HTMLElement&&work.current?.contains(element)?element.dataset.viewerSide||'':'');
    };
    document.addEventListener('fullscreenchange',changed);return ()=>document.removeEventListener('fullscreenchange',changed);
  },[]);
  useEffect(()=>{
    const ctl=new AbortController();
    void get<AlignmentInputs>(root+'/alignment-inputs',ctl.signal)
      .then(doc=>{if(!ctl.signal.aborted){setData(doc);setError('');}})
      .catch(e=>{if(!ctl.signal.aborted)setError(errorText(e));});
    return ()=>ctl.abort();
  },[root,registryRevision,epoch]);
  const items=data?.inputs||[],allFrames=data?.frames||[];
  const seedText=(p:Pose)=>p.seed==null?'':String(p.seed);
  const natives:NativePose[]=runs.filter(r=>r.adapter==='BOLTZ_NATIVE_V1').flatMap(r=>(r.poses||[])
    .filter(p=>p.layer==='STRUCTURE_STAGE'&&p.pose_id&&/^[a-f0-9]{64}$/.test(p.coordinates_sha256)&&!items.some(q=>q.id===p.pose_id))
    .map(p=>({id:p.pose_id,label:r.ligand_name||r.label||t('已导入构象','Imported pose'),seed:r.seed??null,sample:p.sample_index,source_sha256:p.coordinates_sha256,layer:p.layer})));
  const seeds=Array.from(new Set([...items,...natives].flatMap(p=>p.seed==null?[]:[p.seed]))).sort((a,b)=>a-b);
  const effectiveSeed=seed||String(seeds.includes(17)?17:seeds[0]??'');
  const available=items.filter(p=>p.seed==null||seedText(p)===effectiveSeed);
  const nativeChoices=natives.filter(p=>p.seed==null?!seeds.length||effectiveSeed==='unknown':String(p.seed)===effectiveSeed);
  const native=nativeChoices.find(p=>p.id===memberPose)||nativeChoices[0];
  const isRaw=!!native&&(memberPose===native.id||!memberPose&&!available.length);
  const compatible=allFrames.filter(f=>Object.values(f.inputs).every(p=>p.seed==null||seedText(p)===effectiveSeed));
  const matchesMode=(f:Frame)=>mode==='DOMAIN'?f.mode==='GLOBAL'&&!!f.domain_equivalence:f.mode===mode;
  const frame=(frameId?compatible.find(f=>f.id===frameId&&matchesMode(f)):compatible.find(matchesMode));
  const frameMembers=frame?Object.values(frame.inputs):[];
  const byId=(id:string)=>available.find(p=>p.id===id);
  const preferredPose=byId(memberPose);
  const selectedPose=memberPose?(!memberId||preferredPose?.molecule_id===memberId?preferredPose:undefined):
    (available.find(p=>p.molecule_id===memberId)||byId(leftId)||byId(frame?.anchor_id||'')||available[0]);
  const left=selectedPose,right=byId(rightId)?.id!==left?.id?byId(rightId):undefined;
  const second=left?(right||available.find(p=>p.id!==left.id)):undefined;
  const missingSelection=!!memberPose&&!selectedPose&&!isRaw;
  const outside=!!frame&&(missingSelection||isRaw||!!left&&!Object.hasOwn(frame.coordinates,left.id));
  function openDraft(){
    if(!left)return;
    const reference=right||byId(frame?.anchor_id||'')||second;
    const pair=[left.id,...(reference&&reference.id!==left.id?[reference.id]:[])];
    setIds(pair);setAnchor(reference?.id||left.id);setRegion(reference?.id||'');setNewMode('GLOBAL');
    if(draft.current){draft.current.open=true;draft.current.scrollIntoView({block:'nearest'});}
  }
  const selectedIds=editIds||(left&&(outside||show==='separate')?[left.id,...(second?[second.id]:[])]:
    frame?Object.keys(frame.inputs).filter(id=>byId(id)):available.slice(0,4).map(p=>p.id));
  const anchor=selectedIds.includes(editAnchor)?editAnchor:frame&&selectedIds.includes(frame.anchor_id)?frame.anchor_id:
    selectedIds.find(id=>byId(id)?.role==='PARENT')||selectedIds[0]||'';
  function chooseFrame(value:string,fit:string){
    pickMode(fit);pickFrame(value);setIds(null);setAnchor('');setError('');
  }
  function switchSeed(value:string){
    pickSeed(value);pickMember('');pickFrame('');pickLeft('');pickRight('');pickPose('');setIds(null);setAnchor('');setRegion('');expandSide('');
  }
  function switchPose(p?:Pose){
    if(!p)return;
    pickPose(p.id);pickMember(p.molecule_id||'');pickLeft(p.id);setIds(null);setAnchor('');setRegion('');
    if(second?.id===p.id)pickRight(left?.id!==p.id?left?.id||'':'');
  }
  async function fullscreen(){
    await screen.toggle();
  }
  const executionNotice=alignmentRestriction(data?.alignment_execution,newMode,selectedIds,anchor,region,t);
  async function compute(){
    const notice=alignmentRestriction(data?.alignment_execution,newMode,selectedIds,anchor,region,t);
    if(busy||notice){if(notice)setError(notice);return;}
    setBusy(true);setError('');
    try{
      const poses=available.filter(p=>selectedIds.includes(p.id));
      const answer=await post<Frame&{status:string;reason?:string}>(root+'/alignments',{member_ids:selectedIds,anchor_id:anchor,mode:newMode,
        region_source:newMode==='POCKET'?region:null,spatial:poses.length===4&&poses.every(p=>!!p.construct_id&&p.source_type!=='M2_STANDARD_BOLTZ')},crypto.randomUUID());
      if(!mounted.current)return;
      if(answer.status!=='COMPLETED')throw Error(answer.reason||answer.status);
      chooseFrame(answer.id,newMode);reload(n=>n+1);
    }catch(e){
      if(mounted.current){
        const code=errorText(e);
        if(code==='FRESH_METHOD_NOT_AUTHORIZED'||code==='FRESH_AUTHORIZATION_EXPIRED'){
          // A grant may change while the draft is open. Preserve the draft and stop further submissions.
          const state=code==='FRESH_AUTHORIZATION_EXPIRED'?'EXPIRED':'RESTRICTED';
          setData(previous=>previous&&({...previous,alignment_execution:{state}}));
        }else setError(code);
      }
    }finally{if(mounted.current)setBusy(false);}
  }
  const poseLabel=(p:Pose)=>p.label+(p.seed!=null?' · Seed '+p.seed:'');
  const option=(p:Pose)=><option value={p.id} key={p.id}>{poseLabel(p)}</option>;
  const independent=(p:Pose|undefined,side:'left'|'right')=>p&&<section key={side} data-viewer-side={side} className={'bp-independent'+(immersiveSide===side?' mol-immersive':'')}>
    <div className="bp-side-head"><label>{side==='left'?t('左侧','Left'):t('右侧','Right')} <select value={p.id} onChange={e=>{
      const id=e.target.value;if(side==='left'){switchPose(byId(id));}else{if(id===left?.id)switchPose(second);pickRight(id);}
    }}>{available.map(option)}</select></label><button type="button" aria-pressed={expandedSide===side} onClick={()=>expandSide(expandedSide===side?'':side)}>{expandedSide===side?t('恢复并排','Restore pair'):t('单侧放大','Expand view')}</button>
      <button type="button" aria-pressed={fullSide===side||immersiveSide===side} onClick={async e=>{
        if(immersiveSide===side){setImmersiveSide('');return;}
        const pane=e.currentTarget.closest<HTMLElement>('[data-viewer-side]');
        try{if(pane&&document.fullscreenElement===pane)await document.exitFullscreen();else await pane?.requestFullscreen();}
        catch{setImmersiveSide(side);}
      }}>{fullSide===side||immersiveSide===side?t('退出全屏','Exit fullscreen'):t('单侧全屏','Fullscreen view')}</button></div>
    {p.source_type==='M2_STANDARD_BOLTZ'&&!p.native_view_scope?<p role="status">{t('尚未取得此构象的受体和配体显示范围。','Reviewed receptor and ligand scope unavailable.')}</p>:
    <CoordinateView t={t} auto compact externalDownload cameraKey={study+'/'+side+'/'+p.id+'/'+p.source_sha256}
      path={base+'/poses/'+p.id+'/'+(p.native_view_scope?'coordinates':'structure')} expected={p.scope_sha256} nativeScope={p.native_view_scope}
      evidence={{label:p.label,pose:p.id,research:study}} coordinates={!p.native_view_scope&&p.format==='mmcif'?{path:base+'/poses/'+p.id+'/coordinates',sha:p.source_sha256}:undefined}/>}
    <a download href={'/api/v1'+base+'/poses/'+p.id+'/'+(p.format==='mmcif'?'coordinates':'structure')}>{t('下载原始结构','Download original structure')}</a>
  </section>;
  return <section className={'bp-structure'+(screen.fallback?' mol-immersive':'')} ref={n=>{work.current=n;screen.node.current=n;}} aria-label={t('三维结构工作区','3D structure workspace')} data-testid="binding-structure">
    <div className="bp-stage-tools">
      <label>{t('显示','Display')} <select aria-label={t('显示','Display')} value={show} onChange={e=>{setShow(e.target.value);expandSide('');}}><option value="overlay">{t('共同坐标系','Shared coordinate frame')}</option><option value="separate">{t('独立并排','Independent views')}</option></select></label>
      <label>{t('已保存的坐标系','Saved frames')} <select aria-label={t('已保存的坐标系','Saved frames')} value={frame?frame.id+'|'+mode:''} onChange={e=>{const [id,fit]=e.target.value.split('|');chooseFrame(id,fit);}}>
        {!frame&&<option value="">{t('尚无匹配框架','No matching saved frame')}</option>}
        {savedFrameOptions(compatible).map(option=><option value={option.value} key={option.value}>{option.label}</option>)}</select></label>
      <button type="button" className="bp-fullscreen" aria-pressed={full||screen.active} onClick={()=>void fullscreen()}>{full||screen.active?t('退出全屏','Exit fullscreen'):t('全屏','Fullscreen')}</button>
    </div>
    {error&&<p role="alert">{error} <button onClick={()=>reload(v=>v+1)}>{t('重试','Retry')}</button></p>}
    {!data&&!error&&<p role="status">{t('正在读取结构','Loading structures')}</p>}
    {data&&show==='overlay'&&frame&&<p className="bp-frame-members">{t('坐标系成员','Frame members')} · {frameMembers.map(p=>p.label).join(' / ')}</p>}
    {data&&<div className="bp-stage-grid">
      <aside className="bp-structure-sidebar">
        <details className="bp-control-drawer" open={undefined}><summary>{t('显示与结构','Display and structures')}</summary>
          <div className="bp-control-fields">
            <label>Seed <select aria-label="Seed" value={effectiveSeed} onChange={e=>switchSeed(e.target.value)}>
              {!seeds.map(String).includes(effectiveSeed)&&<option value={effectiveSeed}>{effectiveSeed&&effectiveSeed!=='unknown'?effectiveSeed:t('未记录','Unrecorded')}</option>}
              {!!seeds.length&&[...natives,...items.filter(p=>p.source_type==='M2_STANDARD_BOLTZ')].some(p=>p.seed==null)&&effectiveSeed!=='unknown'&&<option value="unknown">{t('未记录','Unrecorded')}</option>}
              {seeds.map(n=><option key={n}>{n}</option>)}</select></label>
            <label>{t('分子与构象','Molecule and pose')} <select aria-label={t('分子与构象','Molecule and pose')} value={isRaw?native.id:selectedPose?.id||''} onChange={e=>{const id=e.target.value;if(nativeChoices.some(p=>p.id===id)){pickPose(id);setShow('separate');}else switchPose(byId(id));}}>
              {!selectedPose&&!native&&<option>—</option>}{available.map(option)}{nativeChoices.map(p=><option key={p.id} value={p.id}>{p.label} · {t('结构阶段','Structure stage')} {p.sample}</option>)}</select></label>
            {!isRaw&&selectedPose&&<p>{selectedPose.source_type==='M2_STANDARD_BOLTZ'?t('原生结构阶段构象','Native structure-stage pose'):selectedPose.construct_id&&selectedPose.seed!=null?t('选中亲和力样本 · 重建复合物','Selected affinity sample · reconstructed complex'):t('登记的原始复合物','Registered original complex')}</p>}
            {frame&&<p>{t('锚点','Anchor')} · {frame.inputs[frame.anchor_id].label}<br/>{t('群组共同 Cα','Group-common Cα')} {frame.common_ca_count}</p>}
            {mode==='DOMAIN'&&frame?.domain_equivalence&&<p>{t('已登记功能域复用全局拟合。','Registered domain uses the saved global fit.')}</p>}
          </div>
        </details>
      </aside>
      <div className="bp-structure-display">
        {missingSelection?<p role="status">{t('指定构象与当前研究或 Seed 不匹配，请重新选择。','Selected pose does not match this study and seed.')}</p>:
        show==='separate'&&native&&isRaw?<NativeViewer key={native.id} base={base} pose={native} t={t}/>:show==='overlay'?(frame&&!outside?<Viewer key={frame.id} root={root} frame={frame} t={t}/>:<div className="bp-empty"><p>{outside?t('该构象尚未加入当前坐标系。','This pose is outside the selected frame.'):t('此选择尚无合格的已保存对齐坐标。','No qualified saved coordinate frame for this selection.')}</p>
            {left&&!isRaw&&available.length>1&&<button type="button" onClick={openDraft}>{t('准备新对齐','Prepare new alignment')}</button>}
            {outside&&frame&&<button type="button" onClick={()=>switchPose(byId(frame.anchor_id))}>{t('查看该坐标系成员','View this frame')}</button>}{(available.length>0||native)&&<button onClick={()=>setShow('separate')}>{t('查看原始构象','View original poses')}</button>}{native&&<p>{t('结构阶段','Structure stage')} · {t('样本','Sample')} {native.sample} · <a download href={'/api/v1'+base+'/poses/'+native.id+'/coordinates'}>{t('下载原始结构','Download original structure')}</a></p>}</div>):
          <div className={'bp-independent-grid'+(!second||expandedSide?' bp-single':'')}>{expandedSide!=='right'&&independent(left,'left')}{expandedSide!=='left'&&independent(second,'right')}
            {!available.length&&<p>{t('当前选择缺少合格原始结构。','No qualified original structure for this selection.')}</p>}</div>}
      </div>
    </div>}
    {!!items.length&&<details ref={draft} className="bp-advanced"><summary>{t('准备新的对齐','Prepare new alignment')}</summary>
      <fieldset disabled={busy}>{available.map(p=><label key={p.id}><input type="checkbox" checked={selectedIds.includes(p.id)} disabled={!selectedIds.includes(p.id)&&selectedIds.length>=4} onChange={()=>{
        setIds(selectedIds.includes(p.id)?selectedIds.filter(id=>id!==p.id):[...selectedIds,p.id]);if(anchor===p.id)setAnchor('');if(region===p.id)setRegion('');
      }}/>{poseLabel(p)}</label>)}
      <label>{t('锚点','Anchor')} <select value={anchor} onChange={e=>setAnchor(e.target.value)}>{available.filter(p=>selectedIds.includes(p.id)).map(option)}</select></label>
      <label>{t('拟合区域','Fit region')} <select value={newMode} onChange={e=>setNewMode(e.target.value)}><option value="GLOBAL">Global</option><option value="DOMAIN">Domain</option><option value="POCKET">Pocket</option></select></label>
      {newMode==='POCKET'&&<label>{t('口袋来源','Pocket source')} <select value={region} onChange={e=>setRegion(e.target.value)}><option value="">—</option>{available.filter(p=>selectedIds.includes(p.id)).map(option)}</select></label>}
      <button type="button" disabled={!!executionNotice||!selectedIds.includes(anchor)||selectedIds.length<2||(newMode==='POCKET'&&!region)}
        aria-describedby={executionNotice?'bp-align-notice':undefined} onClick={()=>void compute()}>{busy?t('正在对齐','Aligning'):t('对齐所选复合物','Align selected complexes')}</button>
      {executionNotice&&<p id="bp-align-notice" role="status">{executionNotice}</p>}</fieldset>
    </details>}
    {show==='overlay'&&frame&&!outside&&<details className="bp-fit-details"><summary>{t('拟合范围、空间结果及坐标下载','Fit scope, spatial results and coordinate downloads')}</summary>
      {frame.fit_sets_differ&&<p>{t('各移动结构的拟合残基集合不同。','The moving structures use different mapped fit sets.')}</p>}
      {frame.common_framespace_status==='INSUFFICIENT_GROUP_SUPPORT'&&<p>{t('群组共同范围不足。','Insufficient group-common coverage.')}</p>}
      <table><thead><tr><th>{t('结构','Structure')}</th><th>Cα</th><th>{t('覆盖','Coverage')}</th><th>RMSD (Å)</th><th>{t('坐标文件','Coordinates')}</th></tr></thead>
        <tbody>{Object.entries(frame.fit_summary).map(([k,f])=><tr key={k}><td>{frame.inputs[k].label}</td><td>{f.fit_count}</td><td>{(f.coverage*100).toFixed(1)}%</td><td>{metric(f.rmsd_angstrom)}</td>
          <td><a download href={'/api/v1'+base+'/poses/'+k+'/'+(frame.inputs[k].format==='mmcif'?'coordinates':'structure')}>{t('原始','Original')}</a> · <a download href={'/api/v1'+root+'/alignments/'+frame.id+'/coordinates/'+k}>{t('已对齐','Aligned')}</a></td></tr>)}</tbody></table>
      {!!frame.spatial_metrics.length&&<table><thead><tr><th>{t('配体组合','Ligand pair')}</th><th>{t('中心距','Centroid distance')} (Å)</th><th>{t('占据重叠','Occupancy')} · 0.5 Å</th><th>0.25 Å</th><th>{t('保留原子 RMSD','Mapped RMSD')} (Å)</th></tr></thead>
        <tbody>{frame.spatial_metrics.map(m=><tr key={m.left+m.right}><td>{frame.inputs[m.left].label} / {frame.inputs[m.right].label}</td><td>{metric(m.centroid_distance_angstrom)}</td><td>{metric(m.occupancy['0.5']?.value)}</td><td>{metric(m.occupancy['0.25']?.value)}</td><td>{metric(m.mapped_rmsd_angstrom)}</td></tr>)}</tbody></table>}
      <a download href={'/api/v1'+root+'/alignments/'+frame.id+'/metrics'}>{t('下载拟合残基、变换和空间结果','Download fit residues, transforms and metrics')}</a></details>}
  </section>;
}
