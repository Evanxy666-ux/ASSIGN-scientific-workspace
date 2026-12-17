// Local-only Three.js pass. All distances are in angstroms.
import * as T from './three.module.js';
const V=p=>new T.Vector3(...p), Y=V([0,1,0]), Z=V([0,0,1]);
const mean=pts=>pts.reduce((a,p)=>a.add(V(p)),new T.Vector3()).divideScalar(pts.length);
const CPK={C:0xe6a145,N:0x4d94ff,O:0xef5b4c,F:0x7ef5c8,P:0xff863d,S:0xf7ca49};
const ease=x=>.5-.5*Math.cos(Math.PI*T.MathUtils.clamp(x,0,1));
const gl=new T.WebGLRenderer({antialias:true,preserveDrawingBuffer:true,powerPreference:'high-performance'});
gl.setSize(3840,2160);
gl.outputColorSpace=T.SRGBColorSpace;
const stage=new T.Scene(),cam=new T.PerspectiveCamera(24,16/9,.2,340);
const sphere=new T.SphereGeometry(1,28,18),head=new T.SphereGeometry(1,10,7),rod=new T.CylinderGeometry(1,1,1,14);
const data=await (await fetch('./geometry.json')).json();
const video=document.createElement('canvas');video.width=1920;video.height=1080;
const ctx=video.getContext('2d',{alpha:false});ctx.imageSmoothingQuality='high';
function surfaceMaterial(color,opacity,lit=true){
 const mat=lit?new T.MeshStandardMaterial({color,metalness:.22,roughness:.29}):new T.MeshBasicMaterial({color});
 mat.side=T.DoubleSide;
 if(opacity<1){mat.transparent=true;mat.opacity=opacity;mat.depthWrite=false}
 return mat;
}
function group(parent){
 const obj=new T.Group();parent.add(obj);return obj;
}
function inst(parent,items,geometry,alpha=1,lit=true){
 const mat=surfaceMaterial(0xffffff,alpha,lit);
 mat.side=T.FrontSide;
 const mesh=new T.InstancedMesh(geometry,mat,items.length);
 const obj=new T.Object3D();
 items.forEach(([p,size,c,q],i)=>{
   obj.position.copy(p);obj.scale.copy(size);obj.quaternion.copy(q??new T.Quaternion());
   obj.updateMatrix();mesh.setMatrixAt(i,obj.matrix);mesh.setColorAt(i,new T.Color(c));
 });
 parent.add(mesh);
 return mesh;
}
const ball=(p,r,c)=>[p,V([r,r,r]),c];
function bond(p,q,r,c){
 const v=q.clone().sub(p);
 return [p.clone().lerp(q,.5),V([r,v.length(),r]),c,new T.Quaternion().setFromUnitVectors(Y,v.normalize())];
}
function litPoint(parent,pos,color,strength,reach){
 const pt=new T.PointLight(color,strength,reach,1.5);pt.position.copy(pos);parent.add(pt);return pt;
}
function receptor(parent,record,mode){
 const isDomain=mode==='domain', isMacro=mode==='macro',isClose=mode==='close';
 const rows=isDomain?record:record.cartoon;
 let points=[],widths=[],vectors=[],colours=[];
 function ribbon(){
   if(points.length<3)return;
   const segments=points.length*6;
   const path=new T.CatmullRomCurve3(points),orientation=new T.CatmullRomCurve3(vectors);
   const pos=[],face=[],rgb=[],sides=10;
   for(let i=0;i<=segments;i++){
     const u=i/segments,t=u*(points.length-1),lo=Math.floor(t),hi=Math.min(lo+1,points.length-1);
     const p=path.getPoint(u),axis=path.getTangent(u);
     const v=orientation.getPoint(u).projectOnPlane(axis).normalize();
     const n=axis.clone().cross(v).normalize(),width=T.MathUtils.lerp(widths[lo],widths[hi],t-lo);
     const colour=new T.Color(colours[lo]).lerp(new T.Color(colours[hi]),t-lo);
     for(let j=0;j<sides;j++){
       const a=2*Math.PI*j/sides;
       pos.push(...p.clone().addScaledVector(v,width*Math.cos(a)).addScaledVector(n,.205*Math.sin(a)).toArray());
       rgb.push(...colour.toArray());
       if(i){
         const k=i*sides+j,l=i*sides+(j+1)%sides;
         face.push(k-sides,l-sides,k,l-sides,l,k);
       }
     }
   }
   const geo=new T.BufferGeometry();
   geo.setAttribute('position',new T.Float32BufferAttribute(pos,3));
   geo.setAttribute('color',new T.Float32BufferAttribute(rgb,3));geo.setIndex(face);geo.computeVertexNormals();
   const material=surfaceMaterial(0xffffff,isDomain?.42:isClose?.35:1);
   material.vertexColors=true;material.roughness=.35;
   parent.add(new T.Mesh(geo,material));
 }
 let last;
 for(const [id,helix,ca,c,o] of rows){
   const p=V(ca);
   if(last&&(last+1!==id||p.distanceTo(points.at(-1))>4.6)){
     ribbon();points=[];vectors=[];widths=[];colours=[];
   }
   const v=V(o).sub(V(c)).normalize();if(vectors.length&&vectors.at(-1).dot(v)<0)v.negate();
   points.push(p);vectors.push(v);last=id;
   widths.push(helix?1.28:isDomain?.87:.32);
   colours.push(isDomain?0x367886:!helix?0x358087:helix%2?0x58c6be:0x399fa8);
 }
 ribbon();
 if(isDomain)return;
 const g=record.surface,geom=new T.BufferGeometry();
 geom.setAttribute('position',new T.Float32BufferAttribute(g.xyz.flat(),3));
 geom.setIndex(g.faces.flat());geom.computeVertexNormals();
 const mat=surfaceMaterial(0x358a93,isMacro?.21:.18);
 mat.side=T.FrontSide;mat.metalness=.1;mat.roughness=.53;
 const skin=new T.Mesh(geom,mat);skin.renderOrder=1;parent.add(skin);
 if(!isMacro){
   const lines=[],dots=[];
   for(const [a,b,u,v,k] of record.side){
     const p=V(a),q=V(b),mid=p.clone().lerp(q,.5);
     const c=x=>x==='C'?0x4c999d:CPK[x];
     lines.push(bond(p,mid,.097,c(u)),bond(q,mid,.097,c(v)));
     dots.push(ball(p,.15,c(u)),ball(q,.15,c(v)));
   }
   inst(parent,lines,rod,.58);inst(parent,dots,head,.56);
 }
}
function membrane(parent,hero=false){
 // Diagrammatic two-leaflet context. Exclude the projected volume of the 7TM bundle.
 const dots=[],tails=[],r=(x,z)=>.5+.5*Math.sin(x*337.2+z*681.5);
 for(const sign of [-1,1])for(let z=-52;z<=44;z+=3.6)for(let x=-94;x<94;x+=3.95){
   if(Math.hypot(x*.96,z)<20 || Math.abs(x)<19 && (hero?z<0:z>0))continue;
   const a=x+r(x,z)*1.6,b=z+r(z,x),h=sign*(16+r(a,b)*.8);
   dots.push(ball(V([a,h,b]),.78+r(x,b)*.28,sign>0?0x79d6cd:0x4dabb2));
   for(const q of [-.57,.57]){
     let p=V([a+q,h-sign*.5,b]);
     for(let j=0;j<4;j++){
       const t=V([a+q+.7*Math.cos(j+x),sign*(12-j*3.7),b+.9*Math.sin(j*.9+z)]);
       tails.push(bond(p,t,.13,0x4b9298));p=t;
     }
   }
 }
 inst(parent,dots,head,.27);inst(parent,tails,rod,.115);
}
function compound(parent,m,{color=CPK.C,alpha=1,scale=1}={}){
 const obj=group(parent),pts=m.xyz.map(V),atoms=[],lines=[];
 const colours=m.symbols.map(e=>e==='C'?color:CPK[e]);
 for(let i=0;i<pts.length;i++)atoms.push(ball(pts[i],scale*({C:.346,F:.435,O:.407,N:.4,P:.45}[m.symbols[i]]),colours[i]));
 const links=pts.map(()=>[]);
 for(const [i,j] of m.bonds){links[i].push(j);links[j].push(i)}
 for(const [i,j,order] of m.bonds){
   const p=pts[i],q=pts[j],v=q.clone().sub(p).normalize();
   const other=links[i].find(a=>a!==j)??links[j].find(a=>a!==i);
   const normal=pts[other].clone().sub(p).projectOnPlane(v).normalize();
   for(let k=0;k<order;k++){
     const off=(k-(order-1)/2)*.269*scale,rad=scale*(order>1?.094:.163);
     const a=p.clone().addScaledVector(normal,off),b=q.clone().addScaledVector(normal,off),mid=a.clone().lerp(b,.5);
     lines.push(bond(a,mid,rad,colours[i]),bond(b,mid,rad,colours[j]));
   }
 }
 const meshes=[inst(obj,atoms,sphere,alpha),inst(obj,lines,rod,alpha)];
 meshes.forEach(x=>{x.renderOrder=4;x.material.transparent=true;x.material.depthWrite=true;x.material.fog=false;});
 return {obj,meshes,fade(a){obj.visible=a>.001;for(const x of meshes)x.material.opacity=a}};
}
function dashes(parent,contacts,radius){
 const rods=[],ends=[];
 for(const [p,q] of contacts){
   const a=V(p),b=V(q),n=Math.ceil(a.distanceTo(b)/.44);
   for(let k=0;k<n;k++)rods.push(bond(a.clone().lerp(b,k/n),a.clone().lerp(b,(k+.54)/n),radius,0xffe9a9));
   ends.push(ball(a,radius*3,0xffce69));
 }
 const obj=[inst(parent,rods,rod,.9,false),inst(parent,ends,head,.9,false)];obj.forEach(x=>x.renderOrder=6);return obj;
}
function haze(){
 const c=document.createElement('canvas');c.width=1920;c.height=1080;const g=c.getContext('2d');
 const bg=g.createRadialGradient(1090,350,30,960,600,1270);
 bg.addColorStop(0,'#19424b');bg.addColorStop(.5,'#0d2932');bg.addColorStop(1,'#05131c');
 g.fillStyle=bg;g.fillRect(0,0,1920,1080);
 for(let i=1;i<370;i++){
   g.fillStyle='rgba(144,246,234,'+(.035+.14*(i%11)/11)+')';g.beginPath();
   g.arc((i*839.773)%1920,(i*i*153.63)%1080,.35+(i%13)*.105,0,7);g.fill();
 }
 const bgTex=new T.CanvasTexture(c);bgTex.colorSpace=T.SRGBColorSpace;stage.background=bgTex;
}
function outline(parent,p,r,col){
 const mesh=new T.Mesh(new T.TorusGeometry(r,.022,8,100),surfaceMaterial(col,.93,false));
 mesh.position.copy(p);mesh.renderOrder=7;parent.add(mesh);return mesh;
}
const ambient=new T.HemisphereLight(0xf5ffff,0x447990,1.38);
stage.add(ambient);
for(const [p,c,i] of [[[12,34,36],0xeaffff,2.12],[[-25,21,-18],0x7efff0,3.3],[[26,-9,-16],0xffd6a0,1.6]]){
 const l=new T.DirectionalLight(c,i);l.position.copy(V(p));stage.add(l);
}
haze();
let active,root,animate;
function camera(centre,angle,pitch,h,shift=0){
 const dir=V([Math.sin(angle)*Math.cos(pitch),Math.sin(pitch),Math.cos(angle)*Math.cos(pitch)]);
 cam.position.copy(centre).addScaledVector(dir,h/(2*Math.tan(Math.PI/15)));
 cam.lookAt(centre);
 cam.setViewOffset(3840,2160,-3840*shift,0,3840,2160);
 const dist=cam.position.distanceTo(centre);
 stage.fog=new T.Fog(0x0b222c,dist-h*.22,dist+h*.85);
}
function setup(key){
 if(root){
   stage.remove(root);
   root.traverse(o=>{if(o.material)o.material.dispose();if(o.geometry&&![head,sphere,rod].includes(o.geometry))o.geometry.dispose()});
 }
 active=key;root=group(stage);
 const d=data;
 if(key==='V1'||key==='V6'){
   const intro=key==='V1',rec=intro?d.ref:d.probe;
   membrane(root,!intro);receptor(root,rec,'macro');
   compound(root,rec.ligand,{scale:1.13});
   const pt=litPoint(root,mean(rec.ligand.xyz).add(V([1,3,2])),0xffc661,56,16);
   return t=>{
     const f=ease(t);pt.intensity=55+16*Math.sin(t*Math.PI);
     camera(V([0,1.2+f*(intro?7:3),0]),intro?-.53+.71*f:-2.83+.43*f,intro?.012+.258*f:.14-.11*f,intro?94-24*f:87+5*f,intro?0:.216);
   };
 }
 if(key==='V2'||key==='V4'||key==='V3'){
   const lock=key==='V2',density=key==='V3',rec=density?d.ref:d.base;
   receptor(root,rec,'close');
   const m=density?rec.ligand:d.poses[0],centre=mean(m.xyz);
   const glow=litPoint(root,centre.clone().add(V([2,2,-2])),0xffc678,15,14);
   if(density){
     const g=rec.mesh,mesh=new T.BufferGeometry();
     mesh.setAttribute('position',new T.Float32BufferAttribute(g.xyz.flat(),3));mesh.setIndex(g.faces.flat());
     const net=new T.LineSegments(new T.WireframeGeometry(mesh),new T.LineBasicMaterial({color:0x74faff,transparent:true,opacity:.80,depthWrite:false}));
     net.renderOrder=5;root.add(net);
     compound(root,m);
     const mark=outline(root,V(m.xyz[m.mark]),.76,0xffef90);
     return t=>{
       camera(centre,-1.34+ease(t)*.83,.32,22-2.4*ease(t));
       mark.quaternion.copy(cam.quaternion);mark.material.opacity=ease(t*3);
     };
   }
   if(lock){
     membrane(root,true);
     const lig=compound(root,m),rays=dashes(root,d.polar,.081);
     return t=>{
       const f=ease(t*7.5/3.5),a=ease((t*7.5-3.15)/.35);
       lig.obj.position.y=9.5*(1-f);
       rays.forEach(l=>l.material.opacity=.96*a);
       glow.intensity=13+14*a;
       camera(centre.clone().add(V([0,7*(1-f),0])),-3.48+.72*ease(t*1.34)+.24*(t-369/449),.42-.38*ease(t*1.34),30-10*f,.195*f);
     };
   }
   const colours=[0xe6a145,0xf3dc8d,0x97c1ce,0x7788aa,0xd58d53];
   const members=d.poses.map((p,i)=>compound(root,p,{color:colours[i],alpha:.67,scale:.73}));
   const rays=dashes(root,d.contacts,.039);
   return t=>{
     const f=1-ease(t/.67);
     members.forEach(({obj},i)=>{obj.position.set((i-2)*6.1*f,Math.sin(i*2.5)*3*f,(i-2)*3.7*f)});
     rays.forEach(l=>l.material.opacity=.91*ease((t-.63)/.2));
     camera(centre,2.55-.39*ease(t),.21,22+9*f);
   };
 }
 if(key==='V5'){
   const backdrop=group(root);backdrop.position.set(-5,0,-23);
   receptor(backdrop,d.domain,'domain');
   const pair=d.edit.map(m=>compound(root,m,{alpha:.99,scale:.9}));
   const mark=outline(root,V(d.edit[1].xyz[42]),.66,0xaedaff);
   const glow=litPoint(root,V([0,2,2]),0x619eff,4,5);
   return t=>{
     const f=ease(t/.59),a=ease((t-.50)/.14);
     pair[0].fade(1-a);pair[1].fade(a);
     mark.material.opacity=.95*ease((t-.33)/.22);
     glow.intensity=a*4;
     camera(V([1-f,-1.2*(1-f),-4.1*(1-f)]),.97-.5*f+.1*t,-.04-.28*f,18.7-10.9*f);
     mark.quaternion.copy(cam.quaternion);
   };
 }
 throw Error('Invalid shot');
}
const ext=gl.getContext().getExtension('WEBGL_debug_renderer_info');
if(ext)console.log(gl.getContext().getParameter(ext.UNMASKED_RENDERER_WEBGL));
window.frame=(key,i,n,mode)=>{
 if(active!==key)animate=setup(key);
 animate(i/(n-1));gl.render(stage,cam);
 if(mode==='references')return gl.domElement.toDataURL('image/png');
 ctx.drawImage(gl.domElement,0,0,1920,1080);
 return video.toDataURL('image/jpeg',.99);
};
