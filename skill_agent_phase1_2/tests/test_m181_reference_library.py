"""Offline projection, ownership and compute-admission regressions; no external traffic."""
import asyncio
import json
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException

from skill_agent_phase1_2.backend import cpu_discoveries as discovery
from skill_agent_phase1_2.backend import cpu_discovery_reports as reports
from skill_agent_phase1_2.backend import cpu_molecule_library as molecules
from skill_agent_phase1_2.backend import cpu_reference_library as library
from skill_agent_phase1_2.scientific.contracts import digest


def compound(key="ABCDEFGHIJKLMN-ABCDEFGHIJ-A", smiles="C[C@H](F)Cl", public="R"):
    return {"id":public,"name":public,"identity_status":"QUALIFIED","identity":{
            "full_inchikey":key,"canonical_isomeric_smiles":smiles}, "response_sha256":"e"*64,
            "mechanism":"ANTAGONIST","mechanism_status":"MECHANISM_QUALIFIED","target_mechanism_match":True,
            "roles":["MECHANISM_QUALIFIED_REFERENCE"],"assays":[{"assay_id":"experiment","value":10}]}


def doc(job,objective,items):
    return {"research_id":"study","job_id":job,"objective":objective,"objective_version":digest(objective),
            "artifact_hash":digest(job), "method":"REVIEWED", "legacy":False,"references":items}


