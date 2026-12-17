import {PluginContext} from 'molstar/lib/mol-plugin/context';
import {DefaultPluginSpec} from 'molstar/lib/mol-plugin/spec';
import {PluginConfig} from 'molstar/lib/mol-plugin/config';
import {Structure, StructureElement, StructureProperties as P, Unit} from 'molstar/lib/mol-model/structure';
import {OrderedSet} from 'molstar/lib/mol-data/int';
import {setSubtreeVisibility} from 'molstar/lib/mol-plugin/behavior/static/state';
import {Color} from 'molstar/lib/mol-util/color';

import type {Camera} from 'molstar/lib/mol-canvas3d/camera';
import type {ContactLine, ResidueSite} from './coordinate-view';

export type Mode = 'cartoon'|'ball-and-stick'|'backbone';
export type View = 'whole'|'pocket'|'ligand'|'residue'|'interactions';

/** View-only state, keyed by the authorized input/frame digest; never persisted to the study. */
function retainCamera(plugin:PluginContext, host:HTMLDivElement, key?:string){
  const resize=new ResizeObserver(()=>plugin.handleResize());
  resize.observe(host);
  plugin.handleResize();
  if(!key)return ()=>resize.disconnect();
  const camera=plugin.canvas3d!.camera, storage='assign/m21/camera/'+key;
  try{
    const value=JSON.parse(localStorage.getItem(storage)||'null') as Camera.Snapshot|null;
    const vector=(x:unknown)=>Array.isArray(x)&&x.length===3&&x.every(Number.isFinite);
    if(value&&vector(value.position)&&vector(value.target)&&vector(value.up)&&Number.isFinite(value.radius)&&value.radius>0){
      plugin.canvas3d!.requestCameraReset({snapshot:value,durationMs:0});
    }
  }catch{/* A restricted browser session can still display the current structure. */}
  const save=()=>{try{localStorage.setItem(storage,JSON.stringify(camera.getSnapshot()));}catch{/* Budgeted local preference. */}};
  window.addEventListener('pagehide',save);
  return ()=>{save();window.removeEventListener('pagehide',save);resize.disconnect();};
}

