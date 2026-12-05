const path=require("path"),fs=require("fs");
const {chromium}=require(path.join(process.env.USERPROFILE,".cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright"));
(async()=>{
  const browser=await chromium.launch({channel:"chrome",headless:true});
  try{
    const context=await browser.newContext({locale:"zh-CN",serviceWorkers:"block"});
    const crypto=require("crypto");
    const allowed=new Set(["45770","45771"]);
    const studyResponses=[];
    const unexpected=[];
    const bundles=[];
    const nextRoot=path.resolve(process.argv[3]);
    await context.route(/^https?:/,r=>{
      const u=new URL(r.request().url());
      if(u.hostname!=="127.0.0.1"||!allowed.has(u.port)||!["GET","HEAD"].includes(r.request().method())){
        unexpected.push({origin:u.origin,method:r.request().method()});return r.abort();
      }
      return r.continue();
    });
    const page=await context.newPage();
    page.on("response",response=>{
      const url=new URL(response.url());
      if(response.ok()&&url.pathname.startsWith("/api/v1/")&&/research|stud/i.test(url.pathname))studyResponses.push(url.pathname);
      if(response.status()===200&&url.pathname.startsWith("/_next/static/")&&url.pathname.endsWith(".js"))bundles.push(response);
    });
    await page.goto("http://127.0.0.1:45770/",{waitUntil:"networkidle"});
    await page.getByText("P2Y14R",{exact:false}).filter({visible:true}).first().waitFor();
    // M2.2 renders a button; the unified release renders an anchor. Both are the study card.
    const study=page.locator("main .row.study").filter({hasText:"P2Y14R"}).filter({hasText:"Q15391"});
    if(await study.count()!==1)throw Error("Missing or ambiguous restored study");
    await study.click();
    await page.getByText("Q15391",{exact:false}).filter({visible:true}).first().waitFor();
    const u=new URL(page.url());
    if(u.searchParams.get("study")!=="678e058f-19fe-4ab1-aa64-36d41919ccac")throw Error("Wrong restored study");
    if(!studyResponses.length||unexpected.length||!bundles.length)throw Error("Missing study API, external request blocked or JS not loaded");
    const response=bundles[0];
    const pathname=decodeURIComponent(new URL(response.url()).pathname).replace(/^\/_next\//,"");
    const local=path.resolve(nextRoot,pathname);
    if(!local.startsWith(nextRoot+path.sep))throw Error("Asset escaped build");
    const hash=b=>crypto.createHash("sha256").update(b).digest("hex");
    const assetSha=hash(await response.body());
    if(assetSha!==hash(fs.readFileSync(local)))throw Error("Browser asset hash did not match isolated build");
    const out=process.argv[2];await page.screenshot({path:out.replace(/\.json$/,".png")});
    fs.writeFileSync(out,JSON.stringify({status:"PASS",origin:u.origin,selected_study:u.searchParams.get("study"),read_api:[...new Set(studyResponses)],asset:pathname,served_asset_sha256:assetSha,unexpected_requests:unexpected,time:new Date().toISOString()},null,2));
  }finally{await browser.close();}
})().catch(e=>{console.error(e.message);process.exitCode=1;});
