"""Offline regressions for release grants, first-click continuations and evidence tiers."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from ..scientific import discovery_budget as budget
from ..scientific import public_evidence_transport as transport
from ..scientific import reference_evidence as discover
from .test_reference_evidence_v2 import Response, Source


def config(root, mode):
    (root / budget.CONFIG_FILE).write_text(json.dumps({
        "mode":mode, "journeys":{"s":"primary", "c":"independent"}}))


class BudgetCampaigns(TestCase):
    def test_legacy_and_immutable_assignment_survive_product_switch(self):
        with TemporaryDirectory() as tmp, patch.object(transport, "build_opener") as op:
            root = Path(tmp)
            config(root, "formal_validation")
            old = transport.DiscoveryTransport(root, journey="s", run_id="old")
            config(root, "product")
            replay = transport.DiscoveryTransport(root, journey="s", run_id="old", phase="recovery")
            self.assertEqual(replay.binding, old.binding)
            self.assertEqual(replay.remaining("chembl"), 0)
            fresh = transport.DiscoveryTransport(root, journey="s", run_id="user-task")
            historical = [{"source":"chembl","phase":"initial","run_id":str(i),"journey":"s"}
                          for i in range(240)]
            self.assertEqual(fresh._allowance(historical, "chembl"), 42)
            self.assertEqual(fresh._allowance(historical + [{"source":"chembl","budget_mode":"product",
                "journey":"s","run_id":"user-task"}] * 42, "chembl"), 0)
            op.assert_not_called()

    def test_package_target_source_and_protected_reserves(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            config(root,"candidate_rc")
            t=transport.DiscoveryTransport(root, journey="s", run_id="new")
            t.work_stage="references"
            self.assertEqual(t._allowance([], "chembl"), 10)
            self.assertEqual(t._allowance([], "chembl", False), 6)
            self.assertEqual(t._allowance([], "chembl", True), 10)
            spent=[{"budget_mode":"candidate_rc","budget_target":"primary","work_package":"RC2",
                    "source":"chembl","phase":"initial","journey":"s","run_id":"new",
                    "detail_request":False}] * 6
            self.assertEqual(t._allowance(spent, "chembl", False),0)
            self.assertEqual(t._allowance(spent, "chembl", True),4)
            (root/"requests.json").write_text(json.dumps(spent))
            with self.assertRaisesRegex(ValueError,"EXCEEDS_UNSPENT"):
                budget.transfer(root,"RC2.primary","RC4.primary",9,"not enough")
            with self.assertRaisesRegex(ValueError,"PROTECTED_RESERVE"):
                budget.transfer(root,"FINAL_REVIEW.reserve","RC2.primary",1,"scientific priority")
            event=budget.transfer(root,"FINAL_REVIEW.reserve","RC1.primary",2,"independent validation")
            self.assertEqual(event["remaining"],{"FINAL_REVIEW.reserve":4,"RC1.primary":8})
            t.work_stage="literature"
            self.assertEqual(t._allowance(spent,"europepmc"),6)
            cold=transport.DiscoveryTransport(root,journey="c",run_id="cold")
            self.assertEqual(cold._allowance(spent,"chembl"),9)
            self.assertEqual(cold._allowance(spent,"chembl",False),5)
            with self.assertRaisesRegex(ValueError,"PROTECTED_DETAIL_ALLOWANCE"):
                budget.transfer(root,"RC2.primary","RC3.primary",1,"would consume reserved details")
            caps=[{"source":"europepmc","phase":"initial","journey":"s"}]*36
            self.assertEqual(t._allowance(caps,"europepmc"),0)
            self.assertEqual(t._allowance([{"source":"chembl","phase":"initial","journey":"s"}]*151,
                                        "europepmc"),0)
            with self.assertRaisesRegex(ValueError,"JOURNEY_NOT_AUTHORIZED"):
                transport.DiscoveryTransport(root, journey="not-authorized",run_id="new")

    def test_scarce_source_within_each_release_target_counts_failures(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            config(root,"candidate_rc")
            p=root/budget.CONFIG_FILE
            data=json.loads(p.read_bytes())
            data["source_package_target_caps"]={"RC1.primary":{"europepmc":5},"RC1.independent":{"europepmc":5}}
            p.write_text(json.dumps(data))
            a=transport.DiscoveryTransport(root,journey="s",run_id="final-primary")
            b=transport.DiscoveryTransport(root,journey="c",run_id="final-independent")
            a.work_stage=b.work_stage="literature"
            rows=[{"budget_mode":"candidate_rc","source":"europepmc","budget_target":target,
                   "journey":jid,"run_id":"baseline","phase":"initial","work_package":"RC1","status":status}
                  for target,jid in (("primary","s"),("independent","c")) for status in (200,500,200,304)]
            (root/"requests.json").write_text(json.dumps(rows))
            budget.transfer(root,"FINAL_REVIEW.reserve","RC1.primary",3,"protect final verification")
            budget.transfer(root,"FINAL_REVIEW.reserve","RC1.independent",3,"protect final verification")
            self.assertEqual(a._allowance(rows,"europepmc"),1)
            extra={**rows[0],"run_id":"final-primary","status":429}
            self.assertEqual(a._allowance(rows+[extra],"europepmc"),0)
            self.assertEqual(b._allowance(rows+[extra],"europepmc"),1)
            self.assertGreater(a._allowance(rows+[extra],"pubmed"),0)
            data["source_package_target_caps"]["RC1.primary"]["europepmc"]=True
            p.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError,"INVALID_SOURCE_PACKAGE_TARGET_CAPS"):
                a._allowance(rows,"europepmc")

    def test_live_reassessment_cannot_substitute_cached_papers(self):
        with TemporaryDirectory() as tmp, patch.object(transport,"build_opener") as op, patch.object(transport.time,"sleep"):
            root=Path(tmp)
            config(root,"candidate_rc")
            op.return_value.open.return_value=Response()
            u="https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=example"
            old=transport.DiscoveryTransport(root,journey="s",run_id="baseline")
            old.json("europepmc",u)
            replay=transport.DiscoveryTransport(root,journey="s",run_id="replay")
            self.assertFalse(replay.json("europepmc",u)[1]["physical_dispatch"])
            rc=transport.DiscoveryTransport(root,journey="s",run_id="fresh",revalidate_sources=True)
            self.assertTrue(rc.json("europepmc",u)[1]["physical_dispatch"])
            self.assertFalse(rc.json("europepmc",u)[1]["physical_dispatch"])
            self.assertEqual(op.return_value.open.call_count,2)


class RecoverySource(Source):
    def json(self, source, url):
        data, rec=super().json(source,url)
        path=urlsplit(url).path
        if path.endswith("/activity.json") and not parse_qs(urlsplit(url).query).get("standard_type__in"):
            return {}, {}
        if path.endswith("/molecule.json"):
            data["molecules"][0]["molecule_structures"]={}
        return data,rec


class RecoveryEvidence(TestCase):
    def test_platform_recovers_with_same_target_no_known_molecule_input(self):
        result=discover.discover("P12345","ANTAGONIST",RecoverySource(),stages=["references"])
        self.assertTrue(result["references"])
        self.assertTrue(any(p.get("method")=="MEASURED_ACTIVITY" for p in result["phase_receipts"]))
        self.assertLessEqual(len(result["coverage"]["activity_pages"]),8)
        row=result["pending_references"][0]
        self.assertFalse(row["computable"])
        self.assertEqual(row["assays"][0]["primary_publication"]["pmid"],"123")
        self.assertIsNone(row["identity_grade"])

    def test_licensed_abstract_and_frozen_strategy_annotation(self):
        class Licensed(Source):
            def json(self, source, url):
                result, rec=super().json(source,url)
                if source=="europepmc":
                    result["resultList"]["result"][0]["license"]="CC BY 4.0"
                return result,rec
        result=discover.discover("P12345","ANTAGONIST",Licensed(),stages=["literature"])
        self.assertEqual(result["strategy_pin"]["strategy"],"PUBLIC_EVIDENCE_DISCOVERY_V5")
        self.assertEqual(result["papers"][0]["abstract_access"]["status"],"LICENSED_TEXT")
        other=discover.discover("P12345","ANTAGONIST",Source(),stages=["literature"])
        self.assertNotIn("abstract",other["papers"][0])
        self.assertEqual(other["papers"][0]["abstract_access"]["status"],"SOURCE_LINK")

class FrozenRevisionTests(TestCase):
    def test_experimental_objective_same_target_species_compared_to_control_and_prediction(self):
        from ..scientific.discovery_literature import classify
        names = ["Example metal enzyme"]
        def rank(abstract):
            record={"title":"Ligands of the example metal enzyme","publication_types":[]}
            return classify(record,abstract,names,["ENZYME_INHIBITION"],"Homo sapiens"),record["ranking_evidence"]
        original="We tested compound inhibitors against the purified human example metal enzyme and measured Ki = 24 nM."
        control="We measured Ki = 24 nM at the human example metal enzyme in the presence of a control inhibitor."
        predicted="Molecular docking predicted Ki = 24 nM for compound inhibitors of the human example metal enzyme."
        r,e=rank(original)
        self.assertTrue(e["species_in_objective_experiment"])
        for other in (control,predicted):
            lower,diagnostic=rank(other)
            self.assertFalse(diagnostic["objective_experiment_locations"])
            self.assertLess(r,lower)

    def test_cross_batch_sources_require_same_research_and_requested_ids(self):
        import hashlib
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            config(root,"candidate_rc")
            client=transport.DiscoveryTransport(root,journey="s",run_id="current")
            url="https://www.ebi.ac.uk/chembl/api/data/molecule.json?molecule_chembl_id__in=CHEMBL1,CHEMBL2&limit=2"
            data=json.dumps({"molecules":[{"molecule_chembl_id":x} for x in ("CHEMBL1","CHEMBL2","CHEMBL9")]}).encode()
            digest=hashlib.sha256(data).hexdigest()
            (client.root/digest).write_bytes(data)
            (root/"requests.json").write_text(json.dumps([{"journey":"s","source":"chembl","run_id":"initial",
                                                           "url":url,"sha256":digest,"status":200}]))
            urls,lookup=client.chembl_cache()
            self.assertIn(url,urls)
            found,receipts=lookup("molecule",{"CHEMBL2","CHEMBL9"})
            self.assertEqual(set(found),{"CHEMBL2"})
            self.assertFalse(receipts[0]["physical_dispatch"])
            other=transport.DiscoveryTransport(root,journey="c",run_id="cold")
            self.assertEqual(other.chembl_cache()[1]("molecule",{"CHEMBL2"}),({},[]))
            (client.root/digest).write_bytes(b"changed")
            with self.assertRaisesRegex(transport.PublicFetchError,"CACHE_HASH_MISMATCH"):
                lookup("molecule",{"CHEMBL2"})

    def test_direct_experimental_series_cannot_be_displaced_by_unrelated_series(self):
        class ManySeries(Source):
            def json(self, source, url):
                doc, receipt=super().json(source,url)
                if urlsplit(url).path.endswith("/activity.json"):
                    template=doc["activities"][0]
                    doc["activities"]=[{**template,"activity_id":i,"molecule_chembl_id":"CHEMBL"+str(300+i),
                        "assay_chembl_id":"CHEMBL"+str(500+i if i<25 else 601+(i%2)),
                        "assay_description":"antagonist activity at a receptor" if i>=25 else "binding measurement"}
                        for i in range(50)]
                return doc,receipt
        result=discover.discover("P12345","ANTAGONIST",ManySeries(),stages=["references"])
        tier=result["coverage"]["detail_selection"]
        self.assertEqual(tier[0],{"tier":"OBJECTIVE_EXPERIMENT","eligible":25,"selected":24})
        self.assertEqual(tier[1]["selected"],0)

class EnzymeRetrievalTests(TestCase):
    def test_objective_scoping_and_source_ranking_pin(self):
        a=discover.strategy_pin("ANTAGONIST_INVERSE_AGONIST",("references","literature"))
        self.assertEqual(a["strategy"],"PUBLIC_EVIDENCE_DISCOVERY_V5")
        self.assertEqual(discover.strategy_pin("ENZYME_INHIBITION_SELECTIVITY",("references",)),a)
        e=discover.strategy_pin("ENZYME_INHIBITION_SELECTIVITY",("literature",))
        self.assertEqual(e["strategy"],"PUBLIC_EVIDENCE_DISCOVERY_V6_ENZYME")
        for key in ("ranking","literature_source_sha256","pharmacology_source_sha256"):
            self.assertEqual(a[key],e[key])

    def test_enzyme_publication_queries_have_true_receipts_and_dedup_overlap(self):
        from ..scientific import discovery_enzyme_literature as enzyme
        import hashlib
        target={"species":"Homo sapiens","name":"Example hydrolase 2",
                "aliases":["Example hydrolase 2","Example hydrolase II","EH-II","EH2"]}
        out={"target":target,"limitations":[],"queries":[]}
        logs=[]
        def result(source,url):
            if source=="europepmc":
                return {},{}
            term=parse_qs(urlsplit(url).query)["term"][0]
            logs.append(term)
            ids=["101","102"] if "isoenzymes" not in term else ["102","103"]
            return {"esearchresult":{"idlist":ids,"count":len(ids)}},{"sha256":"a"*64}
        def raw(source,url):
            ids=parse_qs(urlsplit(url).query)["id"][0].split(",")
            def article(pid):
                return (f"<PubmedArticle><MedlineCitation><PMID>{pid}</PMID><Article>"
                        f"<ArticleTitle>Compound {pid} inhibition of example hydrolase II</ArticleTitle>"
                        "<Abstract><AbstractText>We tested compound inhibitors of the human example hydrolase II. "
                        "The inhibitors had Ki = 10 nM.</AbstractText></Abstract></Article></MedlineCitation></PubmedArticle>")
            xml=("<PubmedArticleSet>"+"".join(map(article,ids))+"</PubmedArticleSet>").encode()
            return xml,{"sha256":hashlib.sha256(xml).hexdigest()}
        enzyme.retrieve(out,target["aliases"],["ENZYME_INHIBITION"],result,raw)
        self.assertTrue(all("example hydrolase" in term.lower() for term in logs))
        self.assertEqual(len(out["papers"]),3)
        self.assertEqual(len([l for l in out["queries"] if l.get("fetch_sha256")]),2)
        self.assertEqual({p["pmid"] for p in out["papers"]},{"101","102","103"})
        self.assertFalse(any("abstract" in p for p in out["papers"]))
        both=next(p for p in out["papers"] if p["pmid"]=="102")
        self.assertIn("Enzyme inhibition measurements",both["discovery"])
        self.assertIn("Inhibitor series and isoform selectivity",both["discovery"])
        self.assertIn('"hEH II"[Title/Abstract]',logs[0])
        self.assertNotIn('"EH2"[Title/Abstract]',logs[0])
