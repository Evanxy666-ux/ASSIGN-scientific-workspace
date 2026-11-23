// Real Chromium and local PostgreSQL-backed API. The launcher supplies a disposable database and no Worker.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const origin='http://127.0.0.1:19082';
const receiptDir=process.env.ASSIGN_BROWSER_RECEIPTS;
async function main(){
  const browser=await chromium.launch({channel:'chrome',headless:true});
  const context=await browser.newContext({viewport:{width:1366,height:850}});
  const p=await context.newPage();
  const failures=[],writes=[],screens=[];
  p.on('pageerror',e=>failures.push(e.message));
  context.on('request',req=>{if(req.method()==='POST')writes.push(new URL(req.url()).pathname);});
  await context.route('**/*',async route=>{
    if(new URL(route.request().url()).origin!==origin)throw Error('Non-isolated browser request');
    return route.continue();
  });
  const screenshot=async name=>{if(receiptDir){await p.screenshot({path:path.join(receiptDir,name+'.png')});screens.push(name);}};
  try{
    const health=await (await context.request.get(origin+'/api/v1/health/local-review')).json();
    assert.equal(health.local_inputs_ready,true);assert.equal(health.external_execution_enabled,false);
    const owned=process.env.ASSIGN_BROWSER_RUN,owner=process.env.ASSIGN_BROWSER_OWNER;
    await p.goto(origin+'/tasks/?lang=en');
    await p.getByRole('heading',{name:'Task center',exact:true}).waitFor();
    const registration=async name=>{
      const form=p.getByRole('region',{name:'New study'});
      if(!await form.isVisible())await p.getByRole('button',{name:'New study',exact:true}).click();
      const another=p.getByRole('button',{name:'Start another study'});if(await another.isVisible())await another.click();
      await p.getByLabel('New study name').fill(name);
      await p.getByLabel('New study target').fill('P25440');
      await p.getByRole('button',{name:'Continue to molecules'}).click();
    };
    await registration('Synthetic task center fixture');
    // A lost response after the API commits must point back to the one existing study after reload.
    const endpoint=origin+'/api/v1/researches';
    let committed;
    await p.route(endpoint,async route=>{
      if(route.request().method()!=='POST')return route.continue();
      const res=await route.fetch();assert.equal(res.status(),200);committed=(await res.json()).id;return route.abort('failed');
    });
    await p.getByRole('button',{name:'Register study and inputs'}).click();
    await p.getByRole('button',{name:'Retry original request'}).waitFor();
    await p.unroute(endpoint);await p.reload();
    await p.getByRole('heading',{name:'Study registered'}).waitFor();
    await p.waitForURL(url=>url.searchParams.get('research')===committed);
    assert(committed);
    await p.getByText('Study details and archive',{exact:true}).click();
    await p.getByLabel('Display name',{exact:true}).fill('Synthetic task center label');
    await p.getByRole('button',{name:'Save details'}).click();
    await p.getByRole('heading',{name:'Synthetic task center label',exact:true}).waitFor();
    await p.getByRole('button',{name:'New study',exact:true}).click();
    await p.getByText('Study details and archive',{exact:true}).click();
    await p.getByRole('button',{name:'Archive study',exact:true}).click();
    await p.getByText('Study archived',{exact:false}).first().waitFor();
    await p.getByText('Study details and archive',{exact:true}).click();
    await p.getByRole('button',{name:'Restore study',exact:true}).click();
    await p.getByText('Study restored',{exact:false}).first().waitFor();
    await p.evaluate(()=>window.scrollTo(0,0));await screenshot('tasks-desktop');
    await registration('Synthetic task center fixture');
    await p.getByRole('button',{name:'Register study and inputs'}).click();
    await p.getByRole('heading',{name:'Matching studies'}).waitFor();
    await p.getByRole('button',{name:'Continue this study'}).click();
    await p.getByRole('heading',{name:'Study registered'}).waitFor();
    assert.equal(new URL(p.url()).searchParams.get('research'),committed);
    await registration('Synthetic task center fixture');
    await p.getByRole('button',{name:'Register study and inputs'}).click();
    await p.getByRole('button',{name:'Create a separate study'}).click();
    await p.getByRole('heading',{name:'Study registered'}).waitFor();
    const second=new URL(p.url()).searchParams.get('research');assert(second&&second!==committed);
    await p.getByRole('link',{name:'Import screening data',exact:true}).last().click();
    await p.getByRole('heading',{name:'Screening input'}).waitFor();
    assert.equal(new URL(p.url()).searchParams.get('research'),second);
    await p.goto(origin+'/research/?run='+owned);
    await p.waitForURL(url=>url.pathname==='/tasks/'&&url.searchParams.get('research')===owner&&url.searchParams.get('run')===owned);
    await p.getByRole('heading',{name:'Historical evidence replay'}).waitFor();
    assert.equal(await p.getByText('启动新的 Frozen Replay',{exact:true}).count(),0);
    await p.goto(origin+'/research/?research='+committed+'&run='+owned);
    await p.getByText(/linked run belongs to another study/).waitFor();
    await p.goto(origin+'/tasks/?research='+committed);
    await p.getByLabel('Interface language').selectOption('zh-CN');
    await p.getByRole('heading',{name:'任务中心',exact:true}).waitFor();
    await p.setViewportSize({width:390,height:844});
    await p.getByRole('button',{name:'打开导航'}).click();
    await p.getByRole('navigation').getByRole('link',{name:'筛选与候选'}).click();
    await p.getByRole('heading',{name:'初筛输入',exact:true}).waitFor();
    assert.equal(new URL(p.url()).searchParams.get('research'),committed);
    await p.goto(origin+'/tasks/?research='+committed);
    await p.getByRole('heading',{name:'任务中心'}).waitFor();
    assert(await p.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1));
    await p.getByText('此范围尚无运行记录。',{exact:true}).waitFor();
    await screenshot('tasks-mobile');
    assert.deepEqual(failures,[]);
    assert(writes.every(x=>x==='/api/v1/researches'||x.endsWith('/metadata')));
    const report={stage:'task-center',browser:'Chromium',storage:'disposable PostgreSQL',cases:['global and scoped task center','lost create acknowledgment and reload','metadata edit','archive and restore with activity','explicit continue and separate duplicate','import navigation','legacy run recovery','run/study mismatch guard','Chinese narrow-screen navigation'],screens,pageErrors:failures,externalCalls:0};
    console.log(JSON.stringify(report));if(receiptDir)fs.writeFileSync(path.join(receiptDir,'task-center-browser.json'),JSON.stringify(report,null,2));
  }finally{await browser.close();}
}
main().catch(e=>{console.error(e);process.exitCode=1;});

