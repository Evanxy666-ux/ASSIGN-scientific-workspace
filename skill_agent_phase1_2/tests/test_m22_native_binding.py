"""Engineering-only contracts. Test hashes and runtime statements never qualify historical data."""
import io
import json
import unittest
import zipfile
from unittest.mock import Mock, patch

from skill_agent_phase1_2.backend import m2_packages, m2_prediction_results as registry
from skill_agent_phase1_2.scientific.m2_prediction_results import parse_native, sha
from skill_agent_phase1_2.tests.test_m2_prediction_results import native_input


def encoded(data):
    return json.dumps(data, separators=(",", ":")).encode()


def sample():
    files = {"x.yaml": native_input(), "affinity_x.json": encoded({"affinity_pred_value": -1.0}),
             "execution-log.txt": b"synthetic test receipt: run complete"}
    receipt = {"schema": "assign.external-runtime-receipt.v2", "status": "COMPLETED", "model": "boltz2",
               "research_id": "alpha", "external_job_id": "x", "run_id": "run-x", "attempt_id": "attempt-1",
               "input_yaml_sha256": sha(files["x.yaml"]), "output_hashes":{"affinity":sha(files["affinity_x.json"])},
               "requested_seed": 17, "executed_seed": 17, "loaded_boltz_version": "2.2.1",
               "actual_command":["boltz","predict","input.yaml","--seed","17"],
               "trace_member":"execution-log.txt","trace_sha256":sha(files["execution-log.txt"]),
               "checkpoint_sha256":{"affinity":"a"*64,"structure":"b"*64}}
    files["runtime.json"] = encoded(receipt)
    return files, receipt


class NativeSource(unittest.TestCase):
    def read(self, files, *, reviewed=(), research="alpha"):
        return parse_native(files, {"runtime_receipt_member":"runtime.json"}, [4096],
                            research_id=research, reviewed_receipts=reviewed)[0]

    def test_uploaded_receipt_only_reports_seed(self):
        files, _ = sample()
        row = self.read(files)
        self.assertEqual(row["execution_evidence"]["reported_executed_seed"], 17)
        self.assertEqual(row["requested_seed"], 17)
        for name in ("executed_seed", "verified_result_seed", "seed", "model_version"):
            self.assertIsNone(row[name])
        self.assertIsNone(row["affinity"]["ic50_like_nm"])

    def test_independent_review_and_matching_evidence(self):
        files, _ = sample()
        row = self.read(files, reviewed={sha(files["runtime.json"])})
        self.assertEqual((row["executed_seed"], row["verified_result_seed"], row["seed"]), (17,17,17))
        self.assertEqual(row["model_version"], "2.2.1")
        self.assertIsNone(row["selected_index"])

    def test_tamper_input_output_scope_command_and_trace(self):
        for filename in ("affinity_x.json","execution-log.txt","x.yaml"):
            files, _ = sample()
            files[filename] += b" "
            with self.subTest(filename=filename), self.assertRaises(ValueError):
                self.read(files, reviewed={sha(files["runtime.json"])})
        files, receipt = sample()
        with self.assertRaisesRegex(ValueError,"RUNTIME_RECEIPT_NOT_BOUND"):
            self.read(files, research="beta", reviewed={sha(files["runtime.json"])})
        receipt["actual_command"][-1]="29"
        files["runtime.json"]=encoded(receipt)
        with self.assertRaisesRegex(ValueError,"NATIVE_EXECUTION_SEED_CONFLICT"):
            self.read(files, reviewed={sha(files["runtime.json"])})

    def test_unreviewed_cli_switch_is_not_silently_dropped(self):
        files, receipt = sample()
        receipt["actual_command"].extend(["--different_scientific_protocol","on"])
        files["runtime.json"] = encoded(receipt)
        with self.assertRaisesRegex(ValueError,"UNREVIEWED_NATIVE_EXECUTION_OPTION"):
            self.read(files, reviewed={sha(files["runtime.json"])})

    def test_same_outputs_remain_one_run_and_changed_proof_requires_review(self):
        files, _ = sample()
        row = self.read(files)
        row["molecule_id"] = "original"
        row["poses"] = [{"sample_index":0}]
        db = Mock()
        db.execute.return_value = [{"metadata":row}]
        self.assertIs(registry._existing_native(db,"alpha",row),row)
        supplemental = {**row,"poses":[{"sample_index":0,"ligand_sdf_sha256":"a"*64}]}
        with self.assertRaisesRegex(ValueError,"POSE_EVIDENCE_CHANGE_REQUIRES_REVIEW"):
            registry._existing_native(db,"alpha",supplemental)
        altered = {**row,"artifacts":{**row["artifacts"],"runtime_receipt":"b"*64}}
        with self.assertRaisesRegex(ValueError,"RUNTIME_EVIDENCE_CHANGE_REQUIRES_REVIEW"):
            registry._existing_native(db,"alpha",altered)

    def test_unattested_v1_preserves_raw_fields_without_qualified_seed_or_units(self):
        files, v2 = sample()
        v1 = {k:v2[k] for k in ("status","external_job_id","input_yaml_sha256","loaded_boltz_version")}
        v1.update(schema="assign.external-runtime-receipt.v1", affinity_output_sha256=sha(files["affinity_x.json"]))
        files["runtime.json"]=encoded(v1)
        row=self.read(files, reviewed={sha(files["runtime.json"])})
        self.assertIsNone(row["seed"])
        self.assertEqual(row["affinity"]["raw"]["affinity_pred_value"],-1.0)
        self.assertIsNone(row["model_version"])