/** The reviewed PDB view supplies the exact instance scope when rendering the deposited mmCIF. */
function identity(text:string) {
  const protein=new Set<string>(), ligand=new Set<string>();
  let models=0;
  for(const line of text.split(/\r?\n/)){
    if(line.startsWith('MODEL '))models++;
    const group=line.slice(0,6).trim();
    if(group!=='ATOM'&&group!=='HETATM')continue;
    const name=line.slice(17,20).trim();
    if(['HOH','DOD','WAT'].includes(name))continue;
    const chain=line.slice(21,22).trim(), num=Number(line.slice(22,26)), ins=line.slice(26,27).trim();
    if(!Number.isInteger(num))throw Error('Invalid author residue number');
    const key=JSON.stringify([chain,num,ins,name]);
    (group==='ATOM'?protein:ligand).add(key);
  }
  if(models>1||!protein.size||ligand.size!==1)throw Error('A unique reviewed ligand instance and receptor are required');
  return {protein,ligand:[...ligand][0]};
}
export type NativeViewScope = {model:number; ligand:{chain:string;auth_seq_id:number;insertion_code:string;resname:string}; receptor_sites:[string,number,string][]};
type Atom = {serial:number; index:number; chain:string; number:number; ins:string; name:string; key:string; atom:string; alt:string; unit:Unit.Atomic};
function loci(s:Structure, atoms:Atom[]){
  const groups=new Map<Unit.Atomic,number[]>();
  for(const a of atoms){const list=groups.get(a.unit)||[];list.push(a.index);groups.set(a.unit,list);}
  return StructureElement.Loci(s,[...groups].map(([unit,indices])=>({unit,indices:OrderedSet.ofSortedArray(indices as StructureElement.UnitIndex[])})));
}
/** The original-view selection uses the exact registered model, instance and mapped receptor sites. */
export function originalAtomSelection(s:Structure,inputScope:string|NativeViewScope){
  const native=typeof inputScope==='string'?undefined:inputScope;
  const scope=typeof inputScope==='string'?identity(inputScope):{
    protein:new Set(inputScope.receptor_sites.map(site=>JSON.stringify(site))),
    ligand:JSON.stringify([inputScope.ligand.chain,inputScope.ligand.auth_seq_id,inputScope.ligand.insertion_code,inputScope.ligand.resname])
  };
  if(native&&s.models[0]?.modelNum!==native.model)throw Error('Registered native model mismatch');
  const protein:Atom[]=[],ligand:Atom[]=[];
  for(const unit of s.units){
    if(!Unit.isAtomic(unit))continue;
    const at=StructureElement.Location.create(s,unit);
    for(let i=0;i<unit.elements.length;i++){
      at.element=unit.elements[i];
      const chain=P.chain.auth_asym_id(at),number=P.residue.auth_seq_id(at),ins=P.residue.pdbx_PDB_ins_code(at),name=P.atom.auth_comp_id(at);
      const residueName=native?P.atom.label_comp_id(at):name;
      if(native&&P.atom.occupancy(at)<=0)continue;
      const key=JSON.stringify([chain,number,ins,residueName]);
      const site=native?JSON.stringify([chain,number,ins]):key;
      if(key!==scope.ligand&&!scope.protein.has(site))continue;
      if(native&&P.residue.group_PDB(at)!==(key===scope.ligand?'HETATM':'ATOM'))continue;
      const entry={chain,number,ins,name,key,atom:P.atom.auth_atom_id(at),alt:P.atom.label_alt_id(at),serial:P.atom.id(at),index:i,unit};
      (key===scope.ligand?ligand:protein).push(entry);
    }
  }
  if(!ligand.length||!protein.length)throw Error('Reviewed ligand or receptor instance missing in source');
  return {protein,ligand,ligandIdentity:JSON.parse(scope.ligand) as [string,number,string,string]};
}
export async function startViewer(canvas:HTMLCanvasElement, host:HTMLDivElement, source:string, inputScope:string|NativeViewScope, cif:boolean, label:string, signal:AbortSignal, cameraKey?:string){
  const plugin=new PluginContext({...DefaultPluginSpec(),actions:[],config:[[PluginConfig.VolumeStreaming.Enabled,false]]});
  let disposed=false;
  let releaseView:(()=>void)|undefined;
  function check(){if(disposed||signal.aborted)throw Error('Viewer closed');}
  const close=()=>{if(!disposed){disposed=true;releaseView?.();plugin.dispose();}};
  try{
    await plugin.init();check();
    if(!await plugin.initViewerAsync(canvas,host))throw Error('WebGL unavailable');
    check();
    plugin.canvas3d!.setProps({renderer:{backgroundColor:Color(0xffffff)},transparentBackground:false,cameraResetDurationMs:0});
    const raw=await plugin.builders.data.rawData({data:source,label});
    const tr=await plugin.builders.structure.parseTrajectory(raw,cif?'mmcif':'pdb');
    if(tr.obj?.data.frameCount!==1)throw Error('Expected one reviewed model');
    const model=await plugin.builders.structure.createModel(tr);
    const root=await plugin.builders.structure.createStructure(model,{name:'model',params:{}});
    const s=root.obj?.data;
    if(!s)throw Error('Empty structure');
    const {protein,ligand,ligandIdentity}=originalAtomSelection(s,inputScope);
    const build=plugin.builders.structure;
    async function component(name:string,atoms:Atom[]){
      return build.tryCreateComponent(root,{type:{name:'bundle',params:StructureElement.Bundle.fromLoci(loci(s!,atoms))},nullIfEmpty:true,label:name},name);
    }
    const prot=await component('Reviewed receptor',protein),lig=await component('Reviewed ligand',ligand);
    if(!prot||!lig)throw Error('Empty receptor or ligand selection');
    const reps=new Map<string,string>();
    const teal=Color(0x44959b);
    const proteinRep=async(mode:Mode|'molecular-surface')=>{
      if(!reps.has(mode)){
        const r=await build.representation.addRepresentation(prot,{type:mode,color:'uniform',colorParams:{value:teal},typeParams:mode==='molecular-surface'?{alpha:0.19}:{}});
        reps.set(mode,r.ref);
      }
    };
    await proteinRep('cartoon');
    const translucent=await build.representation.addRepresentation(prot,{type:'cartoon',color:'uniform',colorParams:{value:teal},typeParams:{alpha:0.23}});
    setSubtreeVisibility(plugin.state.data,translucent.ref,true);
    const ligandRep=await build.representation.addRepresentation(lig,{type:'ball-and-stick',color:'element-symbol',colorParams:{carbonColor:{name:'uniform',params:{value:Color(0xc96c20)}}}});
    check();
    const L=loci(s,ligand),all=loci(s,[...protein,...ligand]);
    let selected:Atom[]=[], marked:string|undefined, pocketRef:string|undefined, distances:string[]=[], cameraView:View='whole',proteinMode:Mode='cartoon',surfaceEnabled=false,proteinVisible=true,ligandVisible=true;
    const sync=()=>{
      const pocket=cameraView!=='whole';
      for(const [kind,ref] of reps)setSubtreeVisibility(plugin.state.data,ref,!proteinVisible||(kind==='molecular-surface'?!surfaceEnabled:kind!==proteinMode||(kind==='cartoon'&&pocket)));
      setSubtreeVisibility(plugin.state.data,translucent.ref,!proteinVisible||proteinMode!=='cartoon'||!pocket);
      setSubtreeVisibility(plugin.state.data,ligandRep.ref,!ligandVisible);
      if(marked)setSubtreeVisibility(plugin.state.data,marked,!proteinVisible);
      if(pocketRef)setSubtreeVisibility(plugin.state.data,pocketRef,!proteinVisible||!pocket);
    };
    const focus=(v:View)=>{
      cameraView=v;sync();
      const target=v==='whole'?all:v==='residue'&&selected.length?loci(s,selected):L;
      plugin.managers.camera.focusLoci(target,{durationMs:0,minRadius:v==='pocket'?11:v==='interactions'?9:5,extraRadius:v==='pocket'?3:v==='interactions'?2:0});
    };
    focus('whole');
    releaseView=retainCamera(plugin,host,cameraKey);
    return {
      close,focus,plugin,chains:[...new Set(protein.map(a=>a.chain))],atomCount:protein.length+ligand.length,
      ligandIdentity,
      secondarySource:model.obj?.data.properties.structAsymMap && (/^(HELIX |SHEET )/m.test(source)||/_struct_conf\.conf_type_id/.test(source)||/_struct_sheet_range\./.test(source))?'Deposited annotations / Mol* secondary structure assignment':'Mol* secondary structure assignment',
      async display(mode:Mode,surface:boolean,showProtein=true,showLigand=true){
        check();await proteinRep(mode);if(surface)await proteinRep('molecular-surface');check();
        proteinMode=mode;surfaceEnabled=surface;proteinVisible=showProtein;ligandVisible=showLigand;sync();
      },
      focusChain(chain:string){const a=protein.filter(x=>x.chain===chain);if(a.length)plugin.managers.camera.focusLoci(loci(s,a),{durationMs:0});},
      async select(site?:ResidueSite,serial?:number){
        check();if(marked){await plugin.build().delete(marked).commit();marked=undefined;}
        plugin.managers.interactivity.lociHighlights.clearHighlights();selected=[];
        const target=site||protein.find(a=>a.serial===serial);
        if(!target)return;
        const exact='auth_seq_id' in target?{chain:target.chain,number:target.auth_seq_id,ins:target.insertion_code}:target;
        selected=protein.filter(a=>a.chain===exact.chain&&a.number===exact.number&&a.ins===exact.ins);
        if(new Set(selected.map(a=>a.unit.id+':'+a.key)).size!==1){selected=[];return;}
        const mark=await component('Selected residue',selected);
        if(mark){marked=mark.ref;await build.representation.addRepresentation(mark,{type:'ball-and-stick',color:'element-symbol',colorParams:{carbonColor:{name:'uniform',params:{value:Color(0x526ca8)}}}});}
        check();focus('residue');
      },
      async contacts(rows:ContactLine[]){
        check();if(pocketRef||distances.length){const update=plugin.build();for(const ref of distances)update.delete(ref);if(pocketRef)update.delete(pocketRef);await update.commit();distances=[];pocketRef=undefined;}
        const pocketSites=new Set<string>();
        for(const row of rows){
          const pa=protein.filter(a=>row.site ? a.chain===row.site.chain && a.number===row.site.auth_seq_id && a.ins===row.site.insertion_code && a.atom===row.protein_atom : a.serial===row.protein_serial),la=ligand.filter(a=>row.site ? a.atom===row.ligand_atom : a.serial===row.ligand_serial);
          if(pa.length!==1||la.length!==1)continue;
          pocketSites.add(pa[0].key);
          const d=await plugin.managers.structure.measurement.addDistance(loci(s,pa),loci(s,la),{visualParams:{visuals:['lines'],linesColor:Color(0x814582)}});
          if(d)distances.push(d.selection.ref);
          check();
        }
        if(pocketSites.size){
          const pocket=await component('Evidence-linked residue side chains',protein.filter(a=>pocketSites.has(a.key)));
          if(pocket){pocketRef=pocket.ref;await build.representation.addRepresentation(pocket,{type:'ball-and-stick',typeParams:{sizeFactor:0.12},color:'element-symbol',colorParams:{carbonColor:{name:'uniform',params:{value:Color(0x71acaa)}}}});sync();}
        }
      },
      png:()=>capturePng(plugin,check,()=>disposed)
    };
  }catch(e){close();throw e;}
}
async function capturePng(plugin:PluginContext,check:()=>void,isDisposed:()=>boolean){
  check();const shot=plugin.helpers.viewportScreenshot,view=plugin.canvas3d!;
  if(!shot)throw Error('PNG export unavailable');
  const camera=view.camera.getSnapshot(),w=view.webgl.gl.drawingBufferWidth,h=view.webgl.gl.drawingBufferHeight;
  if(!w||!h)throw Error('Empty WebGL viewport');
  const width=3200,height=2500;
  const previous=shot.values,crop=shot.behaviors.relativeCrop.value,cropParams=shot.behaviors.cropParams.value;
  try{
    shot.behaviors.values.next({...previous,resolution:{name:'custom',params:{width,height}},format:{name:'png',params:{}},transparent:false});
    shot.behaviors.cropParams.next({...cropParams,auto:false});shot.resetCrop();
    const uri=await shot.getImageDataUri();check();
    if(JSON.stringify(camera)!==JSON.stringify(view.camera.getSnapshot()))throw Error('Camera changed during export');
    return {uri,width,height,camera};
  }finally{if(!isDisposed()){shot.behaviors.values.next(previous);shot.behaviors.cropParams.next(cropParams);shot.behaviors.relativeCrop.next(crop);}}
}
/** Show all deposited atomic coordinates. This view makes no reviewed-instance or affinity-pose assertion. */
export async function startOriginalViewer(canvas:HTMLCanvasElement,host:HTMLDivElement,source:string,label:string,signal:AbortSignal,cameraKey:string){
  const plugin=new PluginContext({...DefaultPluginSpec(),actions:[],config:[[PluginConfig.VolumeStreaming.Enabled,false]]});
  let disposed=false,release:(()=>void)|undefined;
  const close=()=>{if(disposed)return;disposed=true;release?.();plugin.dispose();};
  const check=()=>{if(signal.aborted)throw Error('Viewer closed');};
  try{
    await plugin.init();check();
    if(!await plugin.initViewerAsync(canvas,host))throw Error('WebGL unavailable');
    check();plugin.canvas3d!.setProps({renderer:{backgroundColor:Color(0xffffff)},transparentBackground:false,cameraResetDurationMs:0});
    const build=plugin.builders.structure;
    const raw=await plugin.builders.data.rawData({data:source,label});
    const tr=await build.parseTrajectory(raw,'mmcif');check();
    if(tr.obj?.data.frameCount!==1)throw Error('A single registered model is required');
    const model=await build.createModel(tr),root=await build.createStructure(model,{name:'model',params:{}});
    const structure=root.obj?.data;
    if(!structure||!structure.elementCount)throw Error('Empty registered coordinates');
    // Retain the entire original model. An unqualified ligand receives no inferred pocket or contact role.
    const polymer=await build.tryCreateComponentStatic(root,'polymer');
    const reps=new Map<Mode|'molecular-surface',string>();
    if(polymer)reps.set('cartoon',(await build.representation.addRepresentation(polymer,{type:'cartoon',color:'chain-id'})).ref);
    const nonPolymer=await build.tryCreateComponentStatic(root,'non-standard');
    const depositedLigands=await build.tryCreateComponentStatic(root,'ligand');
    for(const part of [nonPolymer,depositedLigands]){
      if(part)await build.representation.addRepresentation(part,{type:'ball-and-stick',color:'element-symbol'});
    }
    if(!polymer&&!nonPolymer&&!depositedLigands){
      const all=await build.tryCreateComponentStatic(root,'all');
      if(!all)throw Error('No displayable original atoms');
      await build.representation.addRepresentation(all,{type:'spacefill',color:'element-symbol'});
    }
    check();plugin.managers.camera.focusLoci(Structure.Loci(structure),{durationMs:0});
    release=retainCamera(plugin,host,cameraKey);
    const lig=depositedLigands?.obj?.data;
    return {close,hasLigand:!!lig,resize:()=>plugin.handleResize(),png:()=>capturePng(plugin,check,()=>disposed),
      focus(v:'whole'|'pocket'|'ligand'){
        check();plugin.managers.camera.focusLoci(Structure.Loci(v==='whole'||!lig?structure:lig),{durationMs:0,minRadius:v==='pocket'?12:4,extraRadius:v==='pocket'?3:0});
      },
      async display(mode:Mode,receptor:boolean,ligand:boolean,surface:boolean){
        check();
        if(polymer&&!reps.has(mode))reps.set(mode,(await build.representation.addRepresentation(polymer,{type:mode,color:'chain-id'})).ref);
        if(polymer&&surface&&!reps.has('molecular-surface'))reps.set('molecular-surface',(await build.representation.addRepresentation(polymer,{type:'molecular-surface',typeParams:{alpha:.17},color:'chain-id'})).ref);
        check();for(const [type,ref] of reps)setSubtreeVisibility(plugin.state.data,ref,type==='molecular-surface'?!surface||!receptor:type!==mode||!receptor);
        for(const part of [nonPolymer,depositedLigands])if(part)setSubtreeVisibility(plugin.state.data,part.ref,!ligand);
      }
    };
  }catch(error){close();throw error;}
}
export type MolRuntime=Awaited<ReturnType<typeof startViewer>>;

