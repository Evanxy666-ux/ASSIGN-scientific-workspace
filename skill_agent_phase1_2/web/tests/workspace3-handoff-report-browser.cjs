// Regression for local UI contracts. All writes are intercepted and all case molecules are fixtures.
async (page,{origin='http://127.0.0.1:18881'}={})=>{
 const study=('00000000-0000-4000-8000-' + '000000000001');
 const ctx=await page.context().browser().newContext({viewport:{width:1366,height:850}});
 const tab=await ctx.newPage(),post=[],unexpected=[],errors=[];
 tab.on('pageerror',e=>errors.push(String(e)));
 const handoff={id:('00000000-0000-4000-8000-' + '000000000002'),molecule_id:'m1',research_id:study,state:'DRAFT',version:2,manifest_sha256:'f'.repeat(64),manifest:{contract_version:'2.0',query_origin:'PROSPECTIVE'},result:null,qualification:null,hold_reasons:[],events:[],package_url:'',external_compute_started:false};
 let observation=null;
 const base='/api/v1/researches/'+study, pbase=base+'/portfolio-reports/'+('1'.repeat(64))+'/';
 try{
  await tab.route('**/api/v1/**',async route=>{
   const req=route.request(),p=new URL(req.url()).pathname,method=req.method();
   const response=json=>route.fulfill({json});
   if(method==='POST'){
    post.push(p);
    if(p==='/api/v1/drugclip-handoffs/'+handoff.id+'/website-preflight'){
     const fields=req.postDataJSON();
     if(fields.upload_format!=='SDF'||fields.return_format!=='CSV'||fields.task_id_visible!==false||fields.original_results_downloadable!==true)throw Error('Incorrect observed fields');
     observation={schema:'DrugclipWebsiteObservation.v1',manifest_sha256:handoff.manifest_sha256,fields,format_status:'MATCHES_LOCAL_HANDOFF',query_binding_proved:false};
     return response(observation);
    }
    if(p===base+'/optimization-portfolios/fixture/reports')return response({snapshot_id:'1'.repeat(64),downloads:{zh:pbase+'zh.zip',en:pbase+'en.zip'}});
    unexpected.push(p);return route.abort();
   }
   if(p.endsWith('/molecules'))return response({items:[{id:'m1',external_id:'Fixture parent',batch_id:'test'}]});
   if(p===base+'/drugclip-handoffs')return response({items:[{...handoff,website_preflight:observation}]});
   if(p==='/api/v1/drugclip-handoffs/'+handoff.id)return response({...handoff,website_preflight:observation});
   if(p===base+'/structure-exports')return response({items:[]});
   if(p===base+'/optimization-portfolios')return response({portfolios:[{id:'fixture',sha256:'c'.repeat(64),parents:[{molecule_id:'m1',display_name:'Fixture parent',bound_evaluations:0,registered_origins:0}],contract:{parents:[{molecule_id:'m1'}]},lineages:[],evaluations:[]}]});
   return route.fallback();
  });
  await tab.goto(origin+'/target-fishing/?research='+study+'&lang=en');
  await tab.getByText('Review DrugCLIP website before upload',{exact:true}).click();
  const submit=tab.getByRole('button',{name:'Record website observation'});
  if(await submit.isEnabled())throw Error('Unobserved flags permitted');
  await tab.getByLabel('Accepted upload format').selectOption('SDF');
  await tab.getByLabel('Available result format').selectOption('CSV');
  for(const label of ['The website shows the upload record','The website shows a task ID','The query structure is visible','The execution record is visible','The original results can be downloaded','The original receipt or page record can be saved']){
   await tab.getByRole('combobox',{name:label,exact:true}).selectOption(label.endsWith('task ID')?'false':'true');
  }
  await submit.click();await tab.getByText('Saved. Website formats match the registered handoff.').waitFor();
  await tab.goto(origin+'/reports/?research='+study+'&lang=en');
  await tab.getByRole('button',{name:'Save current portfolio evidence'}).click();
  const en=await tab.getByRole('link',{name:/Download English evidence package/}).getAttribute('href');
  await tab.getByRole('combobox',{name:/interface language|language/i}).selectOption('zh-CN');
  const zh=await tab.getByRole('link',{name:/下载中文证据包/}).getAttribute('href');
  if(en!==pbase+'en.zip'||zh!==pbase+'zh.zip'||post.length!==2||unexpected.length||errors.length)throw Error('Cross-scope report or unexpected mutation');
  return {fixture:true,observedBooleans:6,associationVerified:observation.query_binding_proved,bilingualSameSnapshot:true,posts:post,unexpected,errors};
 }finally{await ctx.close();}
}