class ScientificReferenceView(unittest.TestCase):
    def setUp(self):
        self.ref=compound()
        self.first=doc("first","ANTAGONIST",[self.ref])
        self.update=doc("update","ANTAGONIST",[])
        self.other=doc("other","AGONIST",[])
        self.docs=[self.other,self.update,self.first]
        self.goal=self.first["objective_version"]

    def test_objective_resolution_with_zero_update_and_other_goal(self):
        self.assertEqual(library.study_intent({"objective":"Antagonist and inverse agonist discovery"}),"ANTAGONIST_INVERSE_AGONIST")
        self.assertEqual(library.study_intent({"objective":"Small-molecule enzyme inhibition and selectivity"}),"ENZYME_INHIBITION_SELECTIVITY")
        self.assertIsNone(library.study_intent({"objective":"Agonists and antagonists"}))
        view=library.project(self.docs,self.goal)
        self.assertTrue(view["references"][0]["target_mechanism_match"])
        self.assertEqual(view["references"][0]["coverage_status"],"OUTSIDE_LATEST_COVERAGE")
        self.assertFalse(library.project(self.docs,self.goal,"latest")["references"])
        other=library.project(self.docs,self.other["objective_version"],"all")["references"][0]
        self.assertFalse(other["target_mechanism_match"])
        self.assertEqual(other["assays"],self.ref["assays"])
        self.assertEqual(other["assertions"][0]["mechanism"],"ANTAGONIST")
        frozen=library.project(self.docs,self.goal,"snapshot","first")
        self.assertEqual(frozen["latest_job"],"first")
        with self.assertRaises(HTTPException):library.project(self.docs,self.goal,"snapshot","outside")

    def test_chemical_identity_assertions_aliases_and_stereochemistry(self):
        alternate=compound(public="alias")
        alternate["assays"]=[{"assay_id":"experiment2","value":25}]
        second=compound(key="ABCDEFGHIJKLMN-ZYXWVUTSRQ-A",smiles="C[C@@H](F)Cl",public="R")
        unqualified=compound()
        unqualified["identity"]["unspecified_stereo"]=[{"center":1}]
        update=doc("delta","ANTAGONIST",[alternate,second,unqualified])
        view=library.project([update,self.first],self.goal)
        self.assertEqual(len(view["references"]),2)
        self.assertEqual(len(view["pending_references"]),1)
        mol=next(r for r in view["references"] if r["identity_key"]==library.identity_key(self.ref))
        self.assertEqual(len(mol["assays"]),2)
        self.assertEqual({s["source_id"] for s in mol["assertions"]},{"alias","R"})

    def test_only_supported_explicit_amendments_affect_applicable_assertions(self):
        change={"kind":"WITHDRAWN","source_sha256":"a"*64,"identity_key":library.identity_key(self.ref),
                "affected_snapshot":self.first["artifact_hash"],"affected_field":"mechanism"}
        self.update["reference_amendments"]=[change]
        self.assertTrue(library.project(self.docs,self.goal)["references"][0]["target_mechanism_match"])
        self.update["sources"]=[{"sha256":"a"*64}]
        r=library.project(self.docs,self.goal)["references"][0]
        self.assertFalse(r["target_mechanism_match"])
        self.assertEqual(r["assays"],self.ref["assays"])
        change["affected_field"]="assay"
        change["assay_sha256"]=digest(self.ref["assays"][0])
        self.assertEqual(library.project(self.docs,self.goal)["references"][0]["assays"],[])
        change["affected_field"]="identity"
        self.assertEqual(library.project(self.docs,self.goal)["references"],[])
        self.assertTrue(library.project(self.docs,self.goal,"snapshot","first")["references"])

    def test_source_id_alias_or_collision_requires_exact_nomination(self):
        second=compound(key="ABCDEFGHIJKLMN-ZYXWVUTSRQ-A",smiles="C[C@@H](F)Cl")
        other=doc("stereo","ANTAGONIST",[second])
        view=library.project([other,self.first],self.goal)
        with self.assertRaises(HTTPException) as caught:
            discovery.nomination_reference(view,"R",None)
        self.assertEqual(caught.exception.status_code,409)
        wanted=library.identity_key(self.ref)
        self.assertEqual(discovery.nomination_reference(view,"R",wanted)["identity_key"],wanted)

    def test_conflict_does_not_invent_mechanism(self):
        delta=compound()
        delta["mechanism"]="AGONIST"
        refs=library.project([doc("second","ANTAGONIST",[delta]),self.first],self.goal)["references"]
        self.assertEqual(refs[0]["mechanism_status"],"CONFLICTING_EVIDENCE")
        self.assertFalse(refs[0]["target_mechanism_match"])

    def test_cross_study_or_changed_objective_snapshot_is_rejected(self):
        row={"job_id":"first","artifact_hash":"a"*64}
        def records(c,r,kind):return [row] if kind==discovery.SNAPSHOT else []
        job={"id":"first","objective":"ANTAGONIST","objective_version":self.goal}
        with patch.object(library.cpu_references,"records",side_effect=records), patch.object(library,"owned",return_value=job):
            for key,value in (("research_id","other"),("objective_version","other"),("job_id","else")):
                with patch.object(library,"get_blob",return_value=json.dumps({**self.first,key:value}).encode()), self.assertRaises(HTTPException):
                    library.source_documents(None,"study")

    def test_pending_occurrences_with_repeated_source_ids_remain_individually_selectable(self):
        repeated = {"id":"source-id", "identity_status":"UNDEFINED_STEREO"}
        first = {"job_id":"job-1", "artifact_hash":"snapshot-1", "objective_version":"goal",
                 "legacy":False, "pending_references":[repeated, repeated], "references":[repeated]}
        second = {**first, "job_id":"job-2", "artifact_hash":"snapshot-2"}
        view = library.project([second,first], "goal")
        keys = [r["evidence_row_id"] for r in view["pending_references"]]
        self.assertEqual(len(set(keys)), 6)
        self.assertEqual(view["references"], [])
        self.assertEqual(keys, [r["evidence_row_id"] for r in library.project([second,first], "goal")["pending_references"]])

    def test_scoped_report_keeps_cumulative_and_historical_views_independent(self):
        study={"id":"study","objective":"Antagonist","target_accession":"TEST","species":"Human"}
        version=library.objective_version(study,"ANTAGONIST")
        self.first["objective_version"]=self.update["objective_version"]=version
        with (patch.object(library,"source_documents",return_value=self.docs),
              patch.object(library.research_management,"lookup",return_value=study),
              patch.object(molecules,"report_evidence",return_value={}),
              patch("skill_agent_phase1_2.backend.cpu_public_structures.report_evidence",return_value={}),
              patch.object(reports,"records",return_value=[])):
            current=reports.snapshot(None,"study")
            original=reports.snapshot(None,"study",version,"first")
            latest=reports.snapshot(None,"study",version,"update")
            self.assertEqual(len(current["discovery"]["references"]),1)
            self.assertEqual(len(original["discovery"]["references"]),1)
            self.assertEqual(len(latest["discovery"]["references"]),0)
            self.assertNotEqual(current["reference_library"]["view_hash"],original["reference_library"]["view_hash"])
            self.assertEqual(self.first["references"],[self.ref])


class MethodAdmission(unittest.TestCase):
    def test_restricted_input_rejected_before_request_ticket(self):
        item={"id":"b","comparison_methods":["CONNECTIVITY"],"selection_key":"b"}
        batch=molecules.Batch(left=["b"],right=["b"],method="CHIRAL")
        async def mutate(request,fn):return fn(None)
        def validate(c):return molecules.qualified_selection(c,"study",batch)
        with (patch.object(molecules.research_management,"lookup"),
              patch.object(molecules,"catalog",return_value={"b":item}),
              patch.object(molecules,"ticket") as register, patch.object(molecules,"worker") as calculate):
            with self.assertRaises(HTTPException) as caught:
                asyncio.run(molecules.operation(None,mutate,Mock(),"study","BATCH",Mock(),preflight=validate))
            self.assertEqual(caught.exception.detail["restricted_ids"],["b"])
            register.assert_not_called()
            calculate.assert_not_called()
            batch.method="CONNECTIVITY"
            self.assertEqual(validate(None)["b"],item)
            with patch.object(molecules,"catalog",return_value={"b":item,"alias":item}):
                batch.left=["b","alias"]
                with self.assertRaises(HTTPException):validate(None)


if __name__=="__main__":
    unittest.main()