export type OverlayVisibility={protein:boolean;ligand:boolean;surface:boolean};
export type OverlaySource={
  id:string;label:string;coordinates:string;color:number;model:number;sites:[string,number,string,number][];
  ligand:{chain:string;auth_seq_id:number;insertion_code:string;resname:string};anchor:boolean
};
export async function startOverlayViewer(canvas:HTMLCanvasElement,host:HTMLDivElement,sources:OverlaySource[],signal:AbortSignal,cameraKey?:string){
  const plugin=new PluginContext({...DefaultPluginSpec(),actions:[],config:[[PluginConfig.VolumeStreaming.Enabled,false]]});
  let disposed=false;
  let releaseView:(()=>void)|undefined;
  const check=()=>{if(disposed||signal.aborted)throw Error('Viewer closed');};
  const close=()=>{if(!disposed){disposed=true;releaseView?.();plugin.dispose();}};
  try{
    await plugin.init();check();
    if(!await plugin.initViewerAsync(canvas,host))throw Error('WebGL unavailable');
    plugin.canvas3d!.setProps({renderer:{backgroundColor:Color(0xffffff)},transparentBackground:false,cameraResetDurationMs:0});
    const build=plugin.builders.structure;
    async function member(input:OverlaySource){
      check();
      const raw=await plugin.builders.data.rawData({data:input.coordinates,label:input.label});
      const tr=await build.parseTrajectory(raw,'mmcif');check();
      const model=await build.createModel(tr,{modelIndex:0});
      if(model.obj?.data.modelNum!==input.model)throw Error('Coordinate model does not match the scientific frame');
      const root=await build.createStructure(model,{name:'model',params:{}});
      const s=root.obj?.data;
      if(!s)throw Error('Empty frame member');
      const sites=new Map(input.sites.map(([ch,n,ins,pos])=>[JSON.stringify([ch,n,ins]),pos]));
      const ligand:Atom[]=[],protein:Atom[]=[],byPos=new Map<number,Atom[]>();
      for(const unit of s.units){
        if(!Unit.isAtomic(unit))continue;
        const loc=StructureElement.Location.create(s,unit);
        for(let i=0;i<unit.elements.length;i++){
          loc.element=unit.elements[i];
          const chain=P.chain.auth_asym_id(loc),number=P.residue.auth_seq_id(loc),ins=P.residue.pdbx_PDB_ins_code(loc),name=P.atom.auth_comp_id(loc);
          const key=JSON.stringify([chain,number,ins]),pos=sites.get(key),li=input.ligand;
          const isLigand=chain===li.chain&&number===li.auth_seq_id&&ins===li.insertion_code&&li.resname===name;
          if(!isLigand&&pos===undefined)continue;
          const atom={chain,number,ins,name,key,atom:P.atom.auth_atom_id(loc),alt:P.atom.label_alt_id(loc),serial:P.atom.id(loc),index:i,unit};
          if(isLigand){ligand.push(atom);continue;}
          protein.push(atom);
          if(pos!==undefined){const group=byPos.get(pos)||[];group.push(atom);byPos.set(pos,group);}
        }
      }
      if(!ligand.length||!protein.length)throw Error('Verified instance or receptor missing in transformed coordinates');
      const component=async(name:string,atoms:Atom[])=>build.tryCreateComponent(root,{type:{name:'bundle',params:StructureElement.Bundle.fromLoci(loci(s,atoms))},label:name,nullIfEmpty:true},name);
      const p=await component('Receptor',protein),l=await component('Ligand',ligand);check();
      if(!p||!l)throw Error('Empty frame selection');
      const prot=await build.representation.addRepresentation(p,{type:'cartoon',typeParams:{alpha:input.anchor?0.75:0.45},color:'uniform',colorParams:{value:Color(input.color)}});
      const lig=await build.representation.addRepresentation(l,{type:'ball-and-stick',color:'element-symbol',colorParams:{carbonColor:{name:'uniform',params:{value:Color(input.color)}}}});
      let surface:string|undefined,marked:string|undefined;
      setSubtreeVisibility(plugin.state.data,prot.ref,!input.anchor);
      return {id:input.id,all:loci(s,[...protein,...ligand]),lig:loci(s,ligand),
        async display(v:OverlayVisibility){
          check();setSubtreeVisibility(plugin.state.data,prot.ref,!v.protein);setSubtreeVisibility(plugin.state.data,lig.ref,!v.ligand);
          if(v.surface&&!surface)surface=(await build.representation.addRepresentation(p,{type:'molecular-surface',typeParams:{alpha:0.16},color:'uniform',colorParams:{value:Color(input.color)}})).ref;
          if(surface)setSubtreeVisibility(plugin.state.data,surface,!v.surface);
        },
        async select(pos:number|null){
          check();if(marked){await plugin.build().delete(marked).commit();marked=undefined;}
          const atoms=pos===null?null:byPos.get(pos);
          if(!atoms?.length)return;
          const selected=await component('Canonical '+pos,atoms);
          if(selected){marked=selected.ref;await build.representation.addRepresentation(selected,{type:'ball-and-stick',color:'uniform',colorParams:{value:Color(input.color)}});}
        }
      };
    }
    const members:Awaited<ReturnType<typeof member>>[]=[];
    for(const s of sources){check();members.push(await member(s));}
    const views=new Map(members.map(x=>[x.id,x])), focus=(v:'whole'|'pocket')=>{
      check();plugin.managers.camera.focusLoci(members.map(m=>v==='whole'?m.all:m.lig),{durationMs:0,minRadius:v==='whole'?5:10,extraRadius:2});
    };
    focus('whole');
    releaseView=retainCamera(plugin,host,cameraKey);
    return {close,focus,async show(id:string,v:OverlayVisibility){await views.get(id)?.display(v);},
      async select(pos:number|null){for(const m of members)await m.select(pos);},
      async png(){
        check();const shot=plugin.helpers.viewportScreenshot;
        if(!shot||!plugin.canvas3d)throw Error('PNG capture unavailable');
        const camera=plugin.canvas3d.camera.getSnapshot(),prev=shot.values,crop=shot.behaviors.relativeCrop.value,cp=shot.behaviors.cropParams.value;
        try{
          shot.behaviors.values.next({...prev,resolution:{name:'custom',params:{width:3200,height:2500}},format:{name:'png',params:{}},transparent:false});
          shot.behaviors.cropParams.next({...cp,auto:false});shot.resetCrop();
          const uri=await shot.getImageDataUri();
          check();if(JSON.stringify(camera)!==JSON.stringify(plugin.canvas3d.camera.getSnapshot()))throw Error('Camera changed during export');
          return {uri,camera};
        }finally{if(!disposed){shot.behaviors.values.next(prev);shot.behaviors.cropParams.next(cp);shot.behaviors.relativeCrop.next(crop);}}
      }
    };
  }catch(e){close();throw e;}
}
export type OverlayRuntime=Awaited<ReturnType<typeof startOverlayViewer>>;
