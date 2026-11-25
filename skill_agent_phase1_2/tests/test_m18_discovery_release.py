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
        self.assertEqual(result["strategy_pin"]["strategy"],"PUBLIC_EVIDENCE_DISCOVERY_V4")
        self.assertEqual(result["papers"][0]["abstract_access"]["status"],"LICENSED_TEXT")
        other=discover.discover("P12345","ANTAGONIST",Source(),stages=["literature"])
        self.assertNotIn("abstract",other["papers"][0])
        self.assertEqual(other["papers"][0]["abstract_access"]["status"],"SOURCE_LINK")
