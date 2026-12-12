import {acts,actAt,shots,LOCKED_ASSIGN_TITLE,repo,validation} from './showcase-data';
import {clamp,ease,mix,seed,dot,line,glow,pocketScene} from './showcase-pocket';

type C=CanvasRenderingContext2D;
export type Plates=Map<string,HTMLImageElement>;
const {PI,sin,cos}=Math;
const white='#f3fbf7',mint='#64ebd7',gold='#ffca76',muted='#adcdce';
const ui='"Segoe UI","Microsoft YaHei UI","Microsoft YaHei",sans-serif',mono='"Consolas",monospace';
function text(c:C,s:string,x:number,y:number,px:number,color=white,weight=500,max=1728,family=ui){
  c.fillStyle=color;c.font=weight+' '+px+'px '+family;
  c.fillText(s,x,y,max);
}
function box(c:C,x:number,y:number,w:number,h:number,r:number,fill:string|CanvasGradient,stroke?:string){
  c.beginPath();c.roundRect(x,y,w,h,r);c.fillStyle=fill;c.fill();
  if(stroke){c.lineWidth=1.5;c.strokeStyle=stroke;c.stroke();}
}
function arc(c:C,x:number,y:number,r:number,start:number,span:number,tint:string,width=1){
  c.beginPath();c.arc(x,y,r,start,start+span);c.strokeStyle=tint;c.lineWidth=width;c.stroke();
}
function space(c:C,t:number,hero:boolean){
  const g=c.createLinearGradient(100,0,1700,1080);
  g.addColorStop(0,'#07181f');g.addColorStop(.55,'#0b222b');g.addColorStop(1,'#05141d');
  c.fillStyle=g;c.fillRect(0,0,1920,1080);
  glow(c,1230+330*sin(.21*t),289,1000,'#147d8352');
  glow(c,155,846,705,'#12626336');
  glow(c,1750,1000,570,'#e0a23a11');
  // Tilted orbital lines weave behind the review windows.
  c.save();c.translate(1120+110*sin(t*.16),510);c.rotate(-.34+.04*cos(t*.21));
  for(let j=0;j<18;j++){
    c.beginPath();c.strokeStyle=j%4===0?'#7fdde12a':'#78dfda12';c.lineWidth=1;
    c.ellipse(0,0,920+j*25,365+j*22,0,0,2*PI);c.stroke();
  }
  c.restore();
  for(let i=1;i<=(hero?490:160);i++){
    const k=seed(i+5),x=(seed(i)*1920+2050+t*(2+k*10))%1920;
    const y=(seed(i+352)*1080+2200-t*(3+k*7)+11*sin(t*.78+i))%1080;
    c.globalAlpha=.16+.4*seed(i+16)*(.5+.5*sin(i+t*1.2));
    const hue=i%9?mint:gold;
    if(k>.94)glow(c,x,y,k*24,hue+'7f');
    else dot(c,x,y,.5+1.8*k,hue);
  }
  c.globalAlpha=1;
}
function emblem(c:C,x:number,y:number,r:number,t:number){
  for(let i=0;i<6;i++){
    const a=PI*i/3+t*.06,b=a+PI/3;
    line(c,x+r*cos(a),y+r*sin(a),x+r*cos(b),y+r*sin(b),i===4?gold:mint,2);
    dot(c,x+r*cos(a),y+r*sin(a),3.5,i===4?gold:white);
  }
  dot(c,x,y,r*.23,gold);
}
function chrome(c:C,t:number,index:number){
  emblem(c,107,68,21,t);text(c,'A S S I G N',149,79,30,white,650);
  line(c,352,52,352,83,'#88c9cc66');text(c,'SCIENTIFIC WORKSPACE',382,76,21,muted,500,410,mono);
  c.textAlign='right';text(c,'0'+(index+1)+'   /   07',1823,77,24,white,500,280,mono);c.textAlign='left';
  for(let i=0;i<7;i++){
    const x=1292+i*53;
    line(c,x,69,x+38,69,i===index?gold:i<index?mint:'#558184',i===index?5:2);
  }
}
function caption(c:C,index:number,u:number){
  const [,zh,en]=acts[index];c.save();
  c.translate(0,13*(1-ease(u/.7)));
  line(c,96,874,96,970,gold,4);
  text(c,zh,125,912,44,white,600,1680);text(c,en,126,965,30,muted,400,1700);
  c.restore();
}
function title(c:C,x:number,y:number,start:number,px:number,center=false){
  const rows=[LOCKED_ASSIGN_TITLE.slice(0,42),LOCKED_ASSIGN_TITLE.slice(43)];
  const accents=[8,15,24,34,57,83];
  let offset=0;
  for(const [i,row] of rows.entries()){
    c.font='500 '+px+'px '+ui;
    const length=c.measureText(row).width;
    const scale=Math.min(1,(center?1590:1080)/length);
    c.save();c.translate(center?x-length*scale*.5:x,y+i*(px+18));c.scale(scale,1);
    c.fillStyle='#e3f6f3';c.fillText(row,0,0);
    for(let j=0;j<row.length;j++){
      const n=accents.indexOf(j+offset);if(n<0)continue;
      const light=ease((start-n*.19)/.28);c.globalAlpha=light;
      c.shadowColor=gold;c.shadowBlur=10;c.fillStyle=gold;
      c.fillText(row[j],c.measureText(row.slice(0,j)).width,0);
    }
    c.restore();offset+=row.length+1;
  }
}
function wordmark(c:C,x:number,y:number,size:number,t:number){
  const dx=size*.82;
  for(let i=0;i<6;i++){
    const u=ease((t-i*.095)/.56);c.save();c.globalAlpha=u;
    const p=x+dx*i+(1-u)*35;
    const sheen=c.createLinearGradient(0,y-size*.78,0,y);
    sheen.addColorStop(0,'#ffffff');sheen.addColorStop(.85,'#e3f8f6');sheen.addColorStop(1,'#82dacf');
    c.font='650 '+size+'px '+ui;c.fillStyle=sheen;c.textAlign='center';
    c.fillText('ASSIGN'[i],p+dx/2,y+42*(1-u));
    c.restore();
  }
}
function opening(c:C,t:number){
  const brand=ease((t-8.75)/2.08);
  c.save();c.globalAlpha=.97-brand*.23;pocketScene(c,t);c.restore();
  const g=c.createLinearGradient(0,0,0,1080);
  g.addColorStop(0,'#05151dbe');g.addColorStop(.28,'#05151d00');g.addColorStop(.64,'#05151d00');g.addColorStop(.86,'#061620ef');g.addColorStop(1,'#07151d');
  c.fillStyle=g;c.fillRect(0,0,1920,1080);
  c.save();c.globalAlpha=1-brand;
  text(c,'01   /   MOLECULAR SPACE',96,177,21,mint,600,540,mono);
  text(c,'概念示意   /   CONCEPT VISUAL',96,216,19,muted);
  const r=181+230*(1-ease(t/7.5));
  for(let i=0;i<4;i++)arc(c,925,492,r,PI/2*i+t*.22,.31,'#c3fff1a6',2);
  c.textAlign='right';
  text(c,t<7.5?'LIGAND    /    APPROACH':'POCKET    /    CONTACT',1822,732,23,gold,600,520,mono);
  text(c,t<7.5?'配体接近结合口袋':'氢键  ·  疏水接触',1822,783,31,white);
  c.restore();
  if(brand>0){
    c.save();c.globalAlpha=brand;
    const shade=c.createLinearGradient(0,0,1650,0);
    shade.addColorStop(0,'#061822');shade.addColorStop(.46,'#061822f0');shade.addColorStop(.84,'#06182230');shade.addColorStop(1,'#06182200');
    c.fillStyle=shade;c.fillRect(0,0,1920,1080);
    text(c,'M O L E C U L A R    D I S C O V E R Y',103,298,24,mint,500);
    wordmark(c,76,505,196,t-9.15);
    line(c,101,557,1064,557,'#73b1b475');line(c,101,557,101+ease((t-10)/2)*204,557,gold,3);
    title(c,101,626,t-10.7,35);
    c.restore();
    const pulse=Math.exp(-(((t-11)/.47)**2));
    c.save();c.globalAlpha=pulse;glow(c,369,473,550,'#4ce5d152');c.restore();
  }
  if(t>8.3&&t<11.2)for(let i=0;i<620;i++){
    const u=ease((t-8.3-seed(i)*.7)/2.1);
    c.globalAlpha=sin(u*PI);
    const a=i*2.4,r=230+seed(i+18)*559;
    const x=mix(1190+cos(a)*r,127+(i%6)*161+92*seed(i+91),u);
    const y=mix(509+sin(a)*r,354+128*seed(i+178),u);
    dot(c,x,y,seed(i+24)*2+1,i%3?mint:gold);
  }
  c.globalAlpha=1;caption(c,0,t);
}
function fallback(c:C,label:string,x:number,y:number,w:number,h:number,t:number){
  box(c,x,y,w,h,12,'#0a2c35');
  text(c,'ASSIGN   /   '+label.toUpperCase(),x+50,y+74,29,mint,600,w-100,mono);
  text(c,'矢量示意   ·   CONCEPT VIEW',x+50,y+123,21,muted);
  const cx=x+w*.55,cy=y+h*.58;
  for(let i=0;i<6;i++){
    const a=i*PI/3-t*.16,r=h*.25;
    const px=cx+r*cos(a),py=cy+r*sin(a);
    line(c,px,py,cx,cy,'#458f92',2);
    arc(c,px,py,30,0,PI*2,mint,2);dot(c,px,py,9,gold);
  }
  arc(c,cx,cy,h*.25,0,PI*2,'#a6f9e980',3);glow(c,cx,cy,166,'#32efd873');
  dot(c,cx,cy,18,white);
}
// Project a glass pane onto a slowly rotating plane. Each screen strip samples
// the inverse perspective map, keeping the source pixels sharp during a move.
function pane(c:C,img:HTMLImageElement|undefined,name:string,x:number,y:number,w:number,h:number,t:number,u:number,tilt:number){
  const d=tilt*h;
  const top=(q:number)=>y+d*(q-.5),bottom=(q:number)=>y+h-d*(q-.5);
  function shape(inset:number){
    c.beginPath();c.moveTo(x+inset,top(0)+inset);c.lineTo(x+w-inset,top(1)+inset);
    c.lineTo(x+w-inset,bottom(1)-inset);c.lineTo(x+inset,bottom(0)-inset);c.closePath();
  }
  c.save();c.lineJoin='round';shape(-10);
  c.shadowColor='#000b';c.shadowOffsetY=38;c.shadowBlur=57;
  c.fillStyle='#13323d';c.fill();c.shadowColor='transparent';c.lineWidth=2;c.strokeStyle='#99e2dcaa';c.stroke();
  shape(0);c.clip();
  if(!img)fallback(c,name,x,y,w,h,t);
  else {
    const whole=name.startsWith('figure')||name==='pose';
    const overview=['directory','pipeline','reference','design','prediction','fishing','table','screening'].includes(name);
    const zoom=whole||overview?1:name==='cases'?1.45+.65*ease(u):1.025+.24*ease(u);
    const iw=img.naturalWidth,ih=img.naturalHeight;
    const sw=Math.min(iw,ih*w/h)/zoom,sh=sw*h/w;
    const sx=(iw-sw)*(name==='cases'?.34:.55+.28*ease(u)),sy=(ih-sh)*(name==='cases'?.08:.01+.15*ease(u));
    c.imageSmoothingEnabled=true;c.imageSmoothingQuality='high';
    if(whole){
      c.fillStyle='#fff';c.fillRect(x,y-50,w,h+100);
      const scale=Math.min(w/iw,h/ih)*.99*(name==='pose'?1+1.55*ease(u):1);
      c.drawImage(img,x+(w-iw*scale)/2,y+(h-ih*scale)/2-(name==='pose'?h*.27*ease(u):0),iw*scale,ih*scale);
    }else{
      const columns=Math.ceil(w/8);
      const sample=(q:number)=>q*(1-tilt*.5)/(1+tilt*.5-tilt*q);
      for(let col=0;col<columns;col++){
        const q=col/columns,p=sample(q),r=sample((col+1)/columns);
        const edge=Math.round(x+q*w),end=Math.round(x+(col+1)*w/columns);
        c.drawImage(img,sx+p*sw,sy,(r-p)*sw,sh,edge,top(q)-.5,end-edge,bottom(q)-top(q)+1);
      }
    }
  }
  const lx=x+w*(-.35+1.8*ease(u));
  const shine=c.createLinearGradient(lx-185,y,lx+90,y+135);
  shine.addColorStop(0,'#c4fffe00');shine.addColorStop(.53,'#f2ffff22');shine.addColorStop(1,'#c4fffe00');
  c.fillStyle=shine;c.fillRect(x,y-100,w,h+200);c.restore();
}
function workflow(c:C,t:number,act:number,plates:Plates){
  const current=shots.reduce((i,s,k)=>t>=s[0]?k:i,0),shot=shots[current];
  const [start,plate,step,label,headline,lines]=shot;
  const length=(shots[current+1]?.[0]??67)-start;
  const elapsed=t-start,u=elapsed/length,arrive=ease(elapsed/.53),leave=ease((elapsed-length+.32)/.32);
  const right=act===2||act===4;
  const imageX=right?89:612,copyX=right?1382:93;
  const zoom=.942+.075*ease(u),w=1214*zoom,h=w*9/16;
  const x=imageX+(1214-w)/2+(right?-1:1)*((1-arrive)*120-leave*70);
  const y=475-h*.5+7*sin(t*1.15);
  c.save();c.globalAlpha=.74+.26*arrive-.33*leave;
  const tilt=(right?1:-1)*(.075-.06*ease(u));
  glow(c,x+w*.5,y+h*.5,832,'#15dbce36');
  if(plate==='figure1'){
    for(let k=0;k<4;k++){
      const f=ease((elapsed-.15*k)/.62);
      pane(c,plates.get('figure'+(k+1)),'figure'+(k+1),x+90+(k%2)*535,y+Math.floor(k/2)*349+(1-f)*80,501,322,t,u,0);
    }
  }else {
    if(plate==='library'||plate==='reports'){
      for(const [i,name] of ['table','figure2'].entries()){
        c.save();c.translate(x+w/2,y+h/2);c.rotate((i?1:-1)*.058*(1-ease(u)*.5));
        pane(c,plates.get(name),name,-w/2,-h/2,w,h,t,u,0);c.restore();
      }
    }
    pane(c,plates.get(plate),plate,x,y,w,h,t,u,tilt);
    if(plate==='pipeline'&&plates.has(plate)){
      const progress=clamp((elapsed-.12)/2.52);
      const cell=Math.min(5,Math.floor(progress*6)),left=x+w*(.159+.138*cell);
      const py=y+h*.087+(1-(.16+cell*.138)*2)*tilt*h*.4;
      c.save();c.globalAlpha*=.93;
      box(c,left,py,w*.136,h*.083,6,'#20cfb523','#e0a23a');c.restore();
    }
    if(plate==='screening'||plate==='fishing'||plate==='library'||plate==='admet'||plate==='table'||plate==='appendix'){
      const focus={screening:[.73,.25,.28],fishing:[.50,.20,.4],library:[.48,.2,.49],
        admet:[.37,.56,.37],table:[.44,.24,.5],appendix:[.60,.25,.48]}[plate];
      const z=ease((elapsed-.22)/.74)*(1-leave);
      const img=plates.get(plate);
      if(z>0&&img){
        const [cx,cy,f]=focus,fw=w*.67,fh=h*.43;
        const px=x+w*.295,py=y+h*.49+(1-z)*40;
        const sw=f*img.width,sh=sw*fh/fw;
        c.save();c.globalAlpha*=z;
        c.shadowColor='#03192688';c.shadowBlur=36;c.shadowOffsetY=16;
        box(c,px-5,py-5,fw+10,fh+10,12,'#ffffff','#26ada6');
        c.shadowColor='transparent';
        c.drawImage(img,img.width*cx-sw/2,img.height*cy-sh/2,sw,sh,px,py,fw,fh);
        c.fillStyle=gold;c.fillRect(px,py-5,fw*.21,4);c.restore();
      }
    }
    const extent=(u-.08)*1.5;
    const p=Math.max(0,Math.min(1,extent));
    line(c,x,y+h+h*tilt*.5+11,x+w*p,y+h+h*tilt*(.5-p)+11,gold,3);
    glow(c,x+w*p,y+h+h*tilt*(.5-p)+11,26,'#ffd5908a');
  }
  c.restore();
  c.save();c.translate(copyX,0);c.globalAlpha=.88+.12*arrive;
  const top=plate==='pipeline'?183:248;
  text(c,step,0,top,25,mint,600,452,mono);
  line(c,0,top+33,422,top+33,'#76c7bd55');line(c,0,top+33,59,top+33,gold,3);
  text(c,label,0,top+111,47,white,600,454);
  const size=headline.length>8?59:headline.length>5?72:93;
  text(c,headline,0,top+218+15*(1-arrive),size,gold,600,450);
  const isPipeline=plate==='pipeline';
  lines.forEach((s,k)=>{
    const alpha=ease((elapsed-.05-k*(isPipeline?.31:.12))/.41);
    const py=top+307+k*(isPipeline?49:60);
    c.globalAlpha=.48+.52*alpha;
    dot(c,6,py-10,4,alpha>.5?mint:'#759a9f');
    text(c,s,25+(1-alpha)*12,py,isPipeline?26:29,white,500,425);
  });
  if(['screening','reference','pose','fishing','admet','appendix'].includes(plate)){
    for(let i=0;i<49;i++){
      const f=seed(i)*.68+.32;
      line(c,i*8.5,785,i*8.5,785-f*(10+10*sin(t*4+i*.44)),i/49<u?mint:'#39636c',2);
    }
  }
  c.restore();
  caption(c,act,t-acts[act][0]);
}
function finale(c:C,t:number){
  const elapsed=t-67,join=ease(elapsed/2.75),lock=ease((elapsed-1.1)/1.7);
  const cx=960,cy=361;
  glow(c,cx,cy,648,'#1cc4b44a');
  c.save();c.translate(cx,cy);
  for(let i=0;i<6;i++){
    const a=i*PI/3+1.21*(1-join)-PI/2,r=319-196*join;
    arc(c,0,0,r+18,a,.92,i%3===0?gold:'#6fe6d7',1.8);
    const x=r*cos(a),y=r*sin(a);
    c.save();c.globalAlpha=1-lock;
    dot(c,x,y,30,'#0f3e43');arc(c,x,y,30,0,PI*2,mint,2);c.textAlign='center';
    text(c,'0'+(i+1),x,y+9,26,white,500,80,mono);c.restore();
  }
  c.restore();
  c.save();c.globalAlpha=lock;
  const shade=c.createLinearGradient(0,173,0,527);
  shade.addColorStop(0,'#07192000');shade.addColorStop(.45,'#071920df');shade.addColorStop(.6,'#071920df');shade.addColorStop(1,'#07192000');
  c.fillStyle=shade;c.fillRect(0,173,1920,354);
  wordmark(c,960-176*2.46,411,176,elapsed-1.28);
  title(c,960,572,elapsed-2,37,true);
  c.textAlign='center';
  box(c,427,692,1066,71,36,'#382f22a0','#e0a23acc');
  text(c,'SHA-256 全链路可审计 · 提名分子仅作待实验验证计算探针',960,739,32,gold,600,1010);
  text(c,validation,960,809,26,white,500);
  text(c,repo,960,1032,24,mint,500,1500,mono);
  c.restore();caption(c,6,elapsed);
}
export function drawShowcase(c:C,ms:number,plates:Plates){
  const frame=Math.max(0,Math.min(4500,Math.round(ms*.06))),t=frame/60,act=actAt(t*1000);
  c.save();c.setTransform(c.canvas.width/1920,0,0,c.canvas.height/1080,0,0);
  c.textAlign='left';c.textBaseline='alphabetic';c.globalAlpha=1;
  space(c,t,act===0||act===6);
  if(act===0)opening(c,t);else if(act===6)finale(c,t);else workflow(c,t,act,plates);
  chrome(c,t,act);
  if(act>=1&&act<=5&&typeof window!=='undefined'&&window.location.port==='46770'){
    c.textAlign='right';text(c,'隔离演示  /  指标来自已签收案例',1822,1038,20,muted);c.textAlign='left';
  }
  const flash=Math.max(0,...acts.slice(1).map(([s])=>1-Math.abs(t-s)/.48));
  if(flash){c.globalAlpha=flash**2;glow(c,960,500,1240,'#77ffee52');}
  c.restore();
  return frame;
}
