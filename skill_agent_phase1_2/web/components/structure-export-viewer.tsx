'use client';
import {useScientificLabels} from './scientific-labels';
import {useEffect,useRef,useState} from 'react';
import type {PluginContext} from 'molstar/lib/mol-plugin/context';
import {exportResource,exportSha256,type StructureExport} from '@/lib/discovery-workflow';

export default function StructureExportViewer({item,name}:{item:StructureExport;name:string}) {
 const tx=useScientificLabels();

 const parent=useRef<HTMLDivElement>(null),canvas=useRef<HTMLCanvasElement>(null),pluginRef=useRef<PluginContext|null>(null);
 const [state,setState]=useState<'loading'|'ready'|'error'>('loading'),[message,setMessage]=useState('正在读取已登记的 3D 坐标…');
 const url=exportResource(item,'sdf'),sha=exportSha256(item);
 useEffect(()=>{
  const controller=new AbortController();let disposed=false,plugin:PluginContext|undefined;
  setState('loading');setMessage('正在读取并核验已登记的 3D 坐标…');
  async function load(){
   if(!url||!sha||item.status!=='READY_FOR_MANUAL_UPLOAD')throw new Error('结构来源或资格未通过核验，未显示 3D。');
   const [{PluginContext},{DefaultPluginSpec},{PluginConfig}]=await Promise.all([import('molstar/lib/mol-plugin/context'),import('molstar/lib/mol-plugin/spec'),import('molstar/lib/mol-plugin/config')]);
   const response=await fetch(url,{credentials:'same-origin',cache:'no-store',signal:controller.signal});if(!response.ok)throw new Error('本机 SDF 暂时不可读取。');
   const bytes=await response.arrayBuffer(),actual=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),b=>b.toString(16).padStart(2,'0')).join('');
   if(actual!==sha)throw new Error('SDF 文件校验不一致，已停止显示。');
   if(disposed||!parent.current||!canvas.current)return;
   plugin=new PluginContext({...DefaultPluginSpec(),actions:[],config:[[PluginConfig.VolumeStreaming.Enabled,false]]});
   await plugin.init();if(disposed)return;
   if(!await plugin.initViewerAsync(canvas.current,parent.current))throw new Error('当前浏览器无法显示 3D；可下载已核验的 SDF 在本机查看。');
   const data=await plugin.builders.data.rawData({data:new TextDecoder().decode(bytes),label:name+' · 已登记 SDF'});
   const trajectory=await plugin.builders.structure.parseTrajectory(data,'sdf');
   const model=await plugin.builders.structure.createModel(trajectory,{modelIndex:0});
   const structure=await plugin.builders.structure.createStructure(model,{name:'model',params:{}});
   const component=await plugin.builders.structure.tryCreateComponentStatic(structure,'all');
   if(!component||!structure.obj?.data.elementCount)throw new Error('SDF 没有可显示的原子坐标。');
   await plugin.builders.structure.representation.addRepresentation(component,{type:'ball-and-stick',color:'element-symbol'});
   if(disposed)return;
   pluginRef.current=plugin;plugin.managers.camera.reset(undefined,0);setState('ready');setMessage('真实 SDF 已加载 · 拖动旋转，滚轮缩放');
  }
  load().catch(error=>{if(!disposed){setState('error');setMessage(error instanceof Error?error.message:'3D 读取失败。')}}).finally(()=>{if(disposed)plugin?.dispose()});
  return()=>{disposed=true;controller.abort();pluginRef.current=null;plugin?.dispose()};
 },[url,sha,item.status,name]);
 return <div className="structure-export-viewer" data-render-state={state}><p role={state==='error'?'alert':'status'}>{message}</p><div ref={parent} className="molecule-3d"><canvas ref={canvas} aria-label={`${name} 已登记三维分子坐标`}/></div><button type="button" className="research-button" disabled={state!=='ready'} onClick={()=>pluginRef.current?.managers.camera.reset(undefined,0)}>{tx("重置 3D 视角")}</button><p className="research-muted">展示单个已登记构象；不代表实验结构、稳定构象或已验证结合姿势。SDF 下载是无需 WebGL 的备选方式。</p></div>;
}
