"""Service boundary tests use only synthetic files and a real isolated chemistry interpreter."""
import base64
import json
import os
import subprocess
import unittest
from unittest.mock import patch

from skill_agent_phase1_2.backend import m2_prediction_results as registry
from skill_agent_phase1_2.tests.test_m22_native_binding import encoded, sample, sha


@unittest.skipUnless(os.environ.get("ASSIGN_RDKIT_PYTHON"), "Set the reviewed chemistry interpreter to run Gate P integration.")
class GatePImport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        script = """import base64,json
from skill_agent_phase1_2.tests.test_m22_native_chemistry import NativeChemistry
case=NativeChemistry('test_native_capture_and_full_same_pose_binding')
case.setUp()
print(json.dumps({k:base64.b64encode(v).decode('ascii') for k,v in case.raw.items()}))
"""
        output=subprocess.run([os.environ["ASSIGN_RDKIT_PYTHON"],"-B","-c",script],cwd=registry.PROJECT,
                              check=True,capture_output=True,timeout=45)
        cls.source={k:base64.b64decode(v,validate=True) for k,v in json.loads(output.stdout).items()}

    def setUp(self):
        mapped=json.loads(self.source["map"])
        self.files={**self.source,"capture.json":self.source["capture"],"graph.sdf":self.source["graph"],
                    "atom-map.json":self.source["map"],"posed.sdf":self.source["posed"]}
        self.run={"full_inchikey":mapped["full_inchikey"],"smiles":"C[C@H](F)Cl","external_job_id":"case",
                  "artifacts":{"input_yaml":mapped["input_yaml_sha256"]},"poses":[{
                  "sample_index":0,"coordinates_sha256":mapped["coordinates_sha256"],
                  "coordinate_binding":{"label_ligand_chain":"B"},"ligand_sdf_sha256":sha(self.source["posed"])}],
                  "execution_evidence":{"status":"INDEPENDENTLY_REVIEWED","verified_model_version":"2.2.1",
                  "pose_chemistry_sha256":{"0":sha(self.source["map"])},"run_id":"r1","attempt_id":"a1",
                  "receipt_sha256":"a"*64}}
        self.context={"native_pose_ligands":[{"sample_index":0,"member":"posed.sdf","map_member":"atom-map.json",
                  "map_sha256":sha(self.source["map"]),"capture_member":"capture.json","graph_member":"graph.sdf"}]}

    def test_backend_verifies_and_registers_the_audited_map(self):
        registry.verify_native_pose_chemistry(self.run,self.files,self.context)
        proof=self.run["poses"][0]["native_chemistry"]
        self.assertEqual(proof["map_sha256"],sha(self.source["map"]))
        self.assertEqual(proof["graph_sha256"],sha(self.source["graph"]))
        self.assertEqual(proof["capture_sha256"],sha(self.source["capture"]))
        self.assertEqual(proof["runtime_receipt_sha256"],"a"*64)

    def test_chemical_evidence_may_not_be_omitted_self_endorsed_or_from_another_attempt(self):
        with self.assertRaisesRegex(ValueError,"REVIEWED_MAP_REQUIRED"):
            registry.verify_native_pose_chemistry(self.run,self.files,{})
        self.run["execution_evidence"]["status"]="DECLARED"
        with self.assertRaisesRegex(ValueError,"REVIEWED_MAP_REQUIRED"):
            registry.verify_native_pose_chemistry(self.run,self.files,self.context)
        self.run["execution_evidence"].update(status="INDEPENDENTLY_REVIEWED",attempt_id="foreign")
        with self.assertRaisesRegex(ValueError,"REVIEWED_IDENTITY_CONFLICT"):
            registry.verify_native_pose_chemistry(self.run,self.files,self.context)

    def test_new_chemistry_cannot_silently_enrich_prior_result(self):
        from unittest.mock import Mock
        registry.verify_native_pose_chemistry(self.run,self.files,self.context)
        item=self.run["poses"][0]
        old={**self.run,"adapter":"BOLTZ_NATIVE_V1","sequence_sha256":"s",
             "poses":[{k:v for k,v in item.items() if k!="native_chemistry"}]}
        conn=Mock()
        conn.execute.return_value=[{"metadata":old}]
        with self.assertRaisesRegex(ValueError,"EVIDENCE_CHANGE_REQUIRES_REVIEW"):
            registry._existing_native(conn,"case-study",{**old,"poses":[item]})

    def test_registered_reviewed_input_status_preserves_raw_bytes_and_requires_attestation(self):
        files, receipt=sample()
        receipt.update(package_sha256="1"*64,specification_sha256="2"*64,config_sha256="3"*64)
        files["runtime.json"]=encoded(receipt)
        params={"runtime_receipt_member":"runtime.json"}
        spec={k:receipt[k] for k in ("package_sha256","specification_sha256","config_sha256")}
        spec.update(package_id="p",expected_model_version="2.2.1",native_cli=receipt["actual_command"],
                    requested_seed=17,molecule_id="m",construct_id="c",role="PARENT",manifest_sha256="4"*64,member_hashes={})
        for reviewed in ((),[sha(files["runtime.json"])]):
            imported=registry.parse_native(files,params,[16384],research_id="alpha",reviewed_receipts=reviewed)[0]
            with patch.object(registry.m2_packages,"registered_standard_input",return_value=spec):
                registry._native_specification(None,"alpha",imported,files,params,None)
            self.assertEqual(imported["provenance"],"ORIGINAL_INPUT_VERIFIED" if reviewed else "PARTIAL_RUN_PROVENANCE")
            self.assertEqual(imported["artifacts"]["input_yaml"],sha(files["x.yaml"]))
            self.assertEqual("input_provenance" in imported,bool(reviewed))
