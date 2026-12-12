import json
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException

from skill_agent_phase1_2.backend import m2_historical_assets as historical
from skill_agent_phase1_2.backend import cpu_reference_library as refs
from skill_agent_phase1_2.backend.cpu_storage import sha


def package():
    files={"target.fasta":b">A00001|8-10\nACG\n","authority.csv":b"ID,Key,Role,Parent\none,AAAAAAAAAAAAAA-BBBBBBBBBB-C,REFERENCE,\n","one.sdf":b"known chemistry source"}
    manifest={"schema":historical.CONTRACT,"sources":{k:sha(v) for k,v in files.items()},
              "target":{"accession":"A00001","species":"Homo sapiens"},
              "construct":{"fasta":"target.fasta","type":"domain","canonical_positions":[8,9,10],"sequence_sha256":sha(b"ACG")},
              "molecules":[{"role":"PREDICTED_REFERENCE","source_id":"one","label":"Reference","sdf":"one.sdf",
                            "full_inchikey":"AAAAAAAAAAAAAA-BBBBBBBBBB-C","authority":{"file":"authority.csv","id_column":"ID","key_column":"Key","role_column":"Role","parent_column":"Parent"}}]}
    files["manifest.json"]=json.dumps(manifest).encode()
    return manifest,files


class HistoricalEvidence(unittest.TestCase):
    def setUp(self):
        self.manifest,self.files=package()
        self.target=self.manifest["target"]
        self.study={"target_accession":self.target["accession"],"species":self.target["species"]}

    def test_source_and_scope_rejected_before_chemistry(self):
        with patch.object(historical.library,"worker") as worker:
            with self.assertRaises(HTTPException):
                historical.parse(self.files,dict(self.study,target_accession="Q00000"))
            with self.assertRaises(HTTPException):
                historical.parse(dict(self.files,**{"one.sdf":b"changed"}),self.study)
            worker.assert_not_called()

    def test_mapping_rejects_duplicate_position(self):
        spec=dict(self.manifest["construct"],canonical_positions=[8,8,10])
        with self.assertRaises(HTTPException):
            historical.construct_record(spec,self.files,self.target)

    def test_conflicting_or_unbound_lineage_fails(self):
        with self.assertRaises(HTTPException):
            historical.lineage_records([],{"child":{"source_id":"child","role":"DERIVATIVE"}},self.files,None)

    def test_partial_property_does_not_create_verified_value(self):
        result=historical.property_records([{"molecule":"missing","type":"ADMET"}],{},self.files,None)
        self.assertEqual(result[0]["status"],"PENDING_VERIFICATION")
        self.assertNotIn("endpoints",result[0])

    def test_historical_reference_has_source_without_search_or_assay(self):
        record={"id":"input-batch-id","molecule_id":"m1","label":"R","role":"PREDICTED_REFERENCE",
                "full_inchikey":"AAAAAAAAAAAAAA-BBBBBBBBBB-C","canonical_isomeric_smiles":"CC","identity_hash":"h","registry_sha256":"s"}
        with patch.object(historical.cpu_references,"records",return_value=[record]):
            docs=historical.reference_documents(None,"study")
        view=refs.project(docs,None)
        self.assertEqual(len(view["references"]),1)
        ref=view["references"][0]
        self.assertEqual(ref["catalog_id"],"m1")
        self.assertEqual(ref["roles"],["PREDICTED_REFERENCE"])
        self.assertEqual(ref["assays"],[])
        self.assertIsNone(ref["source_job_id"])
        self.assertEqual(ref["source_registration_id"],"input-batch-id")
        self.assertFalse(ref["target_mechanism_match"])
        self.assertFalse(refs.project(docs,None,"latest")["references"])

    def test_preview_binds_content_and_scope(self):
        data={"construct":{}, "molecules":[],"lineage":[],"evidence":[]}
        with patch.object(historical,"binding",return_value={}), patch.object(historical.cpu_references,"records",return_value=[]):
            a=historical.preview_for(None,"a",self.files,data)
            b=historical.preview_for(None,"b",self.files,data)
            self.assertEqual(a["package_sha256"],b["package_sha256"])
            self.assertNotEqual(a["preview_sha256"],b["preview_sha256"])
