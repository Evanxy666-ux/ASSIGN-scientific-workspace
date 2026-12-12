"""Independent headed-Chrome regression for a disposable local M1 instance."""

import argparse
import hashlib
import json
import re
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
from xml.etree import ElementTree
from zipfile import ZipFile

from playwright.sync_api import sync_playwright


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
STRUCTURE = EXAMPLES / "cpu_plip"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def check(value, message):
    if not value:
        raise AssertionError(message)


class Journey:
    def __init__(self, port, output):
        self.url = f"http://127.0.0.1:{port}"
        self.output = output
        self.study = "QA-DEMO CPU " + uuid.uuid4().hex[:12]
        self.receipt = {
            "study": self.study, "steps": [], "responses": [], "page_errors": [],
            "external_origins": [], "downloads": {}, "status": "INCOMPLETE",
        }

    def record(self, step, evidence=None):
        self.receipt["steps"].append({"step": step, "evidence": evidence})
        self.save()

    def save(self):
        (self.output / "receipt.json").write_text(
            json.dumps(self.receipt, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    @contextmanager
    def open_session(self, browser):
        context = browser.new_context(accept_downloads=True)
        context.add_init_script("localStorage.setItem('assign-m1-language','en')")
        context.route(re.compile(r"^https?:"), lambda route: route.continue_() if
                      urlsplit(route.request.url).netloc == urlsplit(self.url).netloc else route.abort())
        page = context.new_page()
        self.page = page
        page.set_default_timeout(15000)

        def observe(response):
            url = urlsplit(response.url)
            if url.scheme in {"http", "https"} and url.netloc != urlsplit(self.url).netloc:
                self.receipt["external_origins"].append(url.hostname)
            elif url.path.startswith("/api/v1/"):
                self.receipt["responses"].append([response.request.method, url.path, response.status])

        page.on("response", observe)
        page.on("pageerror", lambda error: self.receipt["page_errors"].append(type(error).__name__))
        try:
            # Use the public health contract only. The UI creates its own ordinary session.
            for path, expected in [("live", "OK"), ("local-review", "READY")]:
                res = context.request.get(self.url + "/api/v1/health/" + path, max_redirects=0)
                check(res.ok, f"CPU health {path} returned HTTP {res.status}")
                info = res.json()
                check(info.get("mode") == "local-review" and info.get("status") == expected,
                      "Refusing to create a study outside a ready CPU local-review instance")
            page.goto(self.url, wait_until="networkidle")
            yield
        finally:
            context.close()

    def button(self, label):
        return self.page.get_by_role("button", name=label, exact=True)

    def action(self, label, suffix):
        def matches(response):
            return response.request.method == "POST" and urlsplit(response.url).path.endswith(suffix)

        with self.page.expect_response(matches, timeout=240000) as exchange:
            self.button(label).click()
        response = exchange.value
        check(response.ok, f"{label} returned HTTP {response.status}")
        self.page.wait_for_load_state("networkidle")
        return response.json()

    def create(self, title, target=None, species=None):
        self.page.goto(self.url, wait_until="networkidle")
        self.button("Create study").click()
        self.page.get_by_label("Study name", exact=True).fill(title)
        self.page.get_by_label("Target accession", exact=True).fill(target or ("QA-" + uuid.uuid4().hex[:8]))
        if species:
            self.page.get_by_label("Species (optional)", exact=True).fill(species)
        study = self.action("Save study", "/researches")
        if not study.get("id"):
            study = self.action("Create separate study", "/researches")
        self.rid = study["id"]
        self.page.get_by_role("heading", name=title, exact=True).wait_for()
        return study["id"]

    def navigate(self, name):
        paths = {"Candidate screening":"candidates", "Parent prioritization":"candidates", "Scientific evidence":"evidence",
                 "ADMET":"admet", "SynCraft":"syncraft", "Structure contacts":"interactions", "Research reports":"reports"}
        target = paths.get(name, name)
        control = self.page.locator(f'#research-navigation nav a[href^="/{target}?"]').first
        if control.count():
            control.click()
        else:
            self.page.goto(f"{self.url}/{target}?study={self.rid}")
        self.page.wait_for_url(lambda u:urlsplit(u).path=="/"+target and parse_qs(urlsplit(u).query).get("study")==[self.rid])
        self.page.wait_for_load_state("networkidle")

    def upload(self, path, threshold=None):
        panel=self.page.get_by_test_id("molecular-intake")
        panel.wait_for(state="attached")
        if panel.get_attribute("open") is None:
            panel.locator("summary").first.click()
        panel.get_by_label("Select local file").set_input_files(str(path))
        if threshold is not None:
            panel.get_by_label("Upload Vina threshold").fill(str(threshold))
        record=self.action("Upload, check identities and screen", "/upload-screen")
        self.page.get_by_test_id("candidate-comparison").wait_for()
        self.record("atomic upload",{"source_id":record["source_id"],"version_id":record["version_id"],"filename":path.name})
        return record["version"]

    def screen(self, threshold):
        self.page.get_by_label("Strict Vina threshold").fill(str(threshold))
        version=self.action("Run identity QC and save screening","/screenings")
        self.page.wait_for_function("(id)=>new URL(location.href).searchParams.get('version')===id",arg=version["id"])
        return version

    def download(self, link, name):
        with self.page.expect_download(timeout=45000) as item:
            link.click()
        path = self.output / name
        item.value.save_as(path)
        self.receipt["downloads"][name] = sha256(path.read_bytes())
        return path

    def intake(self):
        study_id = self.create(self.study)
        self.record("study created", study_id)
        self.navigate("Candidate screening")
        initial = self.upload(EXAMPLES / "screening_demo.csv")
        versions = [initial, self.screen("-4.5"), self.screen("-4.4")]
        counts = [[v[k] for k in ("row_count","hit_count","unique_count","error_count")] for v in versions]
        check(counts == [[3,1,1,0],[3,2,1,0],[3,3,2,0]], "Strict Vina threshold or molecular identity changed")
        check(len({v["id"] for v in versions})==3 and len({v["source_id"] for v in versions})==1, "Screen version binding changed")
        self.selected_version = versions[-1]["id"]
        self.parent = next(c for c in versions[-1]["candidates"] if c["mol_id"]=="DEMO-ETHANOL")
        self.button("Retain this scaffold for derivative property comparisons.").click()
        row=self.page.get_by_test_id("candidate-row").filter(has=self.button("DEMO-ETHANOL"))
        with self.page.expect_response(lambda r:r.request.method=="POST" and urlsplit(r.url).path.endswith("/selection")) as received:
            row.get_by_role("button",name="Set as parent").click()
        selection=received.value.json()
        check(selection["identity_hash"]==self.parent["identity_hash"] and selection["reason"]=="Retain this scaffold for derivative property comparisons.","Parent row or rationale mismatch")
        row.get_by_role("button",name="Selected parent").wait_for()
        self.record("strict screenings and inline parent",{"versions":[v["id"] for v in versions],"counts":counts,"parent":selection["identity_hash"]})
        return study_id

    def reopen_and_edit(self, with_admet):
        self.page.locator("a.dir-study").filter(has_text=self.study).first.click()
        self.navigate("Candidate screening")
        self.page.get_by_test_id("candidate-row").filter(has=self.button("DEMO-ETHANOL")).get_by_role("button",name="Selected parent").wait_for()
        self.page.get_by_text("Retain this scaffold for derivative property comparisons.",exact=False).first.wait_for()
        self.record("parent recovered in new Chrome context",self.parent["identity_hash"])
        if with_admet:
            self.batch()
        self.navigate("SynCraft")
        edits=[]
        for origin in ("MANUAL","RULE"):
            self.page.get_by_label(re.compile("^Edit origin")).select_option(origin)
            result=self.action("Apply rule edit","/edits")
            check(result["origin"]==origin and result["atom_mapping"] and result["parent_identity_hash"]==self.parent["identity_hash"],"SynCraft edit lineage")
            edits.append({"origin":origin,"child":result["child_identity_hash"],"atom_mapping":result["atom_mapping"]})
        self.record("real local SynCraft edits",edits)

    def batch(self):
        self.navigate("SynCraft")
        self.page.get_by_test_id("design-tabs").get_by_text("Compare ADMET").click()
        panel=self.page.get_by_test_id("batch-admet")
        with self.page.expect_response(lambda r:r.request.method=="POST" and urlsplit(r.url).path.endswith("/admet-predictions/batch"),timeout=240000) as received:
            panel.get_by_role("button",name=re.compile("^Batch ADMET")).click()
        response=received.value
        check(response.ok,"Batch ADMET HTTP "+str(response.status))
        batch=response.json()
        check(batch["computed_count"]==2 and batch["remaining_count"]==0,"Unexpected batch size")
        table=panel.get_by_test_id("batch-admet-comparison")
        table.wait_for()
        check(table.locator("tbody tr").count()==41,"Batch comparison endpoint count")
        self.download(panel.get_by_role("button",name="Export comparison CSV"),"admet-comparison.csv")
        for result in batch["results"]:
            check(len(result["endpoints"])==41 and len(set(result["weights_sha256"]))==10 and result["provenance"]=="REAL_COMPUTED" and not result["experimental_measurement"],"Model evidence mismatch")
            raw=self.page.request.get(f"{self.url}/api/v1/researches/{self.rid}/cpu/admet-results/{result['id']}/source").body()
            check(sha256(raw)==result["source_sha256"],"Stored ADMET digest")
        self.model_result = next(r for r in batch["results"] if r["identity_hash"]==self.parent["identity_hash"])
        self.record("one real WSL batch",{"elapsed_ms":batch["elapsed_ms"],"sources":[r["source_sha256"] for r in batch["results"]],"endpoints":41,"checkpoints":10})

    def failure_guidance(self):
        # A lawful synthetic negative control: one field of the example model metadata is incomplete.
        bad = json.loads((EXAMPLES / "admet_demo_simulated.json").read_text(encoding="utf-8"))
        bad["provenance"]["checkpoint_hashes"] = []
        path = self.output / "incomplete-admet.json"
        path.write_text(json.dumps(bad), encoding="utf-8")
        self.navigate("ADMET")
        field=self.page.get_by_label("Existing ADMET result JSON")
        field.evaluate("(e)=>{for(let p=e.parentElement;p;p=p.parentElement)if(p.tagName==='DETAILS')p.open=true}")
        self.page.get_by_label("Existing ADMET result JSON").set_input_files(str(path))
        with self.page.expect_response(lambda r: r.request.method == "POST"
                                       and urlsplit(r.url).path.endswith("/admet-results")) as rejected:
            self.button("Import ADMET result").click()
        res = rejected.value
        check(res.status == 422, "Incomplete user-supplied weights evidence must be rejected")
        guidance = res.json()["guidance"]
        for language, switch in [("en", None), ("zh", "中文")]:
            if switch:
                self.button(switch).click()
            self.page.get_by_role("alert").filter(has_text=guidance[language]["action"]).wait_for()
        self.button("English").click()
        self.page.reload(wait_until="networkidle")
        self.navigate("Scientific evidence")
        self.page.get_by_text("Study-level failures", exact=False).first.click()
        self.page.get_by_test_id("saved-operation-failure").filter(has_text=guidance["en"]["action"]).wait_for()
        self.record("rejected incomplete model metadata, bilingual recovery and stored reason",
                    {"en": guidance["en"]["title"], "zh": guidance["zh"]["title"]})

    def contacts(self):
        self.navigate("Structure contacts")
        self.page.get_by_text("Local structure files and contact records", exact=True).click()
        field=self.page.get_by_label("Ligand isomeric SMILES", exact=True)
        field.evaluate("(e)=>{for(let p=e.parentElement;p;p=p.parentElement)if(p.tagName==='DETAILS')p.open=true}")
        selection = json.loads((STRUCTURE / "selection.json").read_text(encoding="utf-8"))
        fields = {"Ligand isomeric SMILES": "ligand_smiles", "Receptor chain": "protein_chain",
                  "Ligand chain": "ligand_chain", "Ligand residue name": "ligand_resname",
                  "Ligand residue number": "ligand_resseq", "Canonical protein sequence": "canonical_sequence",
                  "Canonical start position": "canonical_start"}
        for label, key in fields.items():
            self.page.get_by_label(label, exact=True).fill(str(selection[key]))
        self.page.get_by_label("Reference ligand SDF").set_input_files(str(STRUCTURE / "ligand.sdf"))
        analyses = []
        for filename in ["complex.pdb", "complex.cif"]:
            self.page.get_by_label("Complex structure PDB / mmCIF").set_input_files(str(STRUCTURE / filename))
            answer = self.action("Analyze structure contacts", "/contacts")
            analyses.append(answer["id"])
            contacts = answer["contacts"]
            check(len(contacts) == 2 and all(c["canonical_position"] == 2 and
                  c["interaction_type"] == "hydrophobic_interaction" for c in contacts),
                  f"Unexpected synthetic contact classification or residue in {filename}")
            link = self.page.locator(f'a[download][href$="/contacts/{answer["id"]}/xml"]')
            link.wait_for(state="visible")
            xml = self.download(link, filename + ".xml")
            ElementTree.parse(xml)
            check(sha256(xml.read_bytes()) == answer["xml_sha256"], "PLIP XML digest mismatch")
            panel = link.locator("..")
            with self.page.expect_response(lambda r: urlsplit(r.url).path.endswith("/" + answer["id"] + "/structure")) as fetched:
                panel.get_by_role("button", name="View verified 3D coordinates").click()
            pdb = fetched.value
            expected = answer["input_sha256"]["analyzed_pdb"]
            check(pdb.ok and pdb.headers["x-content-sha256"] == expected and sha256(pdb.body()) == expected,
                  "Registered PDB coordinate digest mismatch")
            canvas = panel.get_by_test_id("verified-coordinate-preview")
            self.page.wait_for_function("(canvas)=>canvas.dataset.state==='ready'",arg=canvas.element_handle(),timeout=45000)
            bounds=canvas.bounding_box()
            check(bounds and bounds["width"]>0 and bounds["height"]>0, "Missing coordinate preview")
            before=sha256(canvas.screenshot())
            x,y=bounds["x"]+bounds["width"]/2,bounds["y"]+bounds["height"]/2
            self.page.mouse.move(x,y);self.page.mouse.down()
            self.page.mouse.move(x+min(80,bounds["width"]/4),y+20,steps=12);self.page.mouse.up()
            self.page.evaluate("()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
            check(sha256(canvas.screenshot())!=before,"Rotating the structure must change rendered coordinates")
            self.record("verified 3D coordinates " + filename, expected)
            self.record("PLIP " + filename, {"analysis": answer["id"], "contacts": contacts, "xml": answer["xml_sha256"]})
        self.page.get_by_label("First analysis").select_option(analyses[0])
        self.page.get_by_label("Second analysis").select_option(analyses[1])
        comparison = self.action("Compare residue contacts", "/contacts/compare")
        check(comparison["jaccard"] == 1, "Equivalent coordinate representations must match")
        self.record("Jaccard across equivalent PDB/mmCIF", 1)
        self.page.screenshot(path=str(self.output / "contacts.png"))

    def reports(self):
        self.navigate("Research reports")
        controls=self.page.get_by_test_id("manuscript-controls")
        for language in ("en","zh"):
            controls.locator('[name="locale"]').select_option(language)
            controls.locator('[name="narrative_mode"]').select_option("deterministic")
            report=self.action("Generate report","/manuscript-reports")
            row=self.page.get_by_test_id("manuscript-library").locator('[data-report-id="'+report["id"]+'"]')
            check(report["locale"]==language and len(report["article"]["sections"])==6,"Manuscript content mismatch")
            for extension in ("html","pdf","zip"):
                link=row.get_by_role("button",name=extension.upper(),exact=True)
                local=self.download(link,language+"."+extension)
                check(sha256(local.read_bytes())==report["exports"][extension],"Downloaded report digest mismatch")
            with ZipFile(self.output/(language+".zip")) as bundle:
                manifest=json.loads(bundle.read("manifest.json"))
                check(manifest["snapshot_sha256"]==report["snapshot_sha256"],"Wrong research snapshot")
                for name,digest in manifest["files"].items():
                    check(sha256(bundle.read(name))==digest,"Evidence package member hash mismatch")
                for extension in ("html","pdf"):
                    check(bundle.read("report."+extension)==(self.output/(language+"."+extension)).read_bytes(),
                          "ZIP contents differ from individual download")
                if hasattr(self,"model_result"):
                    check("evidence/"+self.model_result["source_sha256"] in manifest["files"],"Lost ADMET input")
            self.record("verified manuscript "+language,report["snapshot_sha256"])

    def formats_and_isolation(self, first_id):
        self.button("English").click()
        second_id = self.create(self.study+"-formats")
        check(second_id!=first_id,"Duplicated study identity")
        self.navigate("Research reports")
        check(not self.page.get_by_test_id("manuscript-library").locator("[data-report-id]").count(),"Cross-study report")
        self.navigate("Candidate screening")
        smiles = self.output / "batch.smi"
        smiles.write_text("CCO sample-1\nOCC alias\nCC(F)Cl ambiguous\n", encoding="utf-8")
        result=self.upload(smiles)
        counts=[result[k] for k in ("row_count","hit_count","unique_count","error_count")]
        check(counts == [3, 3, 1, 1], "SMILES aliases or unspecified stereocentre miscounted")
        self.record("SMILES", counts)
        sdf = self.output / "multi.sdf"
        record = (STRUCTURE / "ligand.sdf").read_bytes()
        sdf.write_bytes(record.rstrip() + b"\n" + record)
        result=self.upload(sdf)
        counts=[result[k] for k in ("row_count","hit_count","unique_count","error_count")]
        check(counts == [2, 2, 1, 0], "Multi-record SDF identity deduplication failed")
        self.record("SDF", counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test-port", required=True, type=int,
                        help="Dedicated disposable unified Web port")
    parser.add_argument("--output-parent", type=Path, help="Parent of new unique audit directory (default: OS temp)")
    parser.add_argument("--with-plip", action="store_true", help="Require real local PLIP execution")
    parser.add_argument("--with-admet", action="store_true", help="Require a real local ADMET-AI CPU prediction")
    args = parser.parse_args()
    if not 1024 <= args.test_port <= 65535 or args.test_port in (20770,20771,20872):
        parser.error("Choose a dedicated candidate Web port")
    output = Path(tempfile.mkdtemp(prefix="assign-cpu-qa-", dir=args.output_parent))
    print(f"Evidence: {output}", flush=True)
    journey = Journey(args.test_port, output)
    try:
        with sync_playwright() as pw:
            with pw.chromium.launch(channel="chrome", headless=True, args=["--no-proxy-server"]) as browser:
                journey.receipt["chrome"] = browser.version
                with journey.open_session(browser):
                    study_id = journey.intake()
                with journey.open_session(browser):
                    journey.reopen_and_edit(args.with_admet)
                    journey.failure_guidance()
                    if args.with_plip:
                        journey.contacts()
                    journey.reports()
                    journey.formats_and_isolation(study_id)
                check(not journey.receipt["external_origins"] and not journey.receipt["page_errors"],
                      "External page resource or browser error recorded")
                journey.receipt["admet"] = "PASS" if args.with_admet else "NOT_TESTED"
                journey.receipt["plip"] = "PASS" if args.with_plip else "NOT_TESTED"
                journey.receipt["status"] = "PASS"
    finally:
        journey.save()
    print(f"PASS {output / 'receipt.json'}")


if __name__ == "__main__":
    main()
