'use client';
import {useViewerFullscreen} from './local-science/viewer-fullscreen';
import {useEffect,useRef,useState} from 'react';
import type {PluginContext} from 'molstar/lib/mol-plugin/context';
import type {Structure} from 'molstar/lib/mol-model/structure';
import type {Color} from 'molstar/lib/mol-util/color';
import {residueKey,validatedFocus,type MappedResidue} from '@/lib/structure-selection';
import {api,mutate} from '@/lib/platform-api';
import {artifactUrl} from '@/lib/research-views';
import {molecularExportScope,type ExportBinding} from '@/lib/molecular-export';
const noResidues:readonly MappedResidue[]=[];
type Runtime={plugin:PluginContext;structure:Structure;proteinRef?:string;refs:Record<string,string>;alive:boolean;queue:Promise<void>;selectedResidue?:MappedResidue|null;visibility:(ref:string,hidden:boolean)=>void};
type ExportItem={id:string;format:string;sha256:string;url:string};
export default function Molecule3D({url,focus,residues=noResidues,structureSha256,mappingManifestSha256,exportBinding,structureLabel='Historical selected affinity crop'}:{url:string;focus?:MappedResidue|null;residues?:readonly MappedResidue[];structureSha256?:string;mappingManifestSha256?:string;exportBinding?:ExportBinding;structureLabel?:string}){
 const parent=useRef<HTMLDivElement>(null),canvas=useRef<HTMLCanvasElement>(null),[runtime,setRuntime]=useState<Runtime|null>(null),[status,setStatus]=useState('正在加载本机结构…'),[selectionStatus,setSelectionStatus]=useState(''),[proteinMode,setProteinMode]=useState<'cartoon'|'ball-and-stick'|'hidden'>('cartoon'),[ligandVisible,setLigandVisible]=useState(true),[surfaceVisible,setSurfaceVisible]=useState(false),[refocus,setRefocus]=useState(0);
 const [exportBusy,setExportBusy]=useState(false),[exportError,setExportError]=useState(''),[exports,setExports]=useState<ExportItem[]>([]);
 useEffect(()=>{
  let disposed=false,plugin:PluginContext|undefined,loaded:Runtime|undefined;
  const controller=new AbortController();setRuntime(null);setStatus('正在加载本机结构…');setSelectionStatus('');setExportBusy(false);setExportError('');setExports([]);
  async function load(){
   if(!/^\/api\/v1\/artifacts\/[a-f0-9-]+\/download$/.test(url))throw new Error('仅允许本机 Artifact');
   const [{PluginContext},{DefaultPluginSpec},{PluginConfig},{setSubtreeVisibility}]=await Promise.all([import('molstar/lib/mol-plugin/context'),import('molstar/lib/mol-plugin/spec'),import('molstar/lib/mol-plugin/config'),import('molstar/lib/mol-plugin/behavior/static/state')]);
   if(disposed||!canvas.current||!parent.current)return;
   plugin=new PluginContext({...DefaultPluginSpec(),actions:[],config:[[PluginConfig.VolumeStreaming.Enabled,false]]});
   await plugin.init();if(disposed){plugin.dispose();return}
   if(!await plugin.initViewerAsync(canvas.current,parent.current))throw new Error('WebGL 不可用，可下载 PDB 在本机查看');
   const response=await fetch(url,{credentials:'same-origin',signal:controller.signal});if(!response.ok)throw new Error('结构 Artifact 无法读取');
   const bytes=await response.arrayBuffer();if(disposed)return;
   if(structureSha256){const actual=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),b=>b.toString(16).padStart(2,'0')).join('');if(actual!==structureSha256)throw new Error('结构 Artifact SHA256 不匹配，未显示结构')}
   const data=await plugin.builders.data.rawData({data:new TextDecoder().decode(bytes),label:structureLabel});
   const trajectory=await plugin.builders.structure.parseTrajectory(data,'pdb');
   const model=await plugin.builders.structure.createModel(trajectory);
   const structure=await plugin.builders.structure.createStructure(model,{name:'model',params:{}});
   if(!structure.obj?.data)throw new Error('结构解析为空');
   const protein=await plugin.builders.structure.tryCreateComponentStatic(structure,'protein',{label:structureLabel+' · protein'});
   const ligand=await plugin.builders.structure.tryCreateComponentStatic(structure,'ligand',{label:structureLabel+' · ligand'});
   const refs:Record<string,string>={};
   if(protein){const representation=await plugin.builders.structure.representation.addRepresentation(protein,{type:'cartoon',color:'uniform',colorParams:{value:0x147D83 as Color}});refs.cartoon=representation.ref}
   if(ligand){const representation=await plugin.builders.structure.representation.addRepresentation(ligand,{type:'ball-and-stick',color:'element-symbol'});refs.ligand=representation.ref}
   if(disposed)return;
   const currentPlugin=plugin;loaded={plugin,structure:structure.obj.data,proteinRef:protein?.ref,refs,alive:true,queue:Promise.resolve(),visibility:(ref,hidden)=>setSubtreeVisibility(currentPlugin.state.data,ref,hidden)};
   setRuntime(loaded);plugin.managers.camera.reset(undefined,0);setStatus('本机结构已加载 · 拖动旋转，滚轮缩放；计算预测，非实验结构');
  }
  load().catch(e=>{if(!disposed)setStatus(e instanceof Error?e.message:String(e))});
  return()=>{disposed=true;if(loaded)loaded.alive=false;controller.abort();plugin?.dispose()};
 },[url,structureSha256,structureLabel]);
 useEffect(()=>{
  if(!runtime||!runtime.alive)return;let cancelled=false;
  runtime.queue=runtime.queue.catch(()=>undefined).then(async()=>{
   if(cancelled||!runtime.alive)return;
   if(proteinMode==='ball-and-stick'&&!runtime.refs['ball-and-stick']&&runtime.proteinRef){const rep=await runtime.plugin.builders.structure.representation.addRepresentation(runtime.proteinRef,{type:'ball-and-stick',color:'element-symbol'});runtime.refs['ball-and-stick']=rep.ref}
   if(surfaceVisible&&!runtime.refs.surface&&runtime.proteinRef){const rep=await runtime.plugin.builders.structure.representation.addRepresentation(runtime.proteinRef,{type:'molecular-surface',typeParams:{alpha:0.24},color:'uniform',colorParams:{value:0x147D83 as Color}});runtime.refs.surface=rep.ref}
   if(!runtime.alive)return;
   for(const [kind,ref] of Object.entries(runtime.refs))runtime.visibility(ref,kind==='ligand'?!ligandVisible:kind==='surface'?!surfaceVisible:kind!==proteinMode);
  }).catch(e=>{if(!cancelled&&runtime.alive)setStatus(`显示方式切换失败：${e instanceof Error?e.message:String(e)}`)});
  return()=>{cancelled=true};
 },[runtime,proteinMode,ligandVisible,surfaceVisible]);
 useEffect(()=>{
  if(!runtime||!runtime.alive)return;let cancelled=false;
  // Clear first: missing or mismatched keys must never retain an old highlight.
  runtime.plugin.managers.interactivity.lociHighlights.clearHighlights();
  runtime.plugin.managers.interactivity.lociSelects.deselectAll();
  runtime.selectedResidue=null;
  const exact=validatedFocus(focus,residues,structureSha256,mappingManifestSha256);
  if(!exact){setSelectionStatus(focus?'所选残基未通过完整映射键核验；未高亮任何残基。':'未选中残基。缺失位置不会自动映射到相邻残基。');return}
  async function highlight(){
   const {exactResidueLoci}=await import('@/lib/molstar-selection');
   if(cancelled||!runtime?.alive)return;
   const loci=exactResidueLoci(runtime.structure,exact!);
   if(cancelled||!runtime.alive)return;
   if(!loci){setSelectionStatus('此裁剪结构中没有唯一且完全匹配的残基，未高亮。');return}
   runtime.plugin.managers.interactivity.lociSelects.selectOnly({loci},false);
   runtime.plugin.managers.interactivity.lociHighlights.highlightOnly({loci},false);
   runtime.plugin.managers.camera.focusLoci(loci,{durationMs:0,minRadius:8,extraRadius:4});
   runtime.selectedResidue=exact;
   setSelectionStatus(`已定位 ${exact!.accession} ${exact!.residue_name}${exact!.canonical_position} · construct ${exact!.construct_position} · model ${exact!.model_id} · chain ${exact!.chain} · auth ${exact!.auth_seq_id}${exact!.insertion_code||''}`);
  }
  highlight().catch(e=>{if(!cancelled&&runtime.alive)setSelectionStatus(`残基定位失败：${e instanceof Error?e.message:String(e)}`)});
  return()=>{cancelled=true};
 },[runtime,focus,residues,structureSha256,mappingManifestSha256,refocus]);
 async function exportViewport(){
  if(!runtime?.alive||!exportBinding||!structureSha256||!mappingManifestSha256)return;
  const screenshot=runtime.plugin.helpers.viewportScreenshot,canvas3d=runtime.plugin.canvas3d;
  if(!screenshot||!canvas3d||typeof screenshot.getImageDataUri!=='function'){setExportError('当前 Molstar 视口截图接口不可用；已阻止导出。');return}
  setExportBusy(true);setExportError('');setExports([]);
  const previous=screenshot.values,previousCrop=screenshot.behaviors.relativeCrop.value,previousCropParams=screenshot.behaviors.cropParams.value;
  try{
   await runtime.queue;if(!runtime.alive)return;
   await new Promise<void>(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve())));
   const run=await api<{research_id:string}>(`/runs/${encodeURIComponent(exportBinding.runId)}`);
   if(!runtime.alive)return;
   const rawWidth=canvas3d.webgl.gl.drawingBufferWidth,rawHeight=canvas3d.webgl.gl.drawingBufferHeight;
   if(rawWidth<64||rawHeight<64)throw new Error('当前视口尺寸无效，未导出。');
   const scale=Math.min(1,1600/rawWidth,1200/rawHeight),width=Math.round(rawWidth*scale),height=Math.round(rawHeight*scale);
   if(width<64||height<64)throw new Error('当前视口比例超出导出范围，未导出。');
   const cameraBefore=canvas3d.camera.getSnapshot(),focusedBefore=runtime.selectedResidue??null,visible=(kind:string)=>!!runtime.refs[kind]&&!runtime.plugin.state.data.cells.get(runtime.refs[kind])?.state.isHidden;
   const representation={protein:visible('cartoon')?'cartoon':visible('ball-and-stick')?'ball-and-stick':'hidden',ligand:visible('ligand'),surface:visible('surface'),surface_alpha:0.24,background:canvas3d.props.renderer.backgroundColor,transparent:canvas3d.props.transparentBackground};
   screenshot.behaviors.values.next({...previous,resolution:{name:'custom',params:{width,height}},format:{name:'png',params:{}},transparent:canvas3d.props.transparentBackground});
   screenshot.behaviors.cropParams.next({...previousCropParams,auto:false});screenshot.resetCrop();
   const png=await screenshot.getImageDataUri();
   if(!runtime.alive)return;
   if(JSON.stringify(cameraBefore)!==JSON.stringify(canvas3d.camera.getSnapshot()))throw new Error('截图期间相机发生变化，请固定视角后重试。');
   if((focusedBefore?residueKey(focusedBefore):'')!==(runtime.selectedResidue?residueKey(runtime.selectedResidue):''))throw new Error('截图期间所选残基发生变化，请重试。');
   if(!png.startsWith('data:image/png;base64,'))throw new Error('Molstar 未返回 PNG 实际截图，已阻止导出。');
   const encoded=png.slice('data:image/png;base64,'.length);
   if(encoded.length>2796204)throw new Error('实际 PNG 超过本机 2 MiB 限制，请缩小视口后重试。');
   const result=await mutate<{items:ExportItem[]}>(`/runs/${encodeURIComponent(exportBinding.runId)}/molecular-views/export`,{research_id:run.research_id,structure_artifact_id:exportBinding.structureArtifactId,mapping_artifact_id:exportBinding.mappingArtifactId,structure_sha256:structureSha256,mapping_manifest_sha256:mappingManifestSha256,molecule_id:exportBinding.moleculeId,seed:exportBinding.seed,...molecularExportScope(exportBinding),frame_source:'MOLSTAR_5.13.1_VIEWPORT_SCREENSHOT',png_base64:encoded,camera:cameraBefore,representation,focused_residue:focusedBefore});
   if(runtime.alive)setExports(result.items);
  }catch(error){if(runtime.alive)setExportError(error instanceof Error?error.message:String(error))}
  finally{if(runtime.alive){screenshot.behaviors.values.next(previous);screenshot.behaviors.cropParams.next(previousCropParams);screenshot.behaviors.relativeCrop.next(previousCrop);setExportBusy(false)}}
 }
 const [cameraMode,setCameraMode]=useState('whole');
 const full=useViewerFullscreen(()=>runtime?.plugin.handleResize());
 return <section ref={full.node} className={full.fallback?'mol-immersive':''}><button type="button" aria-pressed={full.active} onClick={()=>void full.toggle()}>{full.active?'退出全屏':'全屏查看'}</button><p role="status">{status}</p><fieldset disabled={exportBusy} style={{border:0,padding:0,margin:0}}><div className="platform-actions" aria-label="结构显示控制"><label>蛋白显示<select aria-label="蛋白显示方式" value={proteinMode} disabled={!runtime} onChange={e=>setProteinMode(e.target.value as typeof proteinMode)}><option value="cartoon">Cartoon</option><option value="ball-and-stick">Ball & stick</option><option value="hidden">隐藏蛋白</option></select></label><label style={{display:'flex',alignItems:'center',gap:8}}><input style={{width:18,minHeight:18,height:18,padding:0,margin:0}} type="checkbox" aria-label="显示配体" checked={ligandVisible} disabled={!runtime?.refs.ligand} onChange={e=>setLigandVisible(e.target.checked)}/> 显示配体</label><label style={{display:'flex',alignItems:'center',gap:8}}><input style={{width:18,minHeight:18,height:18,padding:0,margin:0}} type="checkbox" aria-label="显示分子表面" checked={surfaceVisible} disabled={!runtime?.proteinRef} onChange={e=>setSurfaceVisible(e.target.checked)}/> 半透明分子表面</label><button className="button" disabled={!runtime} aria-pressed={cameraMode==='whole'} onClick={()=>{runtime?.plugin.managers.camera.reset(undefined,0);setCameraMode('whole');}}>重置视角</button><button className="button" disabled={!runtime||!validatedFocus(focus,residues,structureSha256,mappingManifestSha256)} aria-pressed={cameraMode==='residue'} onClick={()=>{setRefocus(v=>v+1);setCameraMode('residue');}}>定位所选残基</button></div></fieldset><p role="status" aria-live="polite">{selectionStatus}</p><div ref={parent} className="molecule-3d" style={{pointerEvents:exportBusy?'none':undefined}}><canvas ref={canvas} aria-label={structureLabel}/></div><div className="platform-actions"><button className="button" disabled={exportBusy||!runtime||!exportBinding?.mappingArtifactId||!exportBinding?.structureArtifactId||!structureSha256||!mappingManifestSha256} onClick={exportViewport}>{exportBusy?'正在捕获实际视口…':'导出当前三维视图 PNG / PDF'}</button></div><p className="muted">导出真实 Molstar 栅格视图与相机/显示状态。PDF 嵌入同一 PNG，不宣称分子矢量图。</p>{exportError?<p role="alert">{exportError}</p>:null}{exports.length?<ul className="platform-artifacts" aria-label="分子视图导出文件">{exports.map(item=><li key={item.id}>{artifactUrl(item.url)?<a href={artifactUrl(item.url)!} download>{item.format.toUpperCase()}</a>:<span>下载地址未通过核验</span>}<code>SHA256 {item.sha256}</code></li>)}</ul>:null}</section>;
}
