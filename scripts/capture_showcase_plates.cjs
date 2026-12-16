'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),crypto=require('node:crypto');
const {chromium}=require(path.join(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright'));
const [mode,output,study]=process.argv.slice(2);
assert.equal(mode,'candidate');
const qa=path.resolve('D:/ASSIGN/qa/v082-biological-english-showcase');
const evidence=path.join(qa,'evidence'),origin='http://127.0.0.1:46770';
const locationRoot=path.join(qa,'promo');
const data=JSON.parse(fs.readFileSync(path.join(evidence,'replay.json'),'utf8'));
assert.equal(data.study,'1df9f10d-c6d9-40bc-9363-ed56e2c5220f');
const hash=b=>crypto.createHash('sha256').update(b).digest('hex');
const cjk=/[\u3400-\u9fff\uf900-\ufaff]/;
assert.equal(data.reports[0].locale,'en');
for(let i=1;i<=7;i++){
  const svg=fs.readFileSync(path.join(evidence,'figure-'+i+'.svg'));
  assert.equal(hash(svg),data.reports[0].article.figures[i-1].svg_sha256);
  assert(!cjk.test(svg.toString('utf8')),'CJK in figure '+i);
}
const launch=()=>chromium.launch({channel:'chrome',headless:true,args:['--no-proxy-server','--no-first-run','--disable-background-networking','--disable-renderer-backgrounding','--disable-background-timer-throttling','--disable-backgrounding-occluded-windows','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']});

assert.equal(path.resolve(output),locationRoot);
const plateDir=path.join(locationRoot,'plates');
assert.match(study,/^[a-f0-9-]{36}$/);
const meta={mode,study:data.study,plates:{},requests:0,denied:0,externalCalls:0,
  basis:'Live isolated workspace plus read-only browser replay of the verified bilingual study exports',
  sources:data.sources,report_snapshot_sha256:data.reports[0].snapshot_sha256, report_count:2,
  facts:data.facts, target_accession:'Q15391',fact_lock:null};
const style='[data-testid=fishing-return] svg[data-research-figure]{max-height:850px!important;margin:0 auto} *{scroll-behavior:auto!important;animation:none!important;transition:none!important;caret-color:transparent!important}::-webkit-scrollbar{display:none!important} .study-pipeline{position:static!important}';
let action='start';
async function run(){
  fs.mkdirSync(plateDir,{recursive:true});
  for(const item of [locationRoot,plateDir])assert.equal(fs.realpathSync.native(item),item);
  const browser=await launch();
  try{
    const context=await browser.newContext({viewport:{width:1920,height:1080},deviceScaleFactor:2,locale:'en-US',serviceWorkers:'block',acceptDownloads:false});
    await context.addInitScript(()=>{
      localStorage.setItem('assign.showcase.intro.seen.v4','1');
      localStorage.setItem('assign-m1-language','en');
    });
    const page=await context.newPage();page.setDefaultTimeout(18000);
    await page.route('**/*',r=>{
      const req=r.request(),url=new URL(req.url());
      if(url.origin===origin&&req.method()==='POST'&&url.pathname.endsWith('/cpu/context')){
        meta.preventedContextWrites=(meta.preventedContextWrites??0)+1;return r.abort();
      }
      if(!['data:','blob:'].includes(url.protocol)&&(url.origin!==origin||!['GET','HEAD'].includes(req.method()))){
        console.log('BLOCKED',action,req.method(),url.origin===origin?url.pathname.split('/').at(-1):'off-origin');meta.denied++;return r.abort();
      }
      meta.requests++;
      // Only the camera's isolated Chrome context replays exported GET responses.
      // Do not stage server records, create a research or import any credential.
      const cpu='/api/v1/researches/'+study+'/cpu/';
      if(url.pathname.startsWith(cpu)){
        const key=url.pathname.slice(cpu.length);
        const lookups={pipeline:{research_id:study,steps:data.steps},'manuscript-reports':data.reports,'m3/consensus':{groups:data.groups},
          'fishing/handoffs/proteins':{panel:data.proteins},'syncraft/campaigns':{campaign:data.campaign}};
        if(Object.hasOwn(lookups,key))return r.fulfill({json:lookups[key]});
        const match=/^manuscript-reports\/([^/]+)\/figure\/([1-7])\.svg$/.exec(key);
        if(match&&match[1]===data.reports[0].id){
          const body=fs.readFileSync(path.join(evidence,'figure-'+match[2]+'.svg'));
          assert.equal(hash(body),data.reports[0].article.figures[Number(match[2])-1].svg_sha256);
          return r.fulfill({body,contentType:'image/svg+xml'});
        }
      }
      return r.continue();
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
      const capturedText=await page.locator('#showcase-print,#document-cut').evaluate(el=>{
        const inline=[...el.querySelectorAll('img')].filter(im=>im.src.startsWith('data:image/svg+xml'));
        return [el.innerText,...inline.map(im=>im.src.includes(';base64,')?
          new TextDecoder().decode(Uint8Array.from(atob(im.src.split(',')[1]),c=>c.charCodeAt(0))):decodeURIComponent(im.src))].join('\n');
      });
      const failures=capturedText.match(/[\u3400-\u9fff\uf900-\ufaff]+/g);
      assert(!cjk.test(capturedText),'CJK in '+name+' '+failures?.slice(0,6).join(' '));
      // The print overlay is fixed in viewport coordinates. Scrolling an
      // element screenshot can expose the underlying site during layout.
      const png=await page.screenshot({type:'png',scale:'device',animations:'disabled',style});
      const width=png.readUInt32BE(16),height=png.readUInt32BE(20);
      assert(width===3840&&height===2160);
      const filename=path.join(plateDir,name+'.png');
      fs.writeFileSync(filename+'.new',png,{flag:'wx'});fs.renameSync(filename+'.new',filename);
      meta.plates[name]={locale:'en',cjk:0,sha256:hash(png),width,height,route:new URL(page.url()).pathname};
      console.log('PLATE',name,width,height);
    }
    // Compose a capture-only print view from complete live DOM elements.
    // Fit measured content instead of slicing a scrolled application shell.
    async function panel(name,locator,width=1030){
      action='frame '+name;
      await locator.first().waitFor({state:'attached'});await settle();
      const result=await locator.evaluateAll(async (sources,{name,width,counts,expected})=>{
        const layer=document.createElement('div');
        layer.id='showcase-print';
        layer.style.cssText='position:fixed;inset:0;z-index:2147483647;display:grid;place-items:center;background:linear-gradient(127deg,#ecf6f5,#fff 48%,#f2f7f6);overflow:hidden;color:#102d36';
        const style=document.createElement('style');
        style.textContent='#showcase-print *{animation:none!important;transition:none!important;box-sizing:border-box} #showcase-print :is(table,th,td){position:static!important;white-space:normal!important;overflow-wrap:anywhere!important} #showcase-print table{min-width:0!important;width:100%!important} #showcase-print :is(.table-wrap,.bp-heatmap,.dir-list,.manuscript-library){max-height:none!important;overflow:visible!important} #showcase-print .dir-list{width:100%} #showcase-print :is(.dir-study, .library-choice){width:100%} #showcase-print :is(.dir-study strong,.dir-study small){white-space:normal!important;overflow-wrap:anywhere}';
        style.textContent+=`
          #showcase-print .library-row{display:flex;align-items:center;gap:16px;border:1px solid #dae4e4;padding:16px;margin-top:14px;border-radius:10px}
          #showcase-print .library-row[aria-current=true]{background:#e0f5ee;border-color:#80cbbb}
          #showcase-print .library-choice{flex:1;display:grid;grid-template-columns:176px 130px 1fr;gap:9px;align-items:center;text-align:left;background:none;border:0;color:#15363c;font-size:17px}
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
            for(const [i,step] of steps.entries()){
              const card=step.querySelector('small[data-done="true"]');
              if(!card||card.textContent.trim()!=='✓ Complete · '+counts[i]||!(counts[i]>0))
                throw Error('Incomplete evidence on pipeline step '+(i+1));
            }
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
            copy.setAttribute('aria-label','Research');
            const rows=[...copy.querySelectorAll('.dir-study')];
            const targets=['Q01973','Q15391','P07550','P00918'];
            const picks=targets.map(a=>rows.find(row=>{
              const title=row.querySelector('strong')?.textContent.trim()||'';
              return row.textContent.includes(a)&&/^(ROR1\b|P2Y14R\b|ADRB2\b|CA2\b)/i.test(title)&&!/QA-|AGY-|fixture/i.test(title);
            }));
            if(picks.some(p=>!p))throw Error('Missing target');
            copy.replaceChildren(...picks);
            picks.forEach((row,i)=>{
              const node=row.querySelector('strong');
              if(/[\u3400-\u9fff\uf900-\ufaff]/.test(node.textContent))
                node.textContent=['ROR1','P2Y14R','ADRB2','CA2'][i]+' · '+targets[i]+' research';
            });
            copy.style.cssText='display:grid;gap:12px;width:100%';
          }
          if(name==='screening'){
            if(name==='screening'){
              const body=copy.tBodies[0],focus=[...body.rows].find(row=>row.textContent.includes('89380218'));
              if(focus)body.prepend(focus);
              for(const row of copy.rows)[...row.cells].slice(7).forEach(c=>c.remove());
              copy.querySelectorAll('img').forEach(img=>img.style.cssText='width:128px;height:72px;object-fit:contain');
            }
            [...copy.querySelectorAll('tbody')].forEach(body=>[...body.rows].slice(name==='admet'?9:5).forEach(row=>row.remove()));
            if(name==='admet')copy.querySelectorAll('tr').forEach(row=>[...row.cells].slice(7).forEach(cell=>cell.remove()));
          }
          if(name==='directory'||name==='cases'){
            const walker=document.createTreeWalker(copy,NodeFilter.SHOW_TEXT);
            let node;
            const labels={'研究':'Study','筛选':'Screening','分子':'Molecules','条记录':'records','个候选':'candidates','靶点':'Target','案例':'Case','工作台':'Workspace','人类':'Human','打开':'Open','更新':'Updated'};
            while((node=walker.nextNode()))node.data=node.data.replace(/[\u3400-\u9fff\uf900-\ufaff]+/g,s=>labels[s]??s);
          }
          if(name==='cases')copy.style.padding='32px 42px';
          if(name==='library')copy.querySelectorAll('.library-row').forEach(row=>{
            row.querySelector('.library-choice b').textContent=row.dataset.locale==='en'?'English (EN)':'Chinese (ZH)';
          });
          if(name==='library')copy.querySelectorAll('time').forEach(el=>{
            if(!el.hasAttribute('datetime')){const label=document.createElement('span');label.textContent='Exported snapshot';el.replaceWith(label);}
          });
          if(name==='wizard'){
            copy.querySelectorAll('td details').forEach(detail=>{
              const summary=detail.querySelector(':scope > summary')?.textContent.trim();
              if(!summary)throw Error('Empty consensus summary');
              const value=document.createElement('span');
              value.textContent=summary;
              detail.replaceWith(value);
            });
            copy.querySelectorAll('details,form,.form-grid').forEach(e=>e.remove());
            const rows=[...copy.querySelectorAll('tbody tr')];
            if(rows.length!==14||expected.length!==rows.length)throw Error('Incomplete consensus rows');
            rows.forEach((row,i)=>{
              const headers=[...row.closest('table').tHead.rows[0].cells].map(c=>c.textContent.trim());
              const values=['Ligand','Predicted IC50-like (nM)','Contacts'].map(title=>row.cells[headers.indexOf(title)]?.textContent.trim());
              if(values.some((v,j)=>!v||v!==expected[i][j]))throw Error('Consensus cell mismatch in row '+(i+1));
            });
          }
          if(name==='literature')copy.querySelectorAll('img').forEach(i=>i.style.cssText='width:100%;height:362px;object-fit:contain');
          if(name==='design'&&copy.tagName==='IMG')copy.style.cssText='width:100%;height:215px;object-fit:contain';
          if(name==='design'&&copy.tagName==='SECTION')copy.querySelectorAll(':scope > *:not(.sc-title,.sc-molecules,.sc-legend,.sc-qc)').forEach(e=>e.remove());
          if(name==='reports'){
            copy.querySelectorAll(':scope > *:not(header,h2,h3,p,aside)').forEach(e=>e.remove());
            if(copy.querySelector('p')?.textContent.includes('0 identity-matched predictions'))copy.querySelector('aside')?.remove();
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
      },{name,width,counts:['screening','references','binding','fishing','design','reports'].map(k=>data.steps[k]),
        expected:name==='wizard'?['PRIMARY_TARGET','OFF_TARGET'].flatMap(role=>data.groups.filter(g=>g.role===role)
          .map(g=>[g.name,Number(g.median_nm.toPrecision(4))+' · '+g.n+'/'+g.total,
            '≥ '+g.threshold+'/'+g.total+' · '+(g.contact_n?g.consensus.length:'—')])):[]});
      try{await plate(name);meta.plates[name].fit=result;}
      finally{await page.locator('#showcase-print').evaluate(el=>el.remove());}
    }
    async function proof(name,fn,payload){
      action='frame '+name;
      await page.evaluate(()=>{
        const print=document.createElement('div');
        print.id='document-cut';print.style.cssText='position:fixed;inset:0;z-index:2147483646;background:#f2f8f8;display:grid;place-items:center;padding:48px;overflow:hidden';
        document.body.append(print);
      });
      try{
        await page.evaluate(fn,payload);
        await plate(name);
      }finally{await page.locator('#document-cut').evaluate(el=>el.remove());}
    }
    const still=async src=>{
      const img=document.createElement('img');img.src=src;
      img.style.cssText='object-fit:contain;width:100%;height:100%;min-height:0';
      document.querySelector('#document-cut').append(img);
      await img.decode();
    };
    const table=({title,cols,rows})=>{
      const group=document.createElement('section');
      group.className='panel';group.style.cssText='width:1710px;padding:44px 62px;background:white;border:1px solid #bfd4d5;border-radius:22px';
      const heading=document.createElement('h2');heading.textContent=title;heading.style.fontSize='43px';
      const grid=document.createElement('table');grid.style.cssText='font-size:31px;width:100%;font-variant-numeric:tabular-nums;color:#143a41';
      for(const [i,row] of [cols,...rows].entries()){
        const tr=grid.insertRow();
        for(const label of row){
          const td=document.createElement(i?'td':'th');td.textContent=label;
          td.style.cssText='padding:13px 18px;border-bottom:1px solid #c6dedf;text-align:left;font-size:30px;'+(i?'':'background:#e1f2f0;color:#146c70');
          tr.append(td);
        }
      }
      group.append(heading,grid);document.querySelector('#document-cut').append(group);
      if(group.scrollHeight>1000||grid.scrollWidth>1640)throw Error('Unfitted evidence table');
    };
    await go('',{},null);await page.locator('.dir-study').first().waitFor();
    const studies=await context.request.get(origin+'/api/v1/researches',{maxRedirects:0}).then(r=>r.json());
    assert(studies.items.some(r=>r.id===study&&r.target_accession==='Q15391'));
    meta.targets=['Q01973','Q15391','P07550','P00918'].filter(a=>studies.items.some(s=>s.target_accession===a));
    await page.getByRole('button',{name:'Research',exact:true}).click();await settle();
    await panel('directory',page.locator('.dir-list').first(),980);
    await go('cases',{},null);await panel('cases',page.locator('.case-cards article.panel').first(),810);
    await go('candidates');await tid('candidate-comparison').waitFor();
    const row=tid('candidate-row').filter({has:page.getByRole('button',{name:'89380218',exact:true})}).first();
    await row.getByRole('button',{name:'89380218',exact:true}).click();
    await tid('candidate-structure').filter({hasText:'89380218'}).first().waitFor();
    meta.pipeline={steps:data.steps,basis:'Distinct screens, PDB entries, prediction runs, fishing returns, ADMET products and exported manuscripts'};
    await panel('pipeline',page.locator('.study-pipeline').first());
    const version=(await api('workspace')).versions.find(v=>v.row_count===14&&v.unique_count===13);assert(version);
    await page.mouse.move(0,0);
    await panel('screening',row.locator('xpath=ancestor::table[1]'),1120);
    const svg=data.molecules.find(m=>m.name===data.facts.parent).svg;
    assert(!/<script|onload\s*=|<foreignObject/i.test(svg));
    await proof('molecule',still,'data:image/svg+xml;base64,'+Buffer.from(svg).toString('base64'));
    await go('literature',{tab:'references'},'678e058f-19fe-4ab1-aa64-36d41919ccac');await tid('literature-tabs').waitFor();
    const ref=page.locator('main select').filter({has:page.locator('option').filter({hasText:/PPTN/})}).first();
    if(await ref.count()){
      await ref.evaluate(el=>{for(let p=el;p;p=p.parentElement)if(p.tagName==='DETAILS')p.open=true;});
      const option=await ref.evaluate(el=>[...el.options].find(o=>o.label.includes('PPTN'))?.value);
      if(option)await ref.selectOption(option);
    }
    const leadFig=page.locator('.literature-workspace .evidence-molecules figure').filter({hasText:'PPTN'}).first();
    await panel('literature',leadFig,600);
    const refs=data.references.filter((r,i,a)=>a.findIndex(q=>q.pdb_entry===r.pdb_entry)===i);
    await proof('reference',table,{title:'Public Experimental Reference Structures   /   P2Y14R',cols:['PDB','Ligand','Chain','Experimental Method','Resolution'],
      rows:refs.map(r=>[r.pdb_entry,r.instance.ccd,r.instance.auth_chain,r.experimental_method[0],r.resolution[0]+' Å'])});
    await go('binding-predictions',{bpTab:'residues'});
    const groups=tid('seed-consensus');
    await groups.getByText('89380218',{exact:true}).first().waitFor();
    await panel('wizard',groups,1290);
    meta.consensus={rows:data.groups.length,matched_summary_cells:data.groups.length*2};
    const pose=fs.readFileSync(path.join(evidence,'pose.png'));assert.equal(hash(pose),data.pose_sha256);
    await proof('pose',still,'data:image/png;base64,'+pose.toString('base64'));
    const parent=data.groups.find(g=>g.name==='89380218'&&g.accession==='Q15391');
    await proof('prediction',table,{title:'89380218   /   4.0 Å Reference Pocket Overlap',cols:['Reference Structure','Comparable Residues','Jaccard','Consensus Residues'],
      rows:parent.references.map(r=>[r.name,r.evaluable,r.jaccard.toFixed(4),parent.consensus.length])});
    await go('target-fishing');
    await proof('fishing',table,{title:'DrugCLIP   /   Exploratory Off-Target Hypotheses · Domain Windows',cols:['Gene','UniProt','Domain Window','Computational Seeds'],
      rows:data.proteins.windows.map(r=>[r.gene_symbol,r.accession,r.start+'–'+r.end,r.groups[0].n])});
    await go('syncraft',{mode:'CAMPAIGN',tab:'new',parent:data.campaign.identity_hash});
    const picks=data.reports[0].nominated_molecules.map(name=>data.campaign.items.find(x=>x.name===name&&x.admet));
    assert.equal(picks.length,2);assert(picks.every(x=>x&&Object.keys(x.admet).length===41));
    const metrics=Object.keys(picks[0].admet);
    assert.equal(metrics.length,41);
    await proof('admet',table,{title:'ADMET   /   41 Predicted Property Endpoints (Selected)',cols:['Endpoint',...picks.map(x=>x.name)],
      rows:metrics.slice(0,7).map(m=>[m,...picks.map(x=>x.admet[m].toFixed(4))])});
    await go('reports');
    const library=tid('manuscript-library'),report=tid('manuscript-reader');
    await library.locator('[data-mode="deterministic"][data-locale="en"][aria-current="true"]').waitFor();
    assert.equal(await report.getAttribute('data-report-id'),data.reports[0].id);
    assert.equal(await library.locator('[data-locale="en"]').count(),1);
    await panel('library',library,1100);await panel('reports',report,940);
    for(let n=1;n<=7;n++){
      const src=await report.locator('img[src$="/figure/'+n+'.svg"]').first().getAttribute('src');
      if(!src||!src.startsWith('/api/v1/'))throw Error('Unknown figure');
      await proof('figure'+n,still,src);
      if(n===7)await proof('design',still,src);
    }
    await panel('table',report.locator('table').filter({has:page.locator('caption').filter({hasText:'Experimental priorities'})}).first(),2210);
    await panel('appendix',report.locator('details.provenance-drawer'),1080);
    assert.equal(Object.keys(meta.plates).length,24);
    for(const [name,item] of Object.entries(meta.plates)){
      item.source=['directory','cases','screening','literature'].includes(name)?'isolated live UI':
        ['reference','prediction','fishing','admet'].includes(name)?'verified snapshot table':'verified study export / Chrome';
    }
    assert.equal(meta.denied,0);
    fs.writeFileSync(path.join(output,'capture.json'),JSON.stringify(meta,null,2)+'\n');
    console.log('PASS',Object.keys(meta.plates).length);
  }finally{await browser.close();}
}
run().catch(e=>{console.error('CAPTURE_FAILED',action,e.name,e.stack?.split('\n').find(s=>s.includes('plates.cjs:'))?.split('plates.cjs:').at(-1),String(e.message).split('\n')[0].slice(0,100));process.exitCode=1;});