class OriginalIdentity(unittest.TestCase):
    def setUp(self):
        self.run = parse_native({"x.yaml":native_input(),"affinity_x.json":b'{"affinity_pred_value":0}'},{},[4096])[0]
        self.study={"target_accession":"TARGET","species":"Human"}
        self.identity={"full_inchikey":"example-key","identity_hash":"complete-identity","canonical_isomeric_smiles":"CCO"}
        self.chem={"CCO":{"grade":"A","identity":self.identity,"descriptors":{"Formula":"C2H6O"}}}
        self.parent={**self.identity,"id":"screen:screen-id:original-object","label":"original","role":"PARENT"}
        self.construct={"id":"construct-1","sequence_sha256":self.run["sequence_sha256"],
                        "accession":"TARGET","canonical_positions":[2,3,5,6]}
        self.project={"molecules":[self.parent],"constructs":[self.construct]}
        self.spec={**self.identity,"accession":"TARGET","species":"Human","sequence_sha256":self.run["sequence_sha256"],
                   "construct_id":"construct-1","molecule_id":self.parent["id"],"role":"PARENT"}

    def test_original_object_and_noncontiguous_map(self):
        registry._bind(self.run,self.study,self.project,self.chem,specification=self.spec)
        self.assertEqual(self.run["molecule_id"],self.parent["id"])
        self.assertEqual((self.run["role"], self.run["ligand_formula"]), ("PARENT","C2H6O"))
        self.assertEqual(self.run["canonical_positions"],[2,3,5,6])

    def test_ambiguous_exact_alias_needs_original_specification(self):
        self.project["molecules"].append({**self.parent,"role":"USER_PROVIDED","id":"alias"})
        with self.assertRaisesRegex(ValueError,"AMBIGUOUS_STUDY_MOLECULE"):
            registry._bind(self.run,self.study,self.project,self.chem)
        registry._bind(self.run,self.study,self.project,self.chem,specification=self.spec)
        self.assertEqual(self.run["molecule_id"], self.parent["id"])

    def test_changed_stereo_or_wrong_original_object_is_rejected(self):
        for spec in (dict(self.spec,full_inchikey="different-stereo"), dict(self.spec,molecule_id="wrong")):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                registry._bind(self.run,self.study,self.project,self.chem,specification=spec)


class RequestedSpecification(unittest.TestCase):
    @staticmethod
    def package(seed):
        yaml = native_input()
        config=encoded({"seed":seed})
        run=encoded({"native_cli":["boltz","predict","input.yaml","--seed",str(seed)]})
        manifest={"schema":m2_packages.builder.VERSION,"protocol":"STANDARD","research_id":"alpha",
                  "seed":seed,"guidance":{"mode":"UNCONSTRAINED"},"qualification":"NATIVE_INPUT_VALIDATED","limits":[],
                  "molecule":{"id":"original-id","role":"PARENT","identity_hash":"idh","smiles":"CCO","full_inchikey":"full"},
                  "construct":{"accession":"example","species":"Human","sequence_sha256":"seq"},
                  "member_hashes":{"input.yaml":sha(yaml),"prediction_config.json":sha(config),"run_manifest.json":sha(run)}}
        output=io.BytesIO()
        with zipfile.ZipFile(output,"w") as z:
            for name,value in {"input.yaml":yaml,"prediction_config.json":config,"run_manifest.json":run,
                               "manifest.json":encoded(manifest)}.items():
                z.writestr(name,value)
        raw=output.getvalue()
        record={"id":str(seed),"protocol":"STANDARD","package_sha256":sha(raw),"molecule_id":"original-id",
                "construct_id":"actual-construct","seed":seed}
        return record,raw

    def test_original_input_and_csv_alone_cannot_prove_outputs_from_web_spec(self):
        record, raw = self.package(17)
        files, _ = sample()
        run = parse_native(files,{"runtime_receipt_member":"runtime.json"},[4096],research_id="alpha")[0]
        run["provenance"] = "ORIGINAL_INPUT_VERIFIED"
        with patch.object(m2_packages.history.cpu_references,"records",return_value=[record]), \
                patch.object(m2_packages,"get_blob",return_value=raw):
            registry._native_specification(None,"alpha",run,{}, {},None)
        self.assertEqual(run["result_binding"],"INPUT_ONLY_OUTPUT_PROVENANCE_REQUIRED")
        self.assertEqual(run["requested_seed"],17)
        self.assertIsNone(run["verified_result_seed"])

    def test_same_yaml_multiple_settings_disambiguated_by_registered_content(self):
        records=[self.package(seed) for seed in (17,43)]
        blobs={r["package_sha256"]:b for r,b in records}
        with patch.object(m2_packages.history.cpu_references,"records",return_value=[r for r,_ in records]), \
                patch.object(m2_packages,"get_blob",side_effect=blobs.__getitem__):
            with self.assertRaisesRegex(ValueError,"AMBIGUOUS_REGISTERED_SPECIFICATION"):
                m2_packages.registered_standard_input(None,"alpha",sha(native_input()))
            spec=m2_packages.registered_standard_input(None,"alpha",sha(native_input()),package_sha256=records[1][0]["package_sha256"])
            self.assertEqual((spec["requested_seed"],spec["molecule_id"]),(43,"original-id"))
            with self.assertRaisesRegex(ValueError,"REGISTERED_PACKAGE_SCOPE_OR_INPUT_MISMATCH"):
                m2_packages.registered_standard_input(None,"alpha","9"*64,package_sha256=records[1][0]["package_sha256"])


if __name__ == "__main__":
    unittest.main()
