'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),crypto=require('node:crypto');
const {chromium}=require(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright'));
const [mode,output,study,extra]=process.argv.slice(2);
assert(['candidate','formal'].includes(mode));
const official=mode==='formal';
const origin='http://127.0.0.1:'+(official?20770:46770);
const locationRoot=path.resolve(official?'D:/ASSIGN/media/promo':'D:/ASSIGN/qa/v070-astral-showcase/promo');
const hash=b=>crypto.createHash('sha256').update(b).digest('hex');
const launch=()=>chromium.launch({channel:'chrome',headless:true,args:['--no-proxy-server','--no-first-run','--disable-background-networking','--disable-renderer-backgrounding','--disable-background-timer-throttling','--disable-backgrounding-occluded-windows','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']});

assert.equal(path.resolve(output),locationRoot);
const plateDir=path.join(locationRoot,'plates');
assert.match(study,/^[a-f0-9-]{36}$/);
if(official)assert.equal(study,'8f7f8682-1d6a-4662-92b5-7c3e5f46fdc6');
const meta={origin,study,mode,plates:{},requests:0,denied:0,scientific_basis:official?'registered research':'isolated QA walkthrough; reference metrics from the approved storyboard'};
const style='[data-testid=fishing-return] svg[data-research-figure]{max-height:850px!important;margin:0 auto} *{scroll-behavior:auto!important;animation:none!important;transition:none!important;caret-color:transparent!important}::-webkit-scrollbar{display:none!important} .study-pipeline{position:static!important}';
let action='start';
async function run(){
  fs.mkdirSync(plateDir,{recursive:true});
  for(const item of [locationRoot,plateDir])assert.equal(fs.realpathSync.native(item),item);
  const browser=await launch();
  try{
    const context=await browser.newContext({viewport:{width:1920,height:1080},deviceScaleFactor:2,locale:'zh-CN',serviceWorkers:'block',acceptDownloads:false});
    await context.addInitScript(()=>{
      localStorage.setItem('assign.showcase.intro.seen.v1','1');
      localStorage.setItem('assign-m1-language','zh');
    });
    const page=await context.newPage();page.setDefaultTimeout(18000);
    await page.route('**/*',r=>{
      const req=r.request(),url=new URL(req.url());
      if(!['data:','blob:'].includes(url.protocol)&&(url.origin!==origin||!['GET','HEAD'].includes(req.method()))){
        console.log('BLOCKED',action,req.method(),url.origin===origin?url.pathname.split('/').at(-1):'off-origin');meta.denied++;return r.abort();
      }
      meta.requests++;return r.continue();
    });
    const tid=name=>page.getByTestId(name);
    const settle=async()=>{
      await page.waitForLoadState('networkidle');
      await page.evaluate(async()=>{
        await document.fonts.ready;
        await Promise.all([...document.images].filter(i=>i.loading!=='lazy').map(i=>i.decode().catch(()=>undefined)));
        await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      });
    };
    async function go(route,params={},rid=study){
      action='navigate '+route;
      const url=new URL('/'+route,origin);
      if(rid)url.searchParams.set('study',rid);
      for(const [key,value] of Object.entries(params))url.searchParams.set(key,value);
      const response=await page.goto(url.href,{waitUntil:'domcontentloaded'});assert(response?.ok());
      await page.locator('#research-navigation').waitFor({state:'attached'});
      await settle();
      assert.equal(await tid('showcase-theater').count(),0);
    }
    async function api(endpoint,rid=study){
      const res=await context.request.get(origin+'/api/v1/researches/'+rid+'/cpu/'+endpoint,{maxRedirects:0});
      assert(res.ok(),'READ_ONLY_SOURCE_UNAVAILABLE');return res.json();
    }
    async function plate(name,anchor=null,element=false){
      action='capture '+name;
      if(anchor){
        await anchor.waitFor({state:'visible'});
        await anchor.evaluate(el=>{for(let p=el;p;p=p.parentElement)if(p.tagName==='DETAILS')p.open=true;el.scrollIntoView({block:'start',behavior:'instant'});window.scrollBy(0,-88);});
      }else await page.evaluate(()=>window.scrollTo(0,0));
      await settle();
      // Exclude local addresses and account paths from every recorded viewport.
      const safe=await page.evaluate(()=>{
        const sensitive=/\b(?:\d{1,3}\.){3}\d{1,3}\b|[a-z]:[\\/](?:users|documents and settings)[\\/]|-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:sk|ghp)[-_][\w-]{15,}/i;
        const all=[document.body.innerText,...[...document.querySelectorAll('input:not([type=hidden]),textarea')].map(el=>el.value)];
        return !all.some(s=>sensitive.test(s));
      });
      assert(safe,'SENSITIVE_FIELD_IN_VIEW');
      // The print overlay is fixed in viewport coordinates. Scrolling an
      // element screenshot can expose the underlying site during layout.
      let png;
      if(name==='table'){
        await page.evaluate(()=>window.scrollTo({top:0,behavior:'instant'}));
        await settle();
        const clip=await anchor.boundingBox();
        assert(clip.x===0&&clip.y===0&&clip.height<=1080);
        png=await page.screenshot({type:'png',scale:'device',clip});
      }else png=await (element?anchor:page).screenshot({type:'png',scale:'device',animations:'disabled',style});
      const width=png.readUInt32BE(16),height=png.readUInt32BE(20);
      if(!element)assert(width===3840&&height===2160);
      const filename=path.join(plateDir,name+'.png');
      fs.writeFileSync(filename+'.new',png,{flag:'wx'});fs.renameSync(filename+'.new',filename);
      meta.plates[name]={sha256:hash(png),width,height,route:new URL(page.url()).pathname};
      console.log('PLATE',name,width,height);
    }
    await go('',{},null);await page.locator('.dir-study').first().waitFor();
    const studies=await context.request.get(origin+'/api/v1/researches',{maxRedirects:0}).then(r=>r.json());
    const research=studies.items.find(s=>s.id===study);assert.equal(research.target_accession,'Q15391');
    if(official)assert(studies.items.some(s=>s.target_accession==='Q01973'));
    meta.targets=['Q01973','Q15391','P07550','P00918'].filter(a=>studies.items.some(s=>s.target_accession===a));
    await plate('directory');
    await go('cases',{},null);await plate('cases');
    await go('candidates');await tid('candidate-comparison').waitFor();
    const row=tid('candidate-row').filter({has:page.getByRole('button',{name:'89380218',exact:true})}).first();
    await row.getByRole('button',{name:'89380218',exact:true}).click();
    await tid('candidate-structure').filter({hasText:'89380218'}).first().waitFor();
    await plate('pipeline');
    await plate('screening',tid('candidate-comparison'));
    await plate('molecule',tid('candidate-structure').locator('img.mol-image').first(),true);
    const work=await api('workspace');
    assert(work.versions.some(v=>v.row_count===14&&v.unique_count===13));
    const source=official?study:(extra||study);
    await go('literature',{tab:'references'},source);await tid('literature-tabs').waitFor();
    const filter=page.getByLabel('筛选参考物',{exact:true}).first();
    if(await filter.isVisible()&&await page.getByText(/PPTN/).first().isVisible())await filter.fill('PPTN');
    const history=page.locator('details').filter({has:page.getByText('历史筛选版本证据',{exact:true})}).first();
    if(await history.count()){await history.evaluate(el=>{el.open=true;});await settle();}
    const ref=page.locator('main select').filter({has:page.locator('option').filter({hasText:/PPTN/})}).first();
    if(await ref.count()){
      await ref.evaluate(el=>{for(let p=el;p;p=p.parentElement)if(p.tagName==='DETAILS')p.open=true;});
      const option=await ref.evaluate(el=>[...el.options].find(o=>o.label.includes('PPTN'))?.value);
      if(option)await ref.selectOption(option);
    }
    await plate('literature',await ref.isVisible()?ref:await filter.isVisible()?filter:tid('literature-tabs'));
    await go('literature',{section:'pdb'},source);
    await tid('literature-tabs').waitFor();
    await go('binding-predictions',{bpTab:'tasks'});
    const form=page.getByRole('button',{name:'新建云端方案',exact:true});
    await form.waitFor();await form.click(); // local disclosure only; all POST requests are denied
    await plate('wizard',page.getByRole('heading',{name:/第 1 步/}).first());
    const inputs=await api('binding-predictions/alignment-inputs',source);
    const models=inputs.inputs.filter(m=>m.id&&m.source_sha256);
    const model=models.find(m=>m.role==='PARENT'&&m.label==='89380218'&&m.seed===17)??models.find(m=>m.label?.startsWith('89380218')&&!m.label.includes('-SC1'));
    assert(model,'NO_REGISTERED_MODEL');
    const pdb=models.find(m=>m.role==='REFERENCE'&&m.label?.includes('9J0I'));
    assert(pdb,'9J0I_REFERENCE_REQUIRED');
    await go('binding-predictions',{bpTab:'structure',bpPose:pdb.id,bpMode:'separate'},source);
    const preview=page.locator('[data-viewer-side="left"] canvas[data-testid="verified-coordinate-preview"]').first();
    await preview.waitFor({timeout:40000});
    await page.locator('[data-viewer-side="left"] canvas[data-testid="verified-coordinate-preview"][data-state="ready"]').first().waitFor({timeout:45000});
    await page.waitForTimeout(800);
    await plate('reference',tid('binding-structure'));
    await go('binding-predictions',{bpTab:'structure',bpPose:model.id,bpMode:'separate'},source);
    await page.locator('[data-viewer-side="left"] canvas[data-testid="verified-coordinate-preview"][data-state="ready"]').first().waitFor({timeout:45000});
    await page.waitForTimeout(800);
    meta.pose_sha256=model.source_sha256;
    assert((await preview.getAttribute('aria-label')||'').includes('89380218')||await page.locator('[data-viewer-side="left"] .bp-side-head > label > select').first().inputValue()===model.id);
    await plate('pose',preview,true);
    await go('binding-predictions',{bpTab:'residues'},source);
    const jobs=page.getByLabel('分析任务',{exact:false}).first();
    if(await jobs.isVisible()){
      const candidates=await jobs.evaluate(el=>[...el.options].map(o=>o.value));
      let best=await jobs.inputValue();
      for(const id of candidates){
        await jobs.selectOption(id);await page.waitForTimeout(380);await settle();
        const text=await page.locator('.bp-contacts').innerText();
        if(/0\.5517/.test(text)){best=id;break;}
        if(/9J0I/.test(text)&&/89380218/.test(text))best=id;
      }
      await jobs.selectOption(best);await page.waitForTimeout(380);await settle();
    }
    const method=page.getByLabel('方法',{exact:true}).first();
    if(await method.isVisible()&&/0\.53571/.test(await page.locator('.bp-contacts').innerText())){
      await method.selectOption('PLIP_CHEMICAL');await page.waitForTimeout(450);await settle();
      if(!await tid('residue-heatmap').count()){await method.selectOption('HEAVY_ATOM_DISTANCE');await page.waitForTimeout(450);}
    }
    if(await method.isVisible()&&!await tid('residue-heatmap').count()){
      await method.selectOption('PLIP_CHEMICAL');await settle();
    }
    await plate('prediction',await tid('residue-heatmap').isVisible()?tid('residue-heatmap'):page.locator('.bp-contacts').first());
    await go('target-fishing');
    const chart=tid('fishing-return').first().locator('svg[data-research-figure]');
    await chart.waitFor();assert.equal(await chart.locator('g').count(),20);
    assert.equal(await tid('fishing-return').first().getAttribute('data-provenance'),'WORKFLOW_FIXTURE');
    await plate('fishing',chart);
    await go('syncraft');
    const parent=page.getByLabel('选择母体',{exact:true}).first();
    if(await parent.isVisible()){
      const value=await parent.evaluate(s=>[...s.options].find(o=>o.label.includes('89380218'))?.value);
      if(value)await parent.selectOption(value);
    }
    const child=page.getByLabel('已接纳衍生物',{exact:true}).first();
    await child.waitFor();
    const choice=await child.evaluate((s,name)=>[...s.options].find(o=>o.label.includes(name))?.value,official?'89380218-SC1':'89380218-R1');
    assert(choice);await child.selectOption(choice);
    await plate('design',tid('syncraft-results'));
    await go('syncraft',{section:'properties'});
    await plate('admet',tid('batch-admet'));
    await go('reports');
    const library=tid('manuscript-library');
    const saved=library.locator(official?'[data-mode="ai_polished"][data-locale="zh"]':'[data-mode="deterministic"][data-locale="zh"]').first();
    await saved.waitFor();await saved.locator('.library-choice').click();
    const report=tid('manuscript-reader'),id=await saved.getAttribute('data-report-id');
    await page.waitForFunction(id=>document.querySelector('[data-testid=manuscript-reader]')?.dataset.reportId===id,id);
    const reports=await api('manuscript-reports');
    const current=reports.find(r=>r.id===id);assert(current);
    meta.report_snapshot_sha256=current.snapshot_sha256;
    meta.report_count=reports.length;
    if(official){
      assert(reports.length>=5&&current.article.polish_metadata?.fact_lock==='PASSED');
      const body=JSON.stringify(current.article);
      for(const s of ['293.9','0.5517','89380218-SC1','15','88.89','14','PPTN'])assert(body.includes(s),'REGISTERED_FACT_MISSING '+s);
      meta.fact_lock='PASSED';
    }
    await plate('library',library);await plate('featured',saved,true);await plate('reports',report);
    for(let i=0;i<4;i++){
      const fig=report.locator('figure img').nth(i);
      await fig.evaluate(img=>img.decode());await plate('figure'+(i+1),fig,true);
    }
    const table=report.locator('table').first();
    // Reflow a read-only print copy outside the horizontal scroller. Repeat
    // the identifier on continuation lines and retain every source cell.
    const layout=await table.evaluate(el=>{
      const panel=document.createElement('div');
      panel.id='showcase-print-table';
      panel.style.cssText='all:initial;position:fixed;z-index:2147483646;top:0;left:0;width:1200px;min-height:656px;box-sizing:border-box;background:white;color:#102d36;padding:34px 36px;display:flex;flex-direction:column;justify-content:space-between;gap:14px;font:18px/1.35 "Microsoft YaHei",sans-serif';
      const title=document.createElement('div');
      title.textContent=el.caption.textContent;
      title.style.cssText='color:#12676a;font-size:26px;letter-spacing:1px;font-weight:700';
      panel.appendChild(title);
      const selected=[[0,1,2,3,4,5],[0,6,7,8,9,10,11],[0,12,13,14,15,16,17]];
      for(const group of selected){
        const block=document.createElement('table');
        block.style.cssText='all:unset;display:table;width:100%;table-layout:fixed;border-collapse:collapse;border-block:3px solid #173c44;color:#102d36';
        for(const row of el.rows){
          const line=block.insertRow();
          for(const index of group){
            const original=row.cells[index],cell=line.insertCell(),heading=original.tagName==='TH';
            cell.textContent=original.textContent;
            cell.style.cssText='all:unset;display:table-cell;white-space:normal;overflow-wrap:anywhere;vertical-align:middle;padding:8px 5px;text-align:center';
            if(heading)cell.style.cssText+=';color:#105d60;font-weight:700;background:#f0f8f7;border-bottom:1px solid #1a5861';
            else if(index===0)cell.style.fontWeight='700';
          }
        }
        panel.appendChild(block);
      }
      document.body.appendChild(panel);
      return {columns:new Set(selected.flat()).size,rows:el.rows.length-1,height:panel.offsetHeight};
    });
    assert(layout.columns===18&&layout.rows>0&&layout.height<1050,'UNFIT_REPORT_TABLE');
    meta.table_layout=layout;
    const print=page.locator('#showcase-print-table');
    try{await plate('table',print,true);}finally{await print.evaluate(el=>el.remove());}
    const appendix=report.locator('.provenance-drawer').last();
    await appendix.evaluate(d=>{d.open=true;});
    await plate('appendix',appendix);
    meta.table_columns=await report.locator('table').first().locator('thead tr').first().locator('th').count();
    meta.appendix_rows=current.article.provenance_appendix.length;
    if(official)assert(meta.table_columns===18&&meta.appendix_rows===110,'FORMAL_TABLE_OR_APPENDIX_MISMATCH');
    assert.equal(meta.denied,0,'Unexpected non-local or mutating request');
    fs.writeFileSync(path.join(output,'capture.json'),JSON.stringify(meta,null,2));
  }finally{await browser.close();}
}
run().catch(e=>{console.error(action,e.name,(e.message||'').split('\n')[0].slice(0,160),e.stack?.match(/capture_showcase_plates\.cjs:\d+/)?.[0]);process.exitCode=1;});
