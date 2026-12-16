'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),crypto=require('node:crypto');
const {chromium}=require(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright'));
const qa='D:/ASSIGN/qa/v082-biological-english-showcase',dir=qa+'/structures';
const check=()=>{
 const h=JSON.parse(fs.readFileSync(qa+'-handoff/handoff_state.json','utf8'));
 if(!process.env.V082_QA_LEASE||h.active_lease_id!==process.env.V082_QA_LEASE)process.exit(3);
 assert.equal(h.gate,'CANDIDATE');assert.equal(h.active_owner,'CODEX');
};
const sha=buf=>crypto.createHash('sha256').update(buf).digest('hex');
const total={V1:450,V2:450,V3:180,V4:222,V5:210,V6:480};
const [mode,...keys]=process.argv.slice(2);
async function run(){
 check();assert(['frames','references','inspect'].includes(mode));
 const br=await chromium.launch({channel:'chrome',headless:true,args:['--disable-background-networking','--no-first-run','--disable-background-timer-throttling','--disable-renderer-backgrounding','--enable-gpu','--ignore-gpu-blocklist','--host-resolver-rules=MAP * ~NOTFOUND']});
 try{
 const page=await br.newPage({serviceWorkers:'block'});
 page.on('pageerror',e=>console.error(e.stack));page.on('console',m=>console.log(m.text().slice(0,180)));
 const base='http://127.0.0.1:46770/';
 await page.route('**/*',route=>{
   const url=route.request().url();
   if(url===base)return route.fulfill({contentType:'text/html',body:'<!DOCTYPE html><script type="module" src="./molecule.js"></script>'});
   if(!url.startsWith(base))return route.abort();
   const k=url.slice(base.length);
   const file=new Map([['molecule.js',path.join(__dirname,'showcase_molecule.mjs')],['geometry.json',dir+'/geometry.json'],
     ...['three.module.js','three.core.js'].map(x=>[x,qa+'/webgl/node_modules/three/build/'+x])]).get(k);
   return file?route.fulfill({path:file,contentType:k.endsWith('json')?'application/json':'text/javascript'}):route.abort();
 });
 await page.goto(base);await page.waitForFunction(()=>typeof window.frame==='function',null,{timeout:14000});
 for(const key of keys.length?keys:Object.keys(total)){
   check();assert(Object.hasOwn(total,key));
   const n=total[key],r=({V1:164,V2:369,V6:271})[key]??Math.round(n*.65);
   const run=mode==='frames',dest=dir+'/'+key;
   const begin=Date.now();
   const fd=run?fs.openSync(dest+'.mjpg.new','w'):null,digest=crypto.createHash('sha256');
   try{
     for(const i of run?Array.from({length:n},(_,i)=>i):mode==='references'?[r]:[0,r,n-1]){
       if(!(i%45)){check();console.log(key,i,Math.round((Date.now()-begin)/100)/10)}
       const jpg=await page.evaluate(([k,i,n,type])=>window.frame(k,i,n,type),[key,i,n,mode]);
       const pixels=Buffer.from(jpg.split(',')[1],'base64');
       if(run){digest.update(pixels);fs.writeFileSync(fd,pixels)}
       else if(mode==='references'){
          assert.equal(pixels.readUInt32BE(16),3840);assert.equal(pixels.readUInt32BE(20),2160);
          const p=dest+'-reference.png';if(fs.existsSync(p))assert.equal(sha(fs.readFileSync(p)),sha(pixels));
          else fs.writeFileSync(p,pixels,{flag:'wx'});
          console.log(key,sha(pixels));
       }else fs.writeFileSync(dest+'-'+i+'.jpg',pixels);
     }
   }finally{if(run)fs.closeSync(fd)}
   if(run){
     check();fs.renameSync(dest+'.mjpg.new',dest+'.mjpg');
     const log={shot:key,frames:n,sha256:digest.digest('hex'),fps:60,sampling:[3840,2160],output:[1920,1080],
       code:sha(fs.readFileSync(path.join(__dirname,'showcase_molecule.mjs'))),geometry:sha(fs.readFileSync(dir+'/geometry.json'))};
     fs.writeFileSync(dest+'-frames.json',JSON.stringify(log,null,2));
   }
 }
 }finally{await br.close()}
}
run().catch(e=>{console.error(e);process.exitCode=1});
