'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),crypto=require('node:crypto');
const {chromium}=require(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright'));
const [mode,output,count='4500',workers='4']=process.argv.slice(2);
assert(['candidate','formal'].includes(mode));
const official=mode==='formal';
const origin='http://127.0.0.1:'+(official?20770:46770);
const locationRoot=path.resolve(official?'D:/ASSIGN/media/promo':'D:/ASSIGN/qa/v073-narrated-showcase/promo');
const hash=b=>crypto.createHash('sha256').update(b).digest('hex');
const launch=()=>chromium.launch({channel:'chrome',headless:true,args:['--no-proxy-server','--no-first-run','--disable-background-networking','--disable-renderer-backgrounding','--disable-background-timer-throttling','--disable-backgrounding-occluded-windows','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']});

const total=Number(count);
async function run(){
  const browser=await launch();
  const started=Date.now();
  try{
    const pages=await Promise.all(Array.from({length:Number(workers)},async()=>{
      const page=await browser.newPage({viewport:{width:1920,height:1080},deviceScaleFactor:1});
      await page.route('**/*',r=>new URL(r.request().url()).origin===origin&&r.request().method()==='GET'?r.continue():r.abort());
      await page.goto(origin+'/showcase-render?mode=full75&plates=1',{waitUntil:'domcontentloaded'});
      await page.waitForFunction(()=>typeof window.__ASSIGN_SHOWCASE_SEEK__==='function',null,{timeout:90000});
      const canvas=page.getByTestId('showcase-canvas');
      assert.equal(await canvas.getAttribute('data-plates'),'21','Incomplete plate load');
      assert.equal(await canvas.getAttribute('data-measured'),'true','Unbound plate measurements');
      return page;
    }));
    const render=async(page,index)=>{
      const frame=await page.evaluate(async i=>{
        const number=window.__ASSIGN_SHOWCASE_SEEK__(i*1000/60);
        await new Promise(ok=>requestAnimationFrame(()=>requestAnimationFrame(ok)));
        const canvas=document.querySelector('canvas[data-testid=showcase-canvas]');
        if(number!==i||canvas.width!==1920||canvas.height!==1080)throw Error('Frame clock mismatch');
        const blob=await new Promise(ok=>canvas.toBlob(ok,'image/jpeg',.985));
        const data=await new Promise((ok,bad)=>{
          const reader=new FileReader();reader.onerror=bad;reader.onload=()=>ok(reader.result);reader.readAsDataURL(blob);
        });
        return data.split(',')[1];
      },index);
      const bytes=Buffer.from(frame,'base64');assert(bytes.length>12000);
      return bytes;
    };
    await pages[0].evaluate(()=>window.__ASSIGN_SHOWCASE_SEEK__(13100));
    await pages[0].getByTestId('showcase-canvas').screenshot({path:path.join(output,'ASSIGN_v0.7_Poster_1080p.png'),animations:'disabled'});
    const inFlight=pages.map((page,i)=>render(page,i));
    const schedule=crypto.createHash('sha256');
    for(let i=0;i<total;i++){
      const k=i%pages.length,buffer=await inFlight[k];
      if(i+pages.length<total)inFlight[k]=render(pages[k],i+pages.length);
      schedule.update(buffer);
      if(!process.stdout.write(buffer))await new Promise(resolve=>process.stdout.once('drain',resolve));
      if(i%300===0||i===total-1)console.error('frame',i+1,'of',total,'elapsed_s',Math.round((Date.now()-started)/1000));
    }
    fs.writeFileSync(path.join(output,'clock.json'),JSON.stringify({width:1920,height:1080,fps:60,frames:total,first:0,last:total-1,origin,jpeg_stream_sha256:schedule.digest('hex')}));
  }finally{await browser.close();}
}
run().catch(e=>{console.error(e.name,e.message.substring(0,196));process.exitCode=1;});