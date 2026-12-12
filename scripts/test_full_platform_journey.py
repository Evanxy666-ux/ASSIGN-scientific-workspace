"""Run the complete Chrome journey on the disposable SSPI candidate and its offline provider fixture."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import sync_playwright
if __package__:
    from .test_cpu_journey import EXAMPLES, Journey, check, sha256
else:
    from test_cpu_journey import EXAMPLES, Journey, check, sha256

BASE = "http://127.0.0.1:46770"


def fixture_state(directory):
    state = json.loads((directory / "journey-fixture.json").read_bytes())
    check(state["status"]=="READY" and state["origin"]==BASE and state["api_port"]==46771 and state["pg_port"]==46872
          and state["database_oid"]!=state["protected_oid"] and state["cloud_scheduler"]=="PARKED"
          and state["cloud"]["profile_provenance"]=="SIMULATED_QA","Offline candidate fixture required")
    listeners = subprocess.check_output(["netstat","-ano","-p","tcp"],text=True,errors="replace")
    check(any(row.split()[1:]==["127.0.0.1:46771","0.0.0.0:0","LISTENING",str(state["pid"])]
              for row in listeners.splitlines() if row.strip().startswith("TCP")), "Candidate API owner differs from fixture")
    return state


class FullJourney(Journey):
    def exchange(self, control, suffix):
        with self.page.expect_response(lambda r:r.request.method=="POST" and urlsplit(r.url).path.endswith(suffix), timeout=240000) as event:
            control.click()
        r=event.value
        check(r.ok, f"{suffix} returned HTTP {r.status}")
        return r.json()

    def tools(self):
        self.page.goto(BASE+"/cases",wait_until="networkidle")
        self.page.get_by_role("link",name=re.compile("Open case")).first.click()
        self.page.get_by_role("heading").first.wait_for()
        self.page.goto(BASE+"/system",wait_until="networkidle")
        caps=self.exchange(self.button("Recheck local tools"),"/capabilities/refresh")
        values={c["id"]:c["status"] for c in caps["items"]}
        check(all(values.get(c)=="AVAILABLE" for c in ("rdkit","plip","admet")),"Local scientific tool unavailable")
        self.record("case library and manual environment check",values)

    def syn_ai(self, fixture):
        fixture_state(self.fixture_dir)
        before=fixture_state(self.fixture_dir)["counters"]["provider_fixture_requests"]
        self.navigate("SynCraft")
        self.page.get_by_label("Optimization mode", exact=False).select_option("AI")
        self.page.get_by_label("DeepSeek API Key").fill("sk"+"-"+"synthetic-test-value-1")
        self.page.get_by_label("Optimization objective").fill(fixture["syncraft"]["objective"])
        result=self.exchange(self.page.get_by_test_id("generate-proposal"),"/syncraft/generations")
        check(result["status"]=="COMPLETED" and result["proposals"],"Synthetic provider generation failed")
        proposal=result["proposals"][0]
        check(proposal["receipt"].get("child",{}).get("identity",{}).get("full_inchikey"),"Missing RDKit child identity")
        self.page.get_by_text(re.compile("SIMULATED|Simulated",re.I)).first.wait_for(state="attached")
        audit=fixture_state(self.fixture_dir)["counters"]
        check(audit["provider_fixture_requests"]==before+1 and not audit["forbidden_network_attempts"],"Offline provider counter mismatch")
        self.record("simulated AI with local atom verification",{"generation_id":result["id"],"proposal_id":proposal["proposal_id"],"child":proposal["receipt"]["child"]["identity"]["full_inchikey"],"external_requests":0})

    def fishing(self):
        self.navigate("target-fishing")
        check(self.page.locator(".study-pipeline li").count()==6,"Missing research steps")
        handoff=self.exchange(self.button("Generate and download 3D query (.sdf)"),"/fishing/handoffs")
        self.page.wait_for_url(re.compile("/target-fishing"))
        for label,name,field in [("Download query SDF","query.sdf","sdf_sha256"),("Download handoff manifest","fishing-manifest.json","manifest_sha256")]:
            local=self.download(self.button(label),name)
            check(sha256(local.read_bytes())==handoff[field],"Target fishing file digest changed")
        self.page.get_by_label("Returned original CSV").set_input_files(str(EXAMPLES/"target_fishing_demo.csv"))
        self.page.get_by_label(re.compile("^Return source")).select_option("SIMULATED")
        result=self.exchange(self.button("Register returned result"),"/returns")
        check(result.get("source_sha256")==sha256((EXAMPLES/"target_fishing_demo.csv").read_bytes()),"Return source hash mismatch")
        self.page.goto(f"{self.url}/target-fishing?study={self.rid}")
        panel=self.page.get_by_test_id("fishing-handoff")
        chart=panel.get_by_test_id("fishing-return").first.locator("svg[data-research-figure]")
        chart.wait_for()
        check(panel.get_attribute("data-identity")==handoff["identity_hash"],"Returned molecule not selected")
        query=panel.get_by_label("Query molecule")
        selected=query.input_value()
        other=query.evaluate("(el)=>Array.from(el.options).find(o=>o.value!==el.value)?.value")
        check(bool(other),"Missing second query molecule")
        query.select_option(other)
        chart.wait_for(state="detached")
        query.select_option(selected)
        chart.wait_for()
        self.record("target fishing export and return",{"handoff":handoff["id"],"return":result["source_sha256"]})

    def workflow_layout(self):
        original=self.page.viewport_size
        try:
            for route in ("candidates","literature","binding-predictions","target-fishing","syncraft","reports"):
                self.page.goto(f"{self.url}/{route}?study={self.rid}")
                self.page.locator(f'.study-pipeline a[aria-current="step"][href^="/{route}?"]').wait_for(state="attached")
                self.page.locator(".workflow-goal" if route!="reports" else '[data-testid="manuscript-library"]').wait_for()
                for width,height in ((1440,900),(960,800)):
                    self.page.set_viewport_size({"width":width,"height":height})
                    bounds=self.page.evaluate("""async()=>{
                      await document.fonts.ready;
                      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
                      const rect=name=>document.querySelector('.research-'+name).getBoundingClientRect();
                      const root=document.documentElement;
                      const bar=rect('topbar');
                      const visible=[...document.querySelectorAll('.research-topbar :is(a,select,button,b)')]
                        .map(el=>el.getBoundingClientRect()).filter(box=>box.width);
                      const fits=visible.every(box=>box.top>=bar.top-.5&&box.bottom<=bar.bottom+.5&&box.left>=bar.left-.5&&box.right<=bar.right+.5);
                      return [rect('nav').right,rect('main').left,bar.left,root.scrollWidth,root.clientWidth,fits];
                    }""")
                    nav,main,top,scroll,client,fits=bounds
                    check(fits and nav>0 and nav<=main+.5 and nav<=top+.5 and scroll<=client,f"Sidebar overlap or overflow {route} {width}: {bounds}")
                    self.record("workflow layout",{"route":route,"width":width,"bounds":bounds})
        finally:
            if original:
                self.page.set_viewport_size(original)

    def native(self, golden):
        proof=json.loads((golden/"receipt.json").read_bytes())
        package=golden/"synthetic-native-two-poses.zip"
        check(sha256(package.read_bytes())==proof["package_sha256"],"Native fixture changed")
        study=self.create("QA-DEMO Geometry "+self.study[-12:],proof["target_accession"],proof["species"])
        self.page.goto(BASE+"/binding-predictions?"+urlencode({"study":study,"bpTab":"tasks"}))
        self.page.get_by_text("Import assets or prediction results",exact=True).click()
        self.page.get_by_label(re.compile("^Source type")).select_option("boltz_native")
        self.page.get_by_label("Package or source files").set_input_files(str(package))
        self.button("Validate and preview").click()
        registration=self.exchange(self.button("Confirm registration"),"/commit")
        self.page.get_by_label(re.compile("^Native pose")).evaluate("(e)=>{for(let p=e.parentElement;p;p=p.parentElement)if(p.tagName==='DETAILS')p.open=true}")
        left=self.page.get_by_label(re.compile("^Native pose"));left.select_option(index=1)
        right=self.page.get_by_label(re.compile("^Compare with"));right.select_option(index=1)
        poses={left.input_value(),right.input_value()}
        job=self.exchange(self.button("Run eligible analysis"),"/analysis-jobs")
        url=BASE+f"/api/v1/researches/{study}/cpu/binding-predictions/analysis-jobs"
        until=time.monotonic()+150
        while time.monotonic()<until:
            catalog=get_json(self.page,url)
            target=next((p for p in catalog["pairs"] if p["job_id"]==job["id"] and p["threshold"]==4),None)
            if target:break
            time.sleep(.5)
        else:raise AssertionError("Native 4 Å comparison was not produced")
        res=get_json(self.page,url+"/results/pair/"+target["id"])
        expected=proof["expected_comparison"]
        check(res["common_coverage"]==expected["common_coverage"] and res["jaccard"]==expected["jaccard"]
              and res["intersection_size"]==0 and res["union_size"]==2,"Unexpected distance geometry")
        digest=sha256(json.dumps(res,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode())
        check(digest==target["artifact_hash"],"4 Å content address mismatch")
        self.page.goto(BASE+"/binding-predictions?"+urlencode({"study":study,"bpTab":"residues"}),wait_until="networkidle")
        self.page.get_by_text(re.compile("Jaccard")).first.wait_for()
        self.record("native import and 4 Å geometry",{"research_id":study,"import_id":registration.get("id"),"poses":sorted(poses),
                    "artifact_sha256":digest,"input_package":proof["package_sha256"],"intersection":0,"union":2,"jaccard":0})

    def cloud_and_archive(self, fixture):
        fixture_state(self.fixture_dir)
        self.page.goto(BASE,wait_until="networkidle")
        link=self.page.locator("a.dir-study").filter(has_text=re.compile("ROR1", re.I)).first
        study=parse_qs(urlsplit(link.get_attribute("href")).query)["study"][0]
        self.page.goto(BASE+"/binding-predictions?"+urlencode({"study":study,"bpTab":"tasks"}))
        self.button("New cloud plan").click()
        form=self.page.locator("form").filter(has=self.button("Create draft"))
        form.locator('select[name=profile]').select_option(fixture["cloud"]["profile_id"])
        form.locator('select[name=construct]').select_option(index=0)
        form.locator('select[name=molecules]').select_option(index=0)
        form.locator('input[name=seeds]').fill(str(fixture["cloud"]["seed"] + int(self.study[-5:],16)%50000))
        form.get_by_label(re.compile("^MSA mode")).select_option("SINGLE_SEQUENCE")
        draft=self.exchange(self.button("Create draft"),"/plans")
        check(draft["status"]=="PROPOSED","A fresh synthetic plan is required")
        approved=self.exchange(self.button("Approve this exact scope once"),"/approve")
        detail=BASE+f"/api/v1/researches/{study}/cpu/m3/plans/"+draft["id"]
        jobs=get_json(self.page,detail)["jobs"]
        check(approved["status"]=="RUNNING" and len(jobs)==1 and jobs[0]["status"]=="QUEUED","Incorrect cloud approval state")
        self.page.once("dialog",lambda d:d.accept())
        cancelled=self.exchange(self.button("Stop cloud tasks"),"/cancel")
        jobs=get_json(self.page,detail)["jobs"]
        check(cancelled["status"]=="CANCELLED" and all(j["status"]=="CANCELLED" and not j.get("imported_prediction_run_id") for j in jobs),"Incorrect cancellation")
        self.record("simulated plan approval and cancellation",{"study":study,"plan_id":draft["id"],"plan_sha256":draft["plan_sha256"],"status":cancelled["status"],"physical_cloud":"PENDING"})
        self.page.goto(BASE+"/research-agent?study="+study,wait_until="networkidle")
        self.page.get_by_role("heading",name="Saved analyses").wait_for()
        saved=get_json(self.page,BASE+f"/api/v1/researches/{study}/cpu/assistant")
        for item in (entry for entry in saved["runs"] if entry.get("is_archived_m23")):
            run=self.page.locator('a[href*="assistantRun='+item["id"]+'"]').first
            run.click()
            panel=self.page.locator('section[aria-label="Analysis result"]').filter(has=self.page.get_by_role("heading",name=item["objective"],exact=True))
            panel.locator(".ra-archive").wait_for()
            evidence=panel.locator('a[href^="/interactions?"][href*="threshold=4"]').first
            if evidence.count():
                origin=run.get_attribute("href")
                evidence.click()
                self.page.get_by_text("Jaccard",exact=True).first.wait_for()
                self.page.get_by_role("link",name=re.compile("Return to this review")).first.click()
                check(parse_qs(urlsplit(self.page.url).query)["assistantRun"]==parse_qs(urlsplit(origin).query)["assistantRun"],"Archive return mismatch")
                self.record("4 Å saved assistant backlink",origin)
                break
        else:raise AssertionError("Archived 4 Å evidence link absent")

    def redirects(self):
        for source,target in {"nominations":"candidates","approvals":"system","replay":"binding-predictions","constructs":"binding-predictions","research":"","workflow":""}.items():
            self.page.goto(f"{BASE}/{source}?study={self.rid}&repeat=1&repeat=2&blank=",wait_until="domcontentloaded")
            url=urlsplit(self.page.url);query=parse_qs(url.query,keep_blank_values=True)
            check(url.path=="/"+target and query["study"]==[self.rid] and query["repeat"]==["1","2"] and query["blank"]==[""],"Legacy redirect lost context")
        self.record("six lossless legacy redirects")

def get_json(page, address):
    check(address.startswith(BASE + "/api/v1/"), "GET outside the candidate API")
    res = page.request.get(address, max_redirects=0, timeout=30000)
    check(res.ok, f"GET failed with {res.status}")
    return res.json()

def verify_existing_public_evidence(page, fixture_dir):
    source = json.loads((fixture_dir / "public-originals.json").read_bytes())
    case = next(x for x in source["cases"] if x["accession"] == "Q15391")
    rid = case["research_id"]
    root = f"{BASE}/api/v1/researches/{rid}/cpu"
    workspace = get_json(page, root + "/workspace")
    paper = case["publication"]
    raw_hashes = {x["pdb"]: x["sha256"] for x in case["deposited_coordinates"]}
    paper_version = None
    original = None
    for version in workspace["versions"]:
        v = version["id"]
        articles = get_json(page, root + "/literature/searches?" + urlencode({"version_id":v}))
        if any(str(x.get("pmid")) == paper["pmid"] and (x.get("doi") or "").casefold() == paper["doi"].casefold() for x in articles["literature"]):
            paper_version = v
        poses = get_json(page, root + "/poses?" + urlencode({"version":v}))["poses"]
        expected_pose = case["known_historical_pose_ids"]["9J0B"]
        for pose in poses:
            if (pose.get("source_type") == "EXPERIMENTAL_COMPLEX" and pose["id"] == expected_pose
                    and pose.get("artifacts",{}).get("coordinates") == raw_hashes["9J0B"]):
                original = (v, pose["id"])
        if paper_version and original:
            break
    check(paper_version is not None, "Expected P2Y14R publication missing from all versions")
    check(original is not None, "Expected research-owned 9J0B pose and source SHA missing")
    literature_query = urlencode({"study":rid,"version":paper_version,"tab":"publications","lang":"en"})
    page.goto(BASE + "/literature?" + literature_query, wait_until="domcontentloaded")
    summary = page.locator("details > summary").filter(has_text=re.compile("Historical screening evidence|历史筛选版本证据",re.I)).first
    summary.wait_for()
    if not summary.evaluate("(e) => e.parentElement.open"):
        summary.click()
    article = page.locator(".literature-workspace .evidence-list li").filter(has_text=paper["pmid"]).first
    article.wait_for(state="visible")
    check(paper["doi"].casefold() in article.inner_text().casefold(), "Displayed DOI mismatch")
    href = article.locator("a").first.get_attribute("href")
    check(href is not None and urlsplit(href).scheme == "https", "Public citation source link missing")

    version, pose_id = original
    selection = urlencode({"study":rid,"version":version,"bpTab":"structure","pose":pose_id,"lang":"en"})
    page.goto(BASE + "/binding-predictions?" + selection, wait_until="domcontentloaded")
    target_path = f"/api/v1/researches/{rid}/cpu/poses/{pose_id}/coordinates"
    link = page.locator(f'a[download][href="{target_path}"]:visible').first
    link.wait_for(state="visible")
    with page.expect_download(timeout=45000) as event:
        link.click()
    downloaded = event.value
    check(downloaded.failure() is None,"Browser download failed")
    data = Path(downloaded.path()).read_bytes()
    observed = hashlib.sha256(data).hexdigest()
    check(data.splitlines()[0].strip().upper() == b"DATA_9J0B" and observed == raw_hashes["9J0B"], "Original deposited mmCIF SHA or entry mismatch")
    return {"status":"PASS","scope":"READ_ONLY_EXISTING_PUBLIC_RECORDS","base":BASE,"research_id":rid,
            "accession":"Q15391","publication_version_id":paper_version,"pmid":paper["pmid"],"doi":paper["doi"],
            "europepmc_response_sha256":paper["raw_response_sha256"],"coordinate_version_id":version,
            "pose_id":pose_id,"deposited_pdb":"9J0B","coordinates_sha256":observed,"coordinates_bytes":len(data)}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures",type=Path,default=Path(os.environ.get("ASSIGN_JOURNEY_FIXTURES","D:/ASSIGN/qa/m4-10x-phase-b")),
                        help="Operator-provisioned offline provider descriptor, synthetic geometry and verified public-record index")
    parser.add_argument("--test-port",type=int,choices=[46770],default=46770)
    parser.add_argument("--with-plip",action="store_true")
    parser.add_argument("--with-admet",action="store_true")
    parser.add_argument("--output-parent",type=Path)
    args=parser.parse_args()
    state=fixture_state(args.fixtures);golden=args.fixtures/"golden-fixtures"
    journey=FullJourney(args.test_port,Path(tempfile.mkdtemp(prefix="full-platform-",dir=args.output_parent or args.fixtures)))
    journey.fixture_dir=args.fixtures
    journey.receipt.update(commit_sha=state["commit_sha"],physical_cloud="PENDING")
    print(journey.output,flush=True)
    try:
        with sync_playwright() as playwright:
            browser=playwright.chromium.launch(channel="chrome",headless=True,args=["--no-proxy-server","--use-angle=swiftshader","--enable-unsafe-swiftshader"])
            with journey.open_session(browser):
                journey.tools()
                rid=journey.intake()
            with journey.open_session(browser):
                journey.reopen_and_edit(args.with_admet)
                journey.failure_guidance()
                journey.syn_ai(state)
                journey.fishing()
                journey.workflow_layout()
                if args.with_plip:journey.contacts()
                journey.reports()
                journey.formats_and_isolation(rid)
                journey.record("saved public literature and original structure",verify_existing_public_evidence(journey.page,golden))
                journey.native(golden)
                journey.cloud_and_archive(state)
                journey.redirects()
            browser.close()
        counts=fixture_state(args.fixtures)["counters"]
        check(not counts["forbidden_cloud_operation_attempts"] and not counts["forbidden_network_attempts"],"Offline fixture boundary failed")
        check(not journey.receipt["page_errors"] and not journey.receipt["external_origins"],"Browser error or external origin")
        journey.receipt.update(status="PASS",plip="PASS" if args.with_plip else "NOT_TESTED",admet="PASS" if args.with_admet else "NOT_TESTED",provider_counters=counts)
    finally:journey.save()
    print("PASS",journey.output/"receipt.json",flush=True)


if __name__=="__main__":
    main()
