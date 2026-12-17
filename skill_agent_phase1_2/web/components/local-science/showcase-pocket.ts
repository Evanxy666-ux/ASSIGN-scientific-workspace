// Original procedural illustration, not a model of a particular protein or pose.
type C=CanvasRenderingContext2D;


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
// Schematic fallback. A side elevation keeps the loops and both leaflets distinct.
export function pocketScene(c:C,t:number){
  const cx=960+300*ease((t-7)/4),cy=474;
  glow(c,cx,cy,470,'#29c7b840');
  for(const side of [-1,1])for(let i=-46;i<=46;i++){
    const x=cx+i*19,y=cy+side*152;
    if(Math.abs(i)<12)continue;
    dot(c,x,y,5,'#51c3be88');
    for(const s of [-1,1])line(c,x+s*2,y-side*6,x+s*5,cy+side*12,'#67c9c85c',2);
  }
  const helices=Array.from({length:7},(_,i)=>{
    const a=i*2*PI/7+t*.13;
    return {x:cx+180*sin(a),z:cos(a)};
  });
  helices.forEach((p,i)=>{
    if(i===6)return;
    const side=i%2===0?1:-1,y=cy+side*192;
    c.beginPath();c.strokeStyle='#409e9f';c.lineWidth=6;
    c.moveTo(p.x,y);c.quadraticCurveTo((p.x+helices[i+1].x)/2,y+side*58,helices[i+1].x,y);c.stroke();
  });
  for(const p of helices.sort((a,b)=>a.z-b.z)){
    for(let j=0;j<120;j++){
      const a=j*PI/8;
      line(c,p.x+29*cos(a),cy-192+j*3.2,p.x+29*cos(a+PI/8),cy-192+(j+1)*3.2,
        sin(a)>0?(p.z>0?'#6dead3':'#358a91'):'#1e555e',13);
    }
  }
  glow(c,cx,cy-140,83,'#e0a23a9c');
}
