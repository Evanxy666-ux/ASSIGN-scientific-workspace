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
        self.study = "M1 QA " + uuid.uuid4().hex[:12]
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
            self.button("English").click()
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
        if suffix not in ("/researches", "/screenings", "/sources"):
            self.page.locator("p.notice").wait_for()
        self.page.wait_for_load_state("networkidle")
        return response.json()

    def create(self, title):
        self.button("Create study").click()
        self.page.get_by_label("Study name", exact=True).fill(title)
        self.page.get_by_label("Target accession", exact=True).fill("QA-CPU")
        study = self.action("Save study", "/researches")
        self.page.get_by_role("heading", name=title, exact=True).wait_for()
        return study["id"]

    def navigate(self, name):
        study_id = parse_qs(urlsplit(self.page.url).query)["study"][0]
        self.page.get_by_role("navigation").get_by_role("link", name=name, exact=True).click()
        self.page.wait_for_load_state("networkidle")
        check(parse_qs(urlsplit(self.page.url).query).get("study") == [study_id], "Study context changed")

    def open_intake(self):
        panel = self.page.locator("details").filter(has=self.page.get_by_label("Select local file"))
        if panel.count() and not panel.evaluate("(element) => element.open"):
            panel.locator("summary").first.click()

    def upload(self, path):
        self.open_intake()
        self.page.get_by_label("Select local file").set_input_files(str(path))
        source = self.action("Save original file", "/sources")
        self.page.wait_for_function("(id) => new URL(location.href).searchParams.get('source') === id", arg=source["id"])
        self.page.get_by_label("Saved input").wait_for()

    def screen(self, threshold=None):
        self.open_intake()
        if threshold is not None:
            self.page.get_by_role("spinbutton", name="Strict Vina threshold").fill(threshold)
        version = self.action("Run identity QC and save screening", "/screenings")
        self.page.wait_for_function("(id) => new URL(location.href).searchParams.get('version') === id", arg=version["id"])
        self.page.locator(f'[data-testid="candidate-comparison"][data-version="{version["id"]}"]').wait_for()
        fields = ("Source rows", "Threshold hits", "Qualified identities", "Invalid rows")
        counts = [int(self.page.get_by_text(label, exact=True).first.locator("..")
                      .locator("dd").inner_text()) for label in fields]
        return version["id"], counts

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
        source = EXAMPLES / "screening_demo.csv"
        self.upload(source)
        self.page.get_by_text(sha256(source.read_bytes()), exact=True).wait_for(state="attached")
        versions = []
        for threshold, expected in [("-5", [3, 1, 1, 0]), ("-4.5", [3, 2, 1, 0]),
                                    ("-4.4", [3, 3, 2, 0])]:
            version, counts = self.screen(threshold)
            check(counts == expected, f"Screening {threshold} gave {counts}")
            versions.append(version)
            self.record("threshold " + threshold, counts)
        check(len(set(versions)) == 3, "Thresholds must have separate snapshots")
        self.button("DEMO-ETHANOL").click()
        for formula in ["C2H6O", "C2H7N"]:
            self.page.get_by_text(formula, exact=True).first.wait_for()
        self.selected_version = versions[-1]
        self.navigate("Parent prioritization")
        self.button("DEMO-ETHANOL").click()
        self.page.get_by_label("Selection rationale").fill("Synthetic workflow control study")
        self.action("Save parent selection", "/selection")
        self.page.screenshot(path=str(self.output / "comparison.png"))
        return study_id

    def reopen_and_edit(self, with_admet):
        self.button("All studies").click()
        self.page.get_by_role("button", name=re.compile(self.study)).click()
        self.navigate("Parent prioritization")
        self.page.get_by_label("Screening version").select_option(self.selected_version)
        self.button("DEMO-ETHANOL").click()
        self.page.get_by_text("Saved rationale", exact=False).wait_for()
        self.record("selected screening version", self.selected_version)
        self.navigate("Scientific evidence")
        self.record("parent recovered in fresh browser context")
        self.action("Load verified synthetic example", "/demo")
        self.page.get_by_text("Simulated example · SIMULATED", exact=True).wait_for()
        self.navigate("ADMET")
        self.button("DEMO-ETHANOL").click()
        self.page.get_by_label("Existing ADMET result JSON").set_input_files(
            str(EXAMPLES / "admet_demo_simulated.json")
        )
        self.action("Import ADMET result", "/admet-results")
        self.page.get_by_text("ADMET-AI 2.0.1 · SIMULATED", exact=False).wait_for()
        if with_admet:
            self.model_prediction()
        self.navigate("SynCraft editing")
        self.page.get_by_label("Selected parent", exact=True).select_option(label="DEMO-ETHANOL")
        children = []
        for origin in ["MANUAL", "RULE"]:
            self.page.get_by_label("Edit origin").select_option(origin)
            edit = self.action("Apply rule edit", "/edits")
            check(edit["origin"] == origin and edit["atom_mapping"] and edit["element_change"],
                  "Derivative missing origin, atomic correspondence or change")
            diagram = self.page.get_by_test_id("edited-child-structure").last
            diagram.wait_for()
            new_index = next(pair["child_index"] for pair in edit["atom_mapping"]
                             if pair["parent_index"] == edit["atom_index"])
            check(int(diagram.get_attribute("data-atom-index")) == new_index, "Wrong edited atom displayed")
            svg = ElementTree.fromstring(unquote(diagram.get_attribute("src").split(",", 1)[1]))
            check(any(f"atom-{new_index}" in node.get("class", "").split()
                      and node.get("fill") == "#b14612" for node in svg.iter()),
                  "The registered child image does not highlight the mapped atom")
            children.append(edit["registered_child_id"])
            self.record("edit " + origin, [edit["id"], edit["child_identity_hash"]])
        check(children[0] == children[1], "Identical child identities must share registration")

    def model_prediction(self):
        result = self.action("Run local ADMET prediction", "/admet-predictions")
        model = self.page.locator("article").filter(has_text="ADMET-AI 2.0.1 · REAL_COMPUTED")
        model.wait_for()
        check(model.locator("tbody tr").count() == 41, "The model must display all 41 accepted endpoints")
        ids = {endpoint["endpoint_id"] for endpoint in result["endpoints"]}
        check(len(ids) == 41 and len(set(result["weights_sha256"])) == 10 and result["local_inference"]
              and result["provenance"] == "REAL_COMPUTED" and result["execution_origin"] == "LOCAL_CPU_INFERENCE"
              and not result["experimental_measurement"], "Missing model, identity, provenance or endpoint evidence")
        raw = self.download(model.get_by_role("link", name="Download original ADMET file"), "original-admet.json")
        check(sha256(raw.read_bytes()) == result["source_sha256"], "Original prediction digest mismatch")
        self.model_result = result
        self.record("local ADMET model", {"id": result["id"], "source": result["source_sha256"],
                    "model": result["model_version"], "weights": result["weights_sha256"], "endpoints": sorted(ids)})

    def failure_guidance(self):
        # A lawful synthetic negative control: one field of the example model metadata is incomplete.
        bad = json.loads((EXAMPLES / "admet_demo_simulated.json").read_text(encoding="utf-8"))
        bad["provenance"]["checkpoint_hashes"] = []
        path = self.output / "incomplete-admet.json"
        path.write_text(json.dumps(bad), encoding="utf-8")
        self.navigate("ADMET")
        self.button("DEMO-ETHANOL").click()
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
        self.page.get_by_text("Structure contacts and comparison", exact=True).click()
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
            links = self.page.get_by_role("link", name="Download original PLIP XML").all()
            link = next(item for item in links if answer["id"] in item.get_attribute("href"))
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
            canvas.wait_for()
            before = sha256(canvas.screenshot())
            panel.get_by_role("slider", name=re.compile("Horizontal rotation")).focus()
            panel.get_by_role("slider", name=re.compile("Horizontal rotation")).press("End")
            self.page.wait_for_function("(canvas) => canvas.dataset.yaw === '180'", arg=canvas.element_handle())
            check(sha256(canvas.screenshot()) != before, "Rotating structure must change rendered coordinates")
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
        report = self.action("Generate and save report", "/reports")
        for language, verb in [("en", "Download"), ("zh", "下载")]:
            if language == "zh":
                self.button("中文").click()
            for extension in ["html", "pdf", "csv", "zip"]:
                link = self.page.locator("article.report").filter(has_text=report["snapshot_id"]).get_by_role("button", name=verb + " " + extension.upper(), exact=True)
                local = self.download(link, language + "." + extension)
                check(sha256(local.read_bytes()) == report["files"][language]["report." + extension],
                      "Downloaded report digest mismatch")
            if hasattr(self, "model_result"):
                html = (self.output / (language + ".html")).read_text(encoding="utf-8")
                check(self.model_result["source_sha256"] in html and "REAL_COMPUTED" in html
                      and all(row["endpoint_id"] in html for row in self.model_result["endpoints"]),
                      "Report lost ADMET endpoints or source")
            with ZipFile(self.output / (language + ".zip")) as bundle:
                manifest = json.loads(bundle.read("manifest.json"))
                for name, digest in manifest["files"].items():
                    check(sha256(bundle.read(name)) == digest, "Evidence package member hash mismatch")
                for extension in ["html", "pdf", "csv"]:
                    check(bundle.read("report." + extension) == (self.output / (language + "." + extension)).read_bytes(),
                          "ZIP contents differ from the individual download")
            self.record("verified report " + language, report["snapshot_id"])

    def formats_and_isolation(self, first_id):
        self.button("English").click()
        self.button("Studies").click()
        second_id = self.create(self.study + "-formats")
        check(second_id != first_id, "Duplicated study identity")
        self.navigate("Research reports")
        self.page.get_by_text("No screening version is available in this scope.", exact=False).wait_for()
        check(not self.page.get_by_role("button", name="Download ZIP").count()
              and not self.page.get_by_label("Screening version").count(), "Unexpected cross-study evidence")
        self.navigate("Candidate screening")
        smiles = self.output / "batch.smi"
        smiles.write_text("CCO sample-1\nOCC alias\nCC(F)Cl ambiguous\n", encoding="utf-8")
        self.upload(smiles)
        _, counts = self.screen()
        check(counts == [3, 3, 1, 1], "SMILES aliases or unspecified stereocentre miscounted")
        self.record("SMILES", counts)
        sdf = self.output / "multi.sdf"
        record = (STRUCTURE / "ligand.sdf").read_bytes()
        sdf.write_bytes(record.rstrip() + b"\n" + record)
        self.upload(sdf)
        _, counts = self.screen()
        check(counts == [2, 2, 1, 0], "Multi-record SDF identity deduplication failed")
        self.record("SDF", counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test-port", required=True, type=int,
                        help="Dedicated disposable unified Web port (20770 or higher)")
    parser.add_argument("--output-parent", type=Path, help="Parent of new unique audit directory (default: OS temp)")
    parser.add_argument("--with-plip", action="store_true", help="Require real local PLIP execution")
    parser.add_argument("--with-admet", action="store_true", help="Require a real local ADMET-AI CPU prediction")
    args = parser.parse_args()
    if not 20770 <= args.test_port <= 65535:
        parser.error("Choose an isolated test port >= 20770")
    output = Path(tempfile.mkdtemp(prefix="assign-cpu-qa-", dir=args.output_parent))
    print(f"Evidence: {output}", flush=True)
    journey = Journey(args.test_port, output)
    try:
        with sync_playwright() as pw:
            with pw.chromium.launch(channel="chrome", headless=False) as browser:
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
