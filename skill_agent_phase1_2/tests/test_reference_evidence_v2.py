"""M1.8 offline regressions. These fixtures cannot qualify a production scientific journey."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs
from urllib.error import HTTPError

from ..scientific import public_evidence_transport as net
from ..scientific import reference_evidence as discovery
from ..scientific.discovery_pharmacology import hit_text, reject_reason


class Source:
    """Two active ligands, one measured functional antagonist, no live network."""
    def __init__(self):
        self.calls = []

    def read(self, source, url):
        assert source == "pubmed" and urlsplit(url).path.endswith("/efetch.fcgi")
        self.calls.append((source,urlsplit(url).path,parse_qs(urlsplit(url).query)))
        raw=b"<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>123</PMID><Article><ArticleTitle>Test receptor experiment</ArticleTitle></Article></MedlineCitation></PubmedArticle></PubmedArticleSet>"
        return raw, {"sha256":hashlib.sha256(raw).hexdigest()}

    def json(self, source, url):
        path = urlsplit(url).path
        params = parse_qs(urlsplit(url).query)
        self.calls.append((source,path,params))
        if source == "uniprot":
            data={"primaryAccession":"P12345","organism":{"scientificName":"Homo sapiens","taxonId":9606},
                  "genes":[{"geneName":{"value":"TST1"},"synonyms":[{"value":"TestR"}]}],
                  "proteinDescription":{"recommendedName":{"fullName":{"value":"Test receptor"}}}}
        elif source == "europepmc":
            data={"resultList":{"result":[{"pmid":"123","title":"Test receptor antagonist binding assay",
                "abstractText":"A series of antagonists had 5 nM binding affinity.","doi":"10.1234/test"},
                {"doi":"10.1234/test","title":"Same evidence via DOI"}]},"hitCount":2}
        elif source == "pubmed":
            data={"esearchresult":{"idlist":["123"],"count":"1"}}
        elif path.endswith("/target.json"):
            data={"targets":[{"target_type":"SINGLE PROTEIN","organism":"Homo sapiens",
                  "target_chembl_id":"CHEMBL991","target_components":[{"accession":"P12345"}]}]}
        elif path.endswith("/mechanism.json"):
            data={"mechanisms":[]}
        elif path.endswith("/activity.json"):
            data={"activities":[{"activity_id":i,"assay_chembl_id":"CHEMBL10"+str(i),
                "document_chembl_id":"CHEMBL50","target_chembl_id":"CHEMBL991",
                "molecule_chembl_id":"CHEMBL20"+str(i),"target_organism":"Homo sapiens",
                "assay_type":"F" if i==1 else "B","standard_relation":"=","standard_units":"nM",
                "standard_value":"2.4","standard_type":"IC50" if i==1 else "Ki"} for i in (1,2)],
                "page_meta":{"total_count":2,"next":None}}
        elif path.endswith("/molecule.json"):
            data={"molecules":[{"molecule_chembl_id":"CHEMBL20"+str(i),"pref_name":"test",
                  "molecule_structures":{"standard_inchi_key":"A"*14+"-"+("B" if i==1 else "C")*10+"-N",
                  "canonical_smiles":"CCO" if i==1 else "CCN"}} for i in (1,2)]}
        elif path.endswith("/document.json"):
            data={"documents":[{"document_chembl_id":"CHEMBL50","pubmed_id":"123"}]}
        elif path.endswith("/assay.json"):
            data={"assays":[{"assay_chembl_id":"CHEMBL10"+str(i),"target_chembl_id":"CHEMBL991",
                "document_chembl_id":"CHEMBL50","assay_type":"F" if i==1 else "B","confidence_score":9,
                "relationship_type":"D","description":("Measured antagonist activity at the test receptor."
                if i==1 else "Competitive displacement of a labeled antagonist.")} for i in (1,2)]}
        else:
            raise AssertionError(url)
        return data,{"sha256":hashlib.sha256(json.dumps(data).encode()).hexdigest()}


class EvidenceTests(TestCase):
    def test_accession_species_strata_and_mechanisms(self):
        source=Source()
        result=discovery.discover("P12345","ANTAGONIST_INVERSE_AGONIST",source,species="Homo sapiens")
        self.assertEqual(result["source_errors"],[])
        self.assertEqual(result["screened_count"],1)
        self.assertIn("inverse agonist",result["queries"][0]["query"])
        self.assertIn("Test receptor",result["queries"][0]["query"])
        self.assertEqual(result["funnel"]["unique_activity_records"],2)
        self.assertGreater(result["funnel"]["activity_records"],2) # overlapping strata
        self.assertLessEqual(len(result["coverage"]["activity_pages"]),8)
        self.assertGreaterEqual(len({p["branch"] for p in result["coverage"]["activity_pages"]}),3)
        refs={r["id"]:r for r in result["references"]}
        self.assertTrue(refs["CHEMBL201"]["target_mechanism_match"])
        self.assertFalse(refs["CHEMBL202"]["target_mechanism_match"])
        self.assertEqual(refs["CHEMBL202"]["mechanism"],"MECHANISM_UNRESOLVED")
        self.assertEqual(refs["CHEMBL201"]["assays"][0]["primary_publication"]["pmid"],"123")
        self.assertEqual(result["outcomes"]["references"],"PENDING_LOCAL_CHEMISTRY")
        self.assertIsNone(result["funnel"]["registered_references"])

    def test_wrong_species_stops_and_source_only_stage(self):
        source=Source()
        result=discovery.discover("P12345","GENERAL",source,species="Mus musculus")
        self.assertEqual(len(source.calls),1)
        self.assertEqual(result["outcomes"]["target"],"SPECIES_MISMATCH")
        source=Source()
        discovery.discover("P12345","ENZYME_INHIBITION_SELECTIVITY",source,stages=["literature"])
        self.assertFalse(any(s=="chembl" for s,*_ in source.calls))

    def test_direction_requires_evidence(self):
        row={"standard_relation":"=","standard_type":"IC50"}
        self.assertEqual(hit_text({"assay_type":"B","description":"displacement of an inverse agonist"},row,["ANTAGONIST"]),set())
        assay={"assay_type":"B","description":"Inhibition of purified enzyme measured by substrate turnover"}
        self.assertEqual(hit_text(assay,row,["ENZYME_INHIBITION"]),{"ENZYME_INHIBITION"})
        self.assertEqual(hit_text(assay,{**row,"standard_relation":">"},["ENZYME_INHIBITION"]),set())
        context={"target_chembl_id":"CHEMBL1","target_organism":"Human","molecule_chembl_id":"CHEMBL2",
                 "standard_type":"Inhibition","standard_units":"%","standard_value":"0.2",
                 "standard_relation":"=","assay_type":"F"}
        self.assertEqual(reject_reason(context,"CHEMBL1","Human"),"ENDPOINT_REQUIRES_REVIEW")

    def test_outside_coverage_is_not_deletion(self):
        old={"paper_inventory":[{"pmid":"1","response_sha256":"1"},{"pmid":"2"}]}
        new={"paper_inventory":[{"pmid":"1","response_sha256":"2"},{"pmid":"3"}]}
        delta=discovery.evidence_changes(old,new)["papers"]
        self.assertEqual(delta,{"added":["3"],"changed":[],"unchanged":["1"],"outside_current_coverage":["2"]})


class CrossRefSource(Source):
    def __init__(self, allowance=40, wrong_species=False):
        super().__init__()
        self.allowance = allowance
        self.wrong_species = wrong_species
        self.phase = "update"

    def remaining(self, source):
        return self.allowance

    def json(self, source, url):
        path = urlsplit(url).path
        if source == "chembl":
            if self.allowance <= 0:
                raise net.PublicFetchError("REQUEST_BUDGET_EXHAUSTED")
            self.allowance -= 1
        if path.endswith("/target/CHEMBL991.json"):
            self.calls.append((source, path, {}))
            data = {"target_type":"SINGLE PROTEIN", "organism":"Mus musculus" if self.wrong_species else "Homo sapiens",
                    "target_chembl_id":"CHEMBL991", "target_components":[{"accession":"P12345"}]}
        else:
            data, _ = super().json(source, url)
            if source == "uniprot":
                data["uniProtKBCrossReferences"] = [{"database":"ChEMBL","id":"CHEMBL991"}]
        return data, {"sha256": hashlib.sha256(json.dumps(data).encode()).hexdigest()}


class DiscoveryRevisionTests(TestCase):
    def test_target_first_uses_authenticated_cross_id_and_reserves_details(self):
        source = CrossRefSource(16)
        result = discovery.discover("P12345", "ANTAGONIST", source, stages=["references"])
        self.assertEqual(result["coverage"]["target_resolution"][0]["verified"], True)
        self.assertFalse(any(path.endswith("/target.json") for _,path,_ in source.calls))
        self.assertGreaterEqual(source.allowance, 8)
        self.assertTrue(any(r["target_mechanism_match"] for r in result["references"]))
        self.assertTrue(any(row["resource"]=="molecule" and row["resolved_ids"] for row in result["coverage"]["detail_requests"]))

    def test_mismatched_cross_target_requires_accession_verification(self):
        source = CrossRefSource(wrong_species=True)
        result = discovery.discover("P12345", "ANTAGONIST", source, stages=["references"])
        cross, fallback = result["coverage"]["target_resolution"]
        self.assertFalse(cross["verified"])
        self.assertEqual(fallback["method"], "ACCESSION_SEARCH")
        self.assertEqual(fallback["qualified"], 1)

    def test_unavailable_and_exhausted_have_separate_receipts(self):
        source = CrossRefSource(0)
        result = discovery.discover("P12345", "ANTAGONIST", source, stages=["references"])
        self.assertEqual(result["outcomes"]["references"], "BUDGET_EXHAUSTED")
        self.assertEqual(result["coverage"]["stopped_stage"], "TARGET_MAPPING")
        self.assertIsNone(result["funnel"]["target_matches"])

    def test_target_experiment_precedes_computation_review_and_background(self):
        from ..scientific.discovery_literature import classify
        names, objective = ["Example receptor"], ["ANTAGONIST"]
        def classify_text(text, pubs=()):
            paper={"title":"Antagonists of the example receptor", "publication_types":pubs}
            rank=classify(paper,text,names,objective)
            return rank,paper
        measured, study=classify_text("We measured radioligand binding affinity at the example receptor.")
        self.assertIn("TARGET_EXPERIMENT_REPORTED",study["study_evidence"])
        self.assertEqual(study["ranking_evidence"]["target_assay_text_locations"],[{"field":"abstract","sentence_index":0}])
        for text,pubs,label in [
            ("Molecular docking predicted binding affinity at the example receptor (Ki = 5 nM).", (), "COMPUTATIONAL_EVIDENCE_ONLY_IN_AVAILABLE_TEXT"),
            ("The cohort showed associations with disease progression.", (), "DOWNSTREAM_OR_DISEASE_BACKGROUND"),
            ("We summarize radioligand binding assays of the example receptor.", ["Review"], "REVIEW"),
            ("The ligands may be of pharmacological interest.", (), "DIRECT_EXPERIMENT_UNCONFIRMED"),
            ("Previously published data measured binding affinity at the example receptor.", (), "DIRECT_EXPERIMENT_UNCONFIRMED")]:
            rank,paper=classify_text(text,pubs)
            self.assertLess(measured,rank)
            self.assertIn(label,paper["study_evidence"])
            self.assertNotIn("TARGET_EXPERIMENT_REPORTED",paper["study_evidence"])

    def test_mixed_methods_and_different_target_assays(self):
        from ..scientific.discovery_literature import classify
        paper={"title":"Example protein inhibitor design", "publication_types":["Preprint"]}
        abstract="Molecular docking selected ligands. We assayed substrate turnover of the example protein."
        classify(paper,abstract,["Example protein"],["ENZYME_INHIBITION"])
        self.assertTrue({"TARGET_EXPERIMENT_REPORTED","COMPUTATIONAL_METHOD","PREPRINT"} <= set(paper["study_evidence"]))
        self.assertNotIn("REVIEW",paper["study_evidence"])
        classify(paper,"Virtual screening identified hits. We assayed substrate turnover of the unrelated protein.",
                 ["Example protein"],["ENZYME_INHIBITION"])
        self.assertNotIn("TARGET_EXPERIMENT_REPORTED",paper["study_evidence"])
        self.assertNotIn("COMPUTATIONAL_EVIDENCE_ONLY_IN_AVAILABLE_TEXT",paper["study_evidence"])

    def test_ionic_alias_is_not_target_and_text_receipt_is_traceable(self):
        from ..scientific.discovery_literature import retrieve
        out={"queries":[],"limitations":[]}
        def read(source, url):
            data = {"resultList":{"result":[
                {"pmid":"111","title":"Ca²⁺ channels and enzyme inhibition","abstractText":"Calcium influx was reduced."},
                {"pmid":"112","title":"Enzyme inhibitors with subtype selectivity",
                 "abstractText":"Potency at carbonic anhydrase II was quantified."}]} } if source=="europepmc" else {}
            return data, {"sha256":"c"*64}
        retrieve(out, ["CA2","CA-II","Carbonic anhydrase II","P12345"], ["ENZYME_INHIBITION"], read, lambda s,u:(b"",{}))
        self.assertEqual([p["pmid"] for p in out["papers"]], ["112"])
        self.assertEqual(out["literature_selection"]["target_not_verified_in_text"], 1)
        self.assertEqual(out["papers"][0]["text_sources"][0]["abstract_field"], "abstractText")
        self.assertEqual(out["papers"][0]["ranking_evidence"]["target_aliases_in_abstract"], ["Carbonic anhydrase II"])
        self.assertTrue(all('"CA2"' not in q["query"] and '"CA-II"' not in q["query"] for q in out["queries"]))


class Response:
    status=200
    headers={"ETag":'"test"'}
    def __enter__(self):
        return self
    def __exit__(self,*args):
        return False
    def read(self,limit):
        return b'{"ok":true}'


class BudgetTests(TestCase):
    def test_environment_journey_update_and_uncertain_dispatch(self):
        with TemporaryDirectory() as temp, patch.object(net,"build_opener") as opener, patch.object(net.time,"sleep"):
            root=Path(temp)
            opener.return_value.open.return_value=Response()
            url="https://rest.uniprot.org/uniprotkb/P12345.json"
            def run(journey,job,phase="initial"):
                return net.DiscoveryTransport(root,journey=journey,run_id=job,phase=phase)
            initial=run("study1","job")
            initial.json("uniprot",url)
            self.assertTrue(initial.json("uniprot",url)[1]["cache_hit"])
            self.assertEqual(opener.return_value.open.call_count,1)
            # A different research never inherits cached content as its own first dispatch.
            run("study2","job2").json("uniprot",url)
            self.assertEqual(opener.return_value.open.call_count,2)
            opener.return_value.open.side_effect=HTTPError(url,304,"Not modified",{},None)
            self.assertEqual(run("study1","update1","update").json("uniprot",url)[1]["status"],304)
            self.assertTrue(run("study1","update1","update").json("uniprot",url)[1]["cache_hit"])
            self.assertEqual(opener.return_value.open.call_count,3)
            no=run("study1","wrong","initial")
            with self.assertRaisesRegex(net.PublicFetchError,"DESTINATION_DENIED"):
                no.json("uniprot","https://evil.example.net/uniprotkb/P12345.json")
            ledger=root/"requests.json"
            entries=json.loads(ledger.read_bytes())
            entries[-1].update(status="DISPATCHED",run_id="interrupted",key=hashlib.sha256((url+"?alt").encode()).hexdigest())
            ledger.write_text(json.dumps(entries))
            with self.assertRaisesRegex(net.PublicFetchError,"DISPATCH_UNKNOWN"):
                run("study1","interrupted","update").read("uniprot",url+"?alt")
            self.assertEqual(opener.return_value.open.call_count,3)

    def test_independent_per_source_caps(self):
        with TemporaryDirectory() as temp:
            (Path(temp)/"release-budget.json").write_text(json.dumps({"mode":"formal_validation"}))
            t=net.DiscoveryTransport(temp,journey="one",run_id="job")
            rows=[{"source":"uniprot","journey":"one","phase":"initial"}]*5
            with self.assertRaisesRegex(net.PublicFetchError,"REQUEST_BUDGET_EXHAUSTED"):
                t._reserve(rows,"uniprot")
            self.assertIsNone(t._reserve(rows,"chembl"))
            t=net.DiscoveryTransport(temp,journey="two",run_id="job")
            self.assertIsNone(t._reserve(rows,"uniprot"))
            self.assertEqual(sum(net.INITIAL_CAPS.values()),100)
            self.assertEqual(sum(net.UPDATE_CAPS.values()),40)

    def test_recovery_cannot_expand_the_environment_source_or_shared_reserve(self):
        with TemporaryDirectory() as temp:
            (Path(temp)/"release-budget.json").write_text(json.dumps({"mode":"formal_validation"}))
            t=net.DiscoveryTransport(temp,journey="study",run_id="job",phase="recovery")
            rows=[{"source":"chembl","journey":"study","phase":"update"}]*16
            self.assertEqual(t._allowance(rows,"chembl"),24)
            rows += [{"source":"rcsb","journey":"study","phase":"recovery"}]*24
            self.assertEqual(t._allowance(rows,"chembl"),0)
            capped=[{"source":"chembl","journey":"study","phase":"initial"}]*100
            self.assertEqual(t._allowance(capped,"chembl"),0)
