// Original procedural illustration, not a model of a particular protein or pose.
type C=CanvasRenderingContext2D;
type Vec=[number,number,number];
type Point={x:number;y:number;z:number;k:number};
const {sin,cos,PI}=Math;
export const clamp=(x:number)=>Math.max(0,Math.min(1,x));
export function ease(x:number){x=clamp(x);return x*x*(3-2*x);}
export const mix=(a:number,b:number,u:number)=>a+(b-a)*u;
export function seed(i:number){const x=sin(i*13.713+1.043)*40217.41;return x-Math.floor(x);}
export function dot(c:C,x:number,y:number,r:number,color:string){
  c.fillStyle=color;c.beginPath();c.arc(x,y,r,0,2*PI);c.fill();
}
export function glow(c:C,x:number,y:number,r:number,color:string){
  const g=c.createRadialGradient(x,y,0,x,y,r);
  g.addColorStop(0,color);g.addColorStop(1,color.slice(0,7)+'00');
  c.fillStyle=g;c.fillRect(x-r,y-r,r*2,r*2);
}
export function line(c:C,x:number,y:number,u:number,v:number,color:string,width=1){
  c.strokeStyle=color;c.lineWidth=width;c.beginPath();c.moveTo(x,y);c.lineTo(u,v);c.stroke();
}
function ball(c:C,p:Point,r:number,core:string,shade:string){
  r*=p.k;
  const g=c.createRadialGradient(p.x-r*.33,p.y-r*.4,0,p.x,p.y,r);
  g.addColorStop(0,'#ffffee');g.addColorStop(.24,core);g.addColorStop(.83,shade);g.addColorStop(1,core);
  c.fillStyle=g;c.beginPath();c.arc(p.x,p.y,r,0,2*PI);c.fill();
}
function cylinder(c:C,a:Point,b:Point,width:number,edge:string,light:string){
  const r=width*(a.k+b.k)*.25,angle=Math.atan2(b.y-a.y,b.x-a.x)+PI*.5;
  const dx=r*cos(angle),dy=r*sin(angle);
  const g=c.createLinearGradient(a.x-dx,a.y-dy,a.x+dx,a.y+dy);
  g.addColorStop(0,edge);g.addColorStop(.33,light);g.addColorStop(.77,edge);g.addColorStop(1,light);
  c.strokeStyle=g;c.lineWidth=r*2;c.beginPath();c.moveTo(a.x,a.y);c.lineTo(b.x,b.y);c.stroke();
}
const atoms:Vec[]=[
  [-129,-2,0],[-96,-61,-6],[-29,-61,-3],[5,-3,0],[-29,56,3],[-96,56,3],
  [73,0,25],[113,-56,18],[180,-44,5],[194,22,-31],[134,56,-21],
  [-191,-3,13],[-225,53,5],[-131,-115,1],[218,-93,24],[117,119,-13],
];
const bonds=[[0,1],[1,2],[2,3],[3,4],[4,5],[5,0],[3,6],[6,7],[7,8],[8,9],[9,10],[10,6],[0,11],[11,12],[1,13],[8,14],[10,15]];
const arms=[12,13,14,15,5,9];
const pocket:Vec[]=[[-345,124,28],[-155,-255,64],[310,-189,-28],[203,226,56],[-205,207,-6],[344,90,6]];
// Helical ribbons follow tilted, curved axes. Each quad carries a depth and a local light normal.
function helix(n:number,u:number,edge:number):Vec {
  const a=n*2*PI/7+.13,turn=u*PI*9+n*1.64;
  const r=369+64*sin(u*3+n)+30*cos(n)+119*u*u;
  const radial=r+(58+edge*6)*cos(turn);
  const tangent=178*u*sin(n+1.4)+75*sin(u*3+n)+56*sin(turn);
  return [radial*cos(a)-tangent*sin(a),(radial*sin(a)+tangent*cos(a))*.87,345*u+edge*26-141+73*cos(n)];
}
const ribbons=Array.from({length:7},(_,n)=>Array.from({length:193},(_,i)=>{
  const u=i/96-1,angle=u*PI*9+n*1.64;
  return {l:helix(n,u,-1),r:helix(n,u,1),theta:angle,n};
}));
export function pocketScene(c:C,t:number){
  const lock=ease((t-2.55)/4.95),reveal=ease((t-8.1)/1.4);
  const yaw=-.54+.62*ease(t/9)+.12*sin(t*.61),pitch=.52-.43*ease(t/8)+.12*cos(t*.69);
  const roll=-.37+t*.069,zoom=(1.04+.26*sin(t*.36)-.14*ease(t/5))*(1+.08*ease((t-7.2)/1.2))*(1-.28*reveal);
  const x0=988-93*ease(t/8)+680*reveal,y0=493+47*reveal;
  const project=([x,y,z]:Vec):Point=>{
    const a=x*cos(yaw)-z*sin(yaw),b=z*cos(yaw)+x*sin(yaw);
    const d=y*cos(pitch)-b*sin(pitch),depth=y*sin(pitch)+b*cos(pitch),k=zoom*1510/(1510-depth);
    return {x:x0+(a*cos(roll)-d*sin(roll))*k,y:y0+(d*cos(roll)+a*sin(roll))*k,z:depth,k};
  };
  glow(c,x0,y0,756,'#0a8e8a66');
  const geometry:{z:number;paint:()=>void}[]=[];
  for(const chain of ribbons){
    let a=project(chain[0].l),b=project(chain[0].r);
    for(let i=1;i<chain.length;i++){
      const seg=chain[i],left=project(seg.l),right=project(seg.r),prevA=a,prevB=b;
      a=left;b=right;
      const z=(left.z+right.z)*.5;
      const l=.5+.5*cos(seg.theta+.42*t-seg.n*.5);
      const shine=Math.pow(l,5),fog=clamp((z+610)/780);
      const lum=7+(l*19+shine*30+7)*fog;
      const hue=174+seg.n*2;
      const fill='hsl('+hue+' 60% '+lum+'%)';
      geometry.push({z,paint:()=>{
        c.fillStyle=fill;c.strokeStyle=fill;c.lineWidth=1;
        c.beginPath();c.moveTo(prevA.x,prevA.y);c.lineTo(left.x,left.y);c.lineTo(right.x,right.y);c.lineTo(prevB.x,prevB.y);c.closePath();c.fill();c.stroke();
        line(c,prevA.x,prevA.y,left.x,left.y,'rgba(156,255,239,'+(.08+.63*shine*fog)+')',1.6);
        line(c,prevB.x,prevB.y,right.x,right.y,'#06303c99',1.8);
        if(i%4===0)line(c,left.x,left.y,right.x,right.y,'#c0fff126',.8);
      }});
      if(i%5===0){
        const atom=project(helix(seg.n,i/96-1,1.34));
        const next=project(helix(seg.n,(i-5)/96-1,1.34));
        geometry.push({z:z+3,paint:()=>{
          line(c,atom.x,atom.y,next.x,next.y,'#65e6e680',1);
          dot(c,atom.x,atom.y,2.2*atom.k,'#adffedc7');
        }});
      }
    }
  }
  // A solvent-accessible point field and threaded backbone, projected in the same camera.
  for(let j=0;j<1200;j++){
    const n=j%7,u=seed(j)*2-1,v=helix(n,u,0),dist=seed(j+810)*117;
    const p=project([v[0]+dist*cos(j),v[1]+dist*sin(j),v[2]+dist*sin(2.1*j)]);
    geometry.push({z:p.z,paint:()=>dot(c,p.x,p.y,(seed(j+9)*1.95+.55)*p.k,'#9bfbe89c')});
  }
  const ligand=atoms.map(([x,y,z])=>{
    const angle=(1-lock)*1.55+.06*sin(t*2)*(1-lock),scale=1+(1-lock)*.16;
    return project([(x*cos(angle)-y*sin(angle))*scale+236*(1-lock),(x*sin(angle)+y*cos(angle))*scale+100*(1-lock),z+330*(1-lock)+50]);
  });
  c.lineCap='round';
  bonds.forEach(([i,j])=>{
    const a=ligand[i],b=ligand[j];
    geometry.push({z:Math.min(a.z,b.z)-.5,paint:()=>cylinder(c,a,b,13,'#805126','#fff0ad')});
  });
  ligand.forEach((p,i)=>{
    const polar=[7,11,14,15].includes(i);
    geometry.push({z:p.z+1,paint:()=>{
      glow(c,p.x,p.y,56*p.k,polar?'#29fce345':'#ffbd5238');
      ball(c,p,polar?18:21,polar?'#84fcf7':'#ffdb80',polar?'#0f7f88':'#b06216');
    }});
  });
  const contact=ease((t-6.96)/.54);
  pocket.forEach((v,i)=>{
    const p=project(v),a=ligand[arms[i]],q=project([v[0]*1.18,v[1]*1.16,v[2]-38]);
    const tint=i%2?'#62fae1':'#ffc266';
    geometry.push({z:p.z,paint:()=>{
      cylinder(c,p,q,9,'#225363','#9fefe8');ball(c,p,14,'#92e9e8','#0e5c67');ball(c,q,12,'#ccefee','#256674');
      if(!contact)return;
      c.save();c.globalAlpha*=contact;c.setLineDash([4,9]);c.lineDashOffset=-t*26;
      line(c,a.x,a.y,p.x,p.y,tint,3);c.setLineDash([]);
      const u=(t*1.5+i/6)%1,x=mix(a.x,p.x,u),y=mix(a.y,p.y,u);
      glow(c,x,y,42,tint+'ac');dot(c,x,y,4,'#ffffff');glow(c,p.x,p.y,57,tint+'a0');c.restore();
    }});
  });
  geometry.sort((a,b)=>a.z-b.z);
  for(const f of geometry)f.paint();
  if(t>=7.5)for(let n=0;n<3;n++){
    const u=(t-7.5-n*.25)/2;
    if(u<0||u>1)continue;
    c.save();c.globalAlpha*=(1-u)**2;c.lineWidth=2;c.strokeStyle=n===0?'#ffd38a':'#8bfff4';
    c.beginPath();c.ellipse(x0,y0,170+660*u,133+520*u,roll,0,2*PI);c.stroke();c.restore();
  }
  c.lineCap='butt';
}
