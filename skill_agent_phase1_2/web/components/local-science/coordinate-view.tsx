'use client';
import {useEffect,useRef,useState} from 'react';
import {useViewerFullscreen} from './viewer-fullscreen';
import {getFile,post} from './api-client';
import type {Translate} from './science-types';
import type {Mode,MolRuntime,NativeViewScope,View} from './mol-runtime';
import viewerPackage from 'molstar/package.json';
import './mol-view.css';

export type ResidueSite={chain:string;auth_seq_id:number;insertion_code:string;canonical_position?:number};
export type ContactLine={ligand_serial:number;protein_serial:number;canonical_position:number;site?:ResidueSite;protein_atom?:string;ligand_atom?:string};
export type ViewEvidence={label?:string;research?:string;molecule?:string;pose?:string;analysis?:string;method?:string;threshold?:number|null;source?:string};
const noLinks:ContactLine[]=[];
export const digestHex=async(data:ArrayBuffer)=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',data)),v=>v.toString(16).padStart(2,'0')).join('');
export function downloadFile(blob:Blob,name:string){
  const url=URL.createObjectURL(blob),a=document.createElement('a');
  a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1500);
}
export function downloadJson(value:unknown,name:string){downloadFile(new Blob([JSON.stringify(value,null,2)],{type:'application/json'}),name);}
async function verifiedText(path:string,hash:string){
  if(!/^\/(researches|cases)\/[a-zA-Z0-9-]+\//.test(path)||path.includes('..')||/[?#\\]/.test(path))throw Error('Invalid local structure resource');
  const r=await getFile(path);
  if(!/^[a-f\d]{64}$/.test(hash)||r.headers.get('X-Content-SHA256')!==hash)throw Error('Artifact digest mismatch');
  const bytes=await r.arrayBuffer();
  if(bytes.byteLength>16*1024*1024||await digestHex(bytes)!==hash)throw Error('Structure size or digest check failed');
  return new TextDecoder('utf-8',{fatal:true}).decode(bytes);
}
type Props={cameraKey?:string;nativeScope?:NativeViewScope;externalDownload?:boolean;path:string;expected:string;t:Translate;links?:ContactLine[];residues?:number[];active?:number|null;auto?:boolean;sites?:ResidueSite[];selected?:ResidueSite;coordinates?:{path:string;sha:string};evidence?:ViewEvidence;compact?:boolean};
export function CoordinateView(props:Props){
  return <BoundViewer key={[props.path,props.expected,props.coordinates?.sha].join(':')} {...props}/>;
}
function BoundViewer({cameraKey,nativeScope,externalDownload,path,expected,t,links=noLinks,active=null,auto=false,selected,coordinates,evidence,compact}:Props){
  const [requested,setRequested]=useState(auto),[revision,retry]=useState(0);
  const [run,setRun]=useState<MolRuntime|null>(null),[error,setError]=useState(''),[problem,setProblem]=useState('');
  const [mode,setMode]=useState<Mode>('cartoon'),[surface,setSurface]=useState(false),[show,setShow]=useState(true),[view,setView]=useState<View>('whole');
  const [showProtein,setShowProtein]=useState(true),[showLigand,setShowLigand]=useState(true);
  const [receipt,setReceipt]=useState<Record<string,unknown>|null>(null),[busy,setBusy]=useState(false);
  const host=useRef<HTMLDivElement>(null),canvas=useRef<HTMLCanvasElement>(null),current=useRef<MolRuntime|null>(null);
  const fullscreen=useViewerFullscreen(()=>current.current?.plugin.handleResize());
  const [chain,setChain]=useState('');
  const queue=useRef<Promise<void>>(Promise.resolve());
  const selection=selected?JSON.stringify(selected):'',lines=JSON.stringify(links);
  const captureScope=JSON.stringify([path,expected,coordinates?.sha,evidence,selection,active,lines,show,showProtein,showLigand,mode,surface,view]);
  const captureScopeRef=useRef(captureScope);
  useEffect(()=>{captureScopeRef.current=captureScope;setReceipt(null);},[captureScope]);
  const cifPath=coordinates?.path,cifSha=coordinates?.sha;
  useEffect(()=>{
    const ctl=new AbortController();let instance:MolRuntime|undefined;
    setError('');setRun(null);setReceipt(null);
    if(requested)void(async()=>{
      const [mod,pdb,cif]=await Promise.all([import('./mol-runtime'),verifiedText(path,expected),cifPath&&cifSha?verifiedText(cifPath,cifSha):Promise.resolve(null)]);
      if(ctl.signal.aborted||!canvas.current||!host.current)return;
      instance=await mod.startViewer(canvas.current,host.current,cif??pdb,nativeScope??pdb,!!cif||!!nativeScope,evidence?.label||'Protein–ligand complex',ctl.signal,cameraKey);
      if(ctl.signal.aborted){instance.close();return;}current.current=instance;setRun(instance);
    })().catch(e=>{if(!ctl.signal.aborted)setError(e instanceof Error?e.message:'Structure unavailable');});
    return()=>{ctl.abort();current.current=null;instance?.close();};
  },[path,expected,cifPath,cifSha,requested,revision,evidence?.label,cameraKey,nativeScope]);
  function command(fn:(r:MolRuntime)=>Promise<void>){
    const r=current.current;if(!r)return;
    queue.current=queue.current.catch(()=>{}).then(async()=>{if(current.current===r)await fn(r);}).catch(()=>{if(current.current===r)setProblem(t('视图更新失败。','View update failed.'));});
  }
  useEffect(()=>{if(run)command(r=>r.display(mode,surface,showProtein,showLigand));},[run,mode,surface,showProtein,showLigand]);
  useEffect(()=>{if(run)command(r=>r.contacts(show?JSON.parse(lines):[]));},[run,show,lines]);
  useEffect(()=>{if(run){const s=selection?JSON.parse(selection):undefined;const serial=active===null?undefined:(JSON.parse(lines) as ContactLine[]).find(l=>l.canonical_position===active)?.protein_serial;command(r=>r.select(s,serial));if(s||serial)setView('residue');}},[run,selection,active,lines]);
  const focus=(v:View)=>{if(run){run.focus(v);setView(v);setChain('');}};
  const canSave=nativeScope && evidence?.pose && evidence.research && path==='/researches/'+evidence.research+'/cpu/poses/'+evidence.pose+'/coordinates';
  async function capture(saveToReport=false){
    if(!run||busy)return;setBusy(true);setProblem('');setReceipt(null);
    try{
      await queue.current;
      const {uri,width,height,camera}=await run.png(),raw=atob(uri.split(',')[1]),bytes=Uint8Array.from(raw,c=>c.charCodeAt(0)),sha=await digestHex(bytes.buffer);
      if(current.current!==run||captureScopeRef.current!==captureScope)return;
      const meta={...evidence,resource:path,structure_sha256:cifSha||expected,scope_sha256:expected,ligand_instance:run.ligandIdentity,model:nativeScope?.model??1,renderer:'Mol* '+viewerPackage.version,secondary_structure_source:run.secondarySource,view,representation:mode,surface,show_protein:showProtein,show_ligand:showLigand,contact_lines:show?links:[],selected_residue:selected||null,canonical_position:active??selected?.canonical_position??null,camera,width,height,png_sha256:sha,utc:new Date().toISOString(),alignment:'none'};
      if(saveToReport){
        if(!canSave || view==='interactions')return;
        const saved=await post<{id:string}>(path.replace(/\/coordinates$/,'/report-figure'),{
          coordinate_sha256:expected,png_base64:uri.split(',')[1],png_sha256:sha,camera,view,representation:mode,surface,
          receptor:showProtein,ligand:showLigand
        },crypto.randomUUID());
        if(current.current===run && captureScopeRef.current===captureScope)setReceipt({...meta,figure_id:saved.id});
        return;
      }
      setReceipt(meta);downloadFile(new Blob([bytes],{type:'image/png'}),'ASSIGN-'+(evidence?.molecule||'complex')+'-'+view+'-'+sha.slice(0,10)+'.png');
    }catch(e){if(current.current===run)setProblem(e instanceof Error?e.message:'Export failed');}
    finally{if(current.current===run)setBusy(false);}
  }
  return <section ref={fullscreen.node} className={'mol-pane'+(compact?' compact':'')+(fullscreen.fallback?' mol-immersive':'')} aria-label={evidence?.label||t('复合物查看器','Complex viewer')}>
    {!requested&&<button onClick={()=>setRequested(true)}>{t('查看已核验的三维坐标','View verified 3D coordinates')}</button>}
    {requested&&<><div ref={host} className="mol-viewport" onContextMenu={e=>e.preventDefault()}>
      <canvas ref={canvas} data-testid="verified-coordinate-preview" data-state={run?'ready':error?'error':'loading'} aria-label={evidence?.label||'Protein–ligand structure'} />
      {!run&&<div role={error?'alert':'status'} className="mol-status">{error||t('正在载入结构','Loading structure')}{error&&<button onClick={()=>retry(i=>i+1)}>{t('重试','Retry')}</button>}</div>}
    </div>
    <fieldset disabled={!run||busy} className="mol-toolbar">
      <legend className="mol-sr">{t('相机和表示','Camera and representations')}</legend>
      <button type="button" aria-pressed={!chain&&view==='whole'} onClick={()=>focus('whole')}>{t('全景 / 复位','Whole / reset')}</button>
      <button type="button" aria-pressed={!chain&&view==='pocket'} onClick={()=>focus('pocket')}>{t('口袋','Pocket')}</button>
      {links.length>0&&<button type="button" aria-pressed={!chain&&view==='interactions'} onClick={()=>focus('interactions')}>{t('接触特写','Interaction focus')}</button>}
      <button type="button" aria-pressed={!chain&&view==='ligand'} onClick={()=>focus('ligand')}>{t('配体','Ligand')}</button>
      <select aria-label={t('蛋白表示','Protein representation')} value={mode} onChange={e=>setMode(e.target.value as Mode)}><option value="cartoon">Cartoon</option><option value="ball-and-stick">Ball &amp; stick</option><option value="backbone">Backbone</option></select>
      <select aria-label={t('聚焦链','Focus chain')} value={chain} onChange={e=>{setChain(e.target.value);if(e.target.value)run?.focusChain(e.target.value);else focus('whole');}}><option value="">{t('链','Chain')}</option>{run?.chains.map(c=><option key={c} value={c}>{c||'∅'}</option>)}</select>
      <label><input type="checkbox" checked={showProtein} onChange={e=>setShowProtein(e.target.checked)}/>{t('受体','Receptor')}</label>
      <label><input type="checkbox" checked={showLigand} onChange={e=>setShowLigand(e.target.checked)}/>{t('配体显隐','Show ligand')}</label>
      <label><input type="checkbox" checked={surface} onChange={e=>setSurface(e.target.checked)}/>{t('表面','Surface')}</label>
      {links.length>0&&<label><input type="checkbox" checked={show} onChange={e=>setShow(e.target.checked)}/>{t('接触线','Contacts')}</label>}
      <button aria-pressed={fullscreen.active} onClick={()=>void fullscreen.toggle()}>{fullscreen.active?t('退出全屏','Exit fullscreen'):t('全屏查看','Fullscreen view')}</button>
      <button type="button" onClick={()=>void capture()}>{busy?t('正在处理图件…','Preparing figure…'):t('导出 PNG','Export PNG')}</button>
      {canSave && view!=='interactions' && <button type="button" onClick={()=>void capture(true)}>{t('保存当前 3D 视图到报告图件','Save current 3D view to report gallery')}</button>}
    </fieldset>
    {!externalDownload&&error&&path.startsWith('/researches/')&&<a download href={'/api/v1'+(cifPath||path)}>{t('下载结构','Download structure')}</a>}
    {receipt&&<p role="status" className="mol-receipt">PNG · {String(receipt.png_sha256).slice(0,12)}{receipt.figure_id?' · '+t('已存入报告图库，将在第 ⑥ 步类论文报告 Figure 2 中自动引用','Saved to the report gallery for Figure 2 in Step 6'):''}</p>}
    {receipt&&<button type="button" onClick={()=>downloadJson(receipt,'ASSIGN-figure-'+String(receipt.png_sha256).slice(0,12)+'.json')}>{t('下载图件来源','Download figure manifest')}</button>}
    {problem&&<p role="alert">{problem}</p>}</>}
  </section>;
}
