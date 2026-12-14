'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),crypto=require('node:crypto');
const {chromium}=require(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright'));
const [mode,output,study,extra]=process.argv.slice(2);
assert(['candidate','formal'].includes(mode));
const official=mode==='formal';
const origin='http://127.0.0.1:'+(official?20770:46770);
const locationRoot=path.resolve(official?'D:/ASSIGN/media/promo':'D:/ASSIGN/qa/v073-narrated-showcase/promo');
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
      localStorage.setItem('assign.showcase.intro.seen.v2','1');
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
    // Compose a capture-only print view from complete live DOM elements.
    // Fit measured content instead of slicing a scrolled application shell.
    async function panel(name,locator,width=1030){
      action='frame '+name;
      await locator.first().waitFor({state:'attached'});await settle();
      const result=await locator.evaluateAll(async (sources,{name,width})=>{
        const layer=document.createElement('div');
        layer.id='showcase-print';
        layer.style.cssText='position:fixed;inset:0;z-index:2147483647;display:grid;place-items:center;background:linear-gradient(127deg,#ecf6f5,#fff 48%,#f2f7f6);overflow:hidden;color:#102d36';
        const style=document.createElement('style');
        style.textContent='#showcase-print *{animation:none!important;transition:none!important;box-sizing:border-box} #showcase-print :is(table,th,td){position:static!important;white-space:normal!important;overflow-wrap:anywhere!important} #showcase-print table{min-width:0!important;width:100%!important} #showcase-print :is(.table-wrap,.bp-heatmap,.dir-list,.manuscript-library){max-height:none!important;overflow:visible!important} #showcase-print .dir-list{width:100%} #showcase-print :is(.dir-study, .library-choice){width:100%} #showcase-print :is(.dir-study strong,.dir-study small){white-space:normal!important;overflow-wrap:anywhere}';
        style.textContent+=`
          #showcase-print .library-row{display:flex;align-items:center;gap:16px;border:1px solid #dae4e4;padding:16px;margin-top:14px;border-radius:10px}
          #showcase-print .library-row[aria-current=true]{background:#e0f5ee;border-color:#80cbbb}
          #showcase-print .library-choice{flex:1;display:grid;grid-template-columns:148px 72px 1fr;gap:9px;align-items:center;text-align:left;background:none;border:0;color:#15363c;font-size:17px}
          #showcase-print .library-choice small{grid-column:1/-1;font-size:16px;color:#316464}
          #showcase-print .library-row .actions{display:flex;gap:9px}
          #showcase-print .library-row .actions button{background:white;color:#11434b;border:1px solid #b3cbca;padding:8px 12px;border-radius:6px}
          #showcase-print .manuscript{font-size:16px;line-height:1.75;padding:22px}
          #showcase-print .manuscript header{letter-spacing:3px;color:#12726e;border-bottom:2px solid #135859}
          #showcase-print .manuscript :is(h2,h3,p,aside){margin-block:12px}
          #showcase-print .manuscript aside{background:#edf7f4;padding:16px 24px}
          #showcase-print .dir-study{border-bottom:1px solid #b7d5d2;padding:14px 9px}
          #showcase-print .case-cards,#showcase-print .panel{line-height:1.65}
          #showcase-print .bp-pair-card{line-height:1.8;padding:22px}
        `;
        const group=document.createElement('div');
        group.style.cssText='position:absolute;left:0;top:0;transform-origin:0 0;width:'+width+'px;display:grid;gap:14px;background:white;padding:22px;border:1px solid #b5d3d2;border-radius:14px;box-shadow:0 18px 36px #092c3212';
        for(const source of sources){
          const copy=source.cloneNode(true);
          copy.removeAttribute('id');
          copy.querySelectorAll('input[type=hidden],script,iframe').forEach(e=>e.remove());
          if(name==='wizard'||name==='cases'||name==='directory'){
            copy.style.lineHeight='1.9';
            copy.querySelectorAll('h3,p,label').forEach(el=>el.style.cssText+=';margin:14px 0;line-height:1.8');
          }
          if(name==='pipeline'){
            const steps=Array.from(copy.querySelectorAll('li>a'));
            if(steps.length!==6)throw Error('Missing steps');
            group.style.cssText='position:absolute;inset:0;background:#f0f8f7';
            steps.forEach((step,i)=>{
              step.style.cssText='position:absolute;display:grid;align-content:center;gap:20px;background:white;border-radius:14px;box-shadow:0 10px 30px #173b4412;text-decoration:none;border:1px solid #a8cfcd;padding:32px;width:550px;height:308px;left:'+(85+590*(i%3))+'px;top:'+(196+350*Math.floor(i/3))+'px';
              step.firstElementChild.style.cssText='font-size:35px;color:#10363c;white-space:normal;font-weight:650';
              step.lastElementChild.style.cssText='font-size:27px;color:#147d83';
              group.appendChild(step);
            });
            continue;
          }
          if(name==='directory'){
            copy.setAttribute('aria-label','科研研究');
            const rows=[...copy.querySelectorAll('.dir-study')];
            const targets=['Q01973','Q15391','P07550','P00918'];
            const picks=targets.map(a=>rows.find(row=>{
              const title=row.querySelector('strong')?.textContent.trim()||'';
              return row.textContent.includes(a)&&/^(ROR1\b|P2Y14R\b|ADRB2\b|CA2\b)/i.test(title)&&!/QA-|AGY-|fixture/i.test(title);
            }));
            if(picks.some(p=>!p))throw Error('Missing target');
            copy.replaceChildren(...picks);
            copy.style.cssText='display:grid;gap:12px;width:100%';
          }
          if(name==='screening'||name==='admet'){
            if(name==='screening'){
              const body=copy.tBodies[0],focus=[...body.rows].find(row=>row.textContent.includes('89380218'));
              if(focus)body.prepend(focus);
              for(const row of copy.rows)[...row.cells].slice(7).forEach(c=>c.remove());
              copy.querySelectorAll('img').forEach(img=>img.style.cssText='width:128px;height:72px;object-fit:contain');
            }
            [...copy.querySelectorAll('tbody')].forEach(body=>[...body.rows].slice(name==='admet'?9:5).forEach(row=>row.remove()));
            if(name==='admet')copy.querySelectorAll('tr').forEach(row=>[...row.cells].slice(7).forEach(cell=>cell.remove()));
          }
          if(name==='wizard')copy.querySelectorAll('details,form,.form-grid').forEach(e=>e.remove());
          if(name==='literature')copy.querySelectorAll('img').forEach(i=>i.style.cssText='width:100%;height:362px;object-fit:contain');
          if(name==='design'&&copy.tagName==='IMG')copy.style.cssText='width:100%;height:215px;object-fit:contain';
          if(name==='design'&&copy.tagName==='SECTION')copy.querySelectorAll(':scope > *:not(.sc-title,.sc-molecules,.sc-legend,.sc-qc)').forEach(e=>e.remove());
          if(name==='reports'){
            copy.querySelectorAll(':scope > *:not(header,h2,h3,p,aside)').forEach(e=>e.remove());
            if(copy.querySelector('p')?.textContent.includes('0 份分子身份匹配的结构预测'))copy.querySelector('aside')?.remove();
          }
          if(name==='appendix'){
            copy.open=true;
            copy.querySelectorAll('tbody tr:nth-child(n+6)').forEach(e=>e.remove());
            copy.querySelectorAll('code').forEach(e=>e.style.cssText='white-space:normal;overflow-wrap:anywhere;word-break:break-all');
          }
          if(name==='fishing')copy.style.cssText='width:100%;height:auto;max-height:none';
          group.appendChild(copy);
        }
        layer.append(style,group);document.body.append(layer);
        await Promise.all([...group.querySelectorAll('img')].map(e=>e.decode()));await document.fonts.ready;
        const w=Math.max(group.scrollWidth,group.offsetWidth),h=Math.max(group.scrollHeight,group.offsetHeight);
        const scale=name==='pipeline'?1:Math.min(1810/w,987/h);
        group.style.transform='translate('+((1920-w*scale)/2)+'px,'+((1080-h*scale)/2)+'px) scale('+scale+')';
        return {w,h,scale};
      },{name,width});
      try{await plate(name);meta.plates[name].fit=result;}
      finally{await page.locator('#showcase-print').evaluate(el=>el.remove());}
    }
    async function structure(name,caption){
      const png=await preview.screenshot({type:'png',scale:'device'});
      await page.evaluate(async ({png,name,caption})=>{
        const shot=new Image();shot.src='data:image/png;base64,'+png;await shot.decode();
        const canvas=document.createElement('canvas');canvas.id='pose-print';
        canvas.width=3840;canvas.height=2160;
        canvas.style.cssText='position:fixed;top:0;left:0;width:1920px;height:1080px;z-index:2147483647';
        const c=canvas.getContext('2d'),dark=name==='pose';
        const g=c.createRadialGradient(1920,1040,100,1920,1040,1800);
        g.addColorStop(0,dark?'#326168':'#fff');g.addColorStop(1,dark?'#102e37':'#ebf5f4');
        c.fillStyle=g;c.fillRect(0,0,3840,2160);
        const lift=document.createElement('canvas');lift.width=shot.width;lift.height=shot.height;
        const ctx=lift.getContext('2d');ctx.drawImage(shot,0,0);
        if(dark){
          const rgba=ctx.getImageData(0,0,lift.width,lift.height),p=rgba.data;
          // Key only the neutral viewer background. Preserve the recorded pose and ligand.
          for(let i=0;i<p.length;i+=4){
            const floor=Math.min(p[i],p[i+1],p[i+2]);
            const k=i/4;
            if(k%lift.width<4||k%lift.width>=lift.width-4||k<4*lift.width||k>=(lift.height-4)*lift.width)p[i+3]=0;
            else if(floor>242)p[i+3]=Math.min(p[i+3],(255-floor)*20);
            else if(p[i+1]>p[i]+20){p[i+1]=Math.min(255,p[i+1]*1.43);p[i+2]=Math.min(255,p[i+2]*1.33);}
          }
          ctx.putImageData(rgba,0,0);
          c.shadowBlur=48;c.shadowColor='#4ecab973';
        }
        const s=Math.min(3370/shot.width,1810/shot.height);
        c.drawImage(lift,(3840-lift.width*s)/2,96,lift.width*s,lift.height*s);
        c.shadowColor='transparent';c.fillStyle=dark?'#e2f5f1':'#115c65';c.font='600 58px "Segoe UI", "Microsoft YaHei"';
        c.textAlign='center';c.fillText(caption,1920,2040,3440);
        document.body.append(canvas);
      },{png:png.toString('base64'),caption,name});
      try{await plate(name);}finally{await page.locator('#pose-print').evaluate(e=>e.remove());}
    }
    await go('',{},null);await page.locator('.dir-study').first().waitFor();
    const studies=await context.request.get(origin+'/api/v1/researches',{maxRedirects:0}).then(r=>r.json());
    const research=studies.items.find(s=>s.id===study);assert.equal(research.target_accession,'Q15391');
    if(official)assert(studies.items.some(s=>s.target_accession==='Q01973'));
    meta.targets=['Q01973','Q15391','P07550','P00918'].filter(a=>studies.items.some(s=>s.target_accession===a));
    await page.getByRole('button',{name:'科研研究',exact:true}).click();await settle();
    await panel('directory',page.locator('.dir-list').first(),980);
    await go('cases',{},null);await panel('cases',page.locator('.case-cards article.panel').first(),810);
    await go('candidates');await tid('candidate-comparison').waitFor();
    const row=tid('candidate-row').filter({has:page.getByRole('button',{name:'89380218',exact:true})}).first();
    await row.getByRole('button',{name:'89380218',exact:true}).click();
    await tid('candidate-structure').filter({hasText:'89380218'}).first().waitFor();
    await panel('pipeline',page.locator('.study-pipeline').first());
    await panel('screening',row.locator('xpath=ancestor::table[1]'),1120);
    await plate('molecule',tid('candidate-structure').locator('img.mol-image').first(),true);
    const work=await api('workspace');
    const version=work.versions.find(v=>v.row_count===14&&v.unique_count===13);assert(version);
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
    const leadFig=page.locator('.literature-workspace .evidence-molecules figure').filter({hasText:'PPTN'}).first();
    await panel('literature',leadFig,600);
    const lead=(await leadFig.innerText()).match(/PPTN/)[0];
    await go('literature',{section:'pdb'},source);
    await tid('literature-tabs').waitFor();
    await go('binding-predictions',{bpTab:'tasks'});
    const form=page.getByRole('button',{name:'新建云端方案',exact:true});
    await form.waitFor();await form.click(); // local disclosure only; all POST requests are denied
    await panel('wizard',page.locator('.cloud-wizard').first(),870);
    const inputs=await api('binding-predictions/alignment-inputs',source);
    const models=inputs.inputs.filter(m=>m.id&&m.source_sha256);
    const model=models.find(m=>m.role==='PARENT'&&m.label==='89380218'&&m.seed===17)??models.find(m=>m.label?.startsWith('89380218')&&!m.label.includes('-SC1'));
    assert(model,'NO_REGISTERED_MODEL');
    const pdb=models.find(m=>m.role==='REFERENCE'&&m.label?.includes(official?'9J0I':'9J0B'));
    assert(pdb,'REFERENCE_REQUIRED');
    const reference=pdb.label.match(/9J0[IB]/)[0];
    const catalog=await api('binding-predictions/analysis-jobs',source);
    const run=(await api('binding-predictions/workspace',source)).predictions.runs.find(r=>r.pose_id===model.id);
    const parent=model.label.match(/^89380218/)[0];
    const pair=catalog.pairs.find(r=>r.method==='HEAVY_ATOM_DISTANCE'&&r.threshold===4&&[r.left_pose,r.right_pose].includes(model.id)&&[r.left_pose,r.right_pose].includes(pdb.id));
    const analysis=catalog.analyses.find(r=>r.method==='NEW_PLIP'&&r.pose_id===model.id);
    assert(pair&&analysis&&run?.qualifications.affinity==='QUALIFIED','STRUCTURE_EVIDENCE_REQUIRED');
    const result=await api('binding-predictions/analysis-jobs/results/pair/'+pair.id,source);
    const contacts=await api('binding-predictions/analysis-jobs/results/analysis/'+analysis.id,source);
    assert(contacts.status==='COMPUTED'&&contacts.contacts.length&&Number.isFinite(result.jaccard)&&Number.isFinite(run.affinity.ic50_like_nm));
    const plip=String(contacts.contacts.length),ic50=run.affinity.ic50_like_nm.toFixed(1);
    const jaccard=String(Number(result.jaccard.toPrecision(5)));
    await go('binding-predictions',{bpTab:'structure',bpPose:pdb.id,bpMode:'separate'},source);
    const preview=page.locator('[data-viewer-side="left"] canvas[data-testid="verified-coordinate-preview"][data-state="ready"]').first();
    await preview.waitFor({timeout:45000});await page.waitForTimeout(800);
    await structure('reference','PDB  '+pdb.label);
    await go('binding-predictions',{bpTab:'structure',bpPose:model.id,bpMode:'separate'},source);
    await preview.waitFor({timeout:45000});await page.waitForTimeout(800);
    meta.pose_sha256=model.source_sha256;meta.structure_study=source;
    assert((await preview.getAttribute('aria-label')||'').includes(parent)||await page.locator('[data-viewer-side="left"] .bp-side-head > label > select').first().inputValue()===model.id);
    await structure('pose',parent+'   /   预测 IC50-like  '+ic50+' nM     ·     '+plip+' PLIP');
    await go('binding-predictions',{bpTab:'residues',bpContactJob:pair.job_id,bpMethod:pair.method,bpThreshold:'4'},source);
    const jobs=page.getByLabel('分析任务',{exact:false}).first();
    if(await jobs.isVisible()&&await jobs.evaluate((el,id)=>[...el.options].some(o=>o.value===id),pair.job_id)){
      await jobs.selectOption(pair.job_id);await settle();
    }
    const heat=tid('residue-heatmap');
    const cell=heat.getByRole('button').filter({hasText:jaccard}).first();
    await cell.waitFor();await cell.click();await settle();
    const comp=page.locator('.bp-residue-layout').first();
    assert((await comp.locator('.bp-pair-card strong').first().innerText()).includes(jaccard),'MISMATCHED_CONTACTS');
    await panel('prediction',comp,1080);
    await go('target-fishing');
    const chart=tid('fishing-return').first().locator('svg[data-research-figure]');
    await chart.waitFor();assert.equal(await chart.locator('g').count(),20);
    assert.equal(await tid('fishing-return').first().getAttribute('data-provenance'),'WORKFLOW_FIXTURE');
    const clearance=await chart.locator('g').evaluateAll(rows=>Math.min(...rows.map(r=>{
      const rect=r.querySelector('rect').getBoundingClientRect(),label=r.querySelector('text').getBoundingClientRect();
      return rect.left-label.right;
    })));
    assert(clearance>=12,'CHART_COLLISION');meta.min_label_clearance=clearance;
    await panel('fishing',chart,825);
    await go('syncraft');
    const parentChoice=page.getByLabel('选择母体',{exact:true}).first();
    if(await parentChoice.isVisible()){
      const value=await parentChoice.evaluate(s=>[...s.options].find(o=>o.label.includes('89380218'))?.value);
      if(value)await parentChoice.selectOption(value);
    }
    const child=page.getByLabel('已接纳衍生物',{exact:true}).first();
    await child.waitFor();
    const choice=await child.evaluate((s,name)=>[...s.options].find(o=>o.label.includes(name))?.value,official?'89380218-SC1':'89380218-R1');
    assert(choice);await child.selectOption(choice);
    await settle();
    const childLabel=await child.evaluate(s=>s.selectedOptions[0].label);
    if(official)await panel('design',tid('molecule-comparison').first(),960);
    else await panel('design',page.locator('.sc-controls p, .sc-generate img').filter({visible:true}),980);
    await go('syncraft',{section:'properties'});
    const compare=tid('batch-admet').getByRole('button',{name:'多分子横向对比',exact:true}).first();
    await compare.waitFor();if(await compare.getAttribute('aria-expanded')!=='true')await compare.click();
    const admet=tid('batch-admet-comparison').first();
    await admet.waitFor();const endpoints=await admet.locator('tbody tr').count();
    assert(endpoints>0);await panel('admet',admet,900);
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
    await panel('library',library,1100);await panel('reports',report,940);
    const rows=current.article.table.rows,derivative=rows.find(r=>r[0]!==parent&&childLabel.includes(r[0]));
    const original=rows.find(r=>r[0]===parent);
    assert(derivative&&original&&reports.some(r=>r.article)&&await library.locator('[data-locale="en"]').count()>0);
    const populated=original.slice(4,9).some(v=>/\d/.test(v));
    const figures=populated?[1,2,3,4]:[1,3,4];
    const number=v=>String(v).match(/\d+(?:\.\d+)?/)?.[0]??null;
    const facts={parent,child:derivative[0],rows:version.row_count,unique:version.unique_count,lead,reference,ic50,jaccard,plip,
      retention:number(derivative[7]),childPlip:number(derivative[8]),polished:meta.fact_lock==='PASSED',columns:original.length,
      appendix:current.article.provenance_appendix.length,figures,rule:derivative[1].includes('规则'),endpoints};
    if(official){
      assert(populated&&ic50==='293.9'&&plip==='15'&&Math.abs(Number(jaccard)-.5517)<.0001&&facts.child==='89380218-SC1'&&facts.retention==='88.89'&&facts.childPlip==='14'&&facts.polished,'FORMAL_METRIC_MISMATCH');
      assert(number(original[4])===ic50&&number(original[8])===plip&&Math.abs(Number(number(original[6]))-Number(jaccard))<.0001,'FORMAL_TABLE_MISMATCH');
    }
    meta.facts=facts;console.log('FACTS',JSON.stringify(facts));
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
    await panel('appendix',appendix,1080);
    meta.table_columns=await report.locator('table').first().locator('thead tr').first().locator('th').count();
    meta.appendix_rows=current.article.provenance_appendix.length;
    if(official)assert(meta.table_columns===18&&meta.appendix_rows===110,'FORMAL_TABLE_OR_APPENDIX_MISMATCH');
    assert.equal(meta.denied,0,'Unexpected non-local or mutating request');
    fs.writeFileSync(path.join(output,'capture.json'),JSON.stringify(meta,null,2));
  }finally{await browser.close();}
}
run().catch(e=>{console.error(action,e.name,(e.message||'').split('\n')[0].slice(0,160),e.stack?.match(/capture_showcase_plates\.cjs:\d+/)?.[0]);process.exitCode=1;});
