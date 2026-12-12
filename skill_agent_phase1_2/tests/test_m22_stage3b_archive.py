"""Only synthetic files are sealed; the device monitor is exercised in its own tests."""
import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from skill_agent_phase1_2.scientific import m22_standard_archive as archive
from skill_agent_phase1_2.scientific import m22_native_pose_chemistry as chemistry
from skill_agent_phase1_2.scientific.m2_prediction_results import parse_native
from skill_agent_phase1_2.scientific.m2_uploads import strict_json, validate_inputs
from skill_agent_phase1_2.tests import test_m22_stage3b_chemistry as fixture
from skill_agent_phase1_2.tests.test_m22_native_chemistry import input_bytes


@unittest.skipUnless(fixture.Chem, "Use the installed RDKit QA interpreter")
class StandardArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.attempt = self.root/"attempt_0001"
        self.witness = self.root/"monitor"
        self.witness.mkdir()
        chem = fixture.Stage3bChemistry("test_crosswalk_keeps_actual_distinct_index_spaces_and_coverage")
        chem.setUp()
        cif = chem.cif.decode().replace("_atom_site.group_PDB", "_atom_site.label_seq_id\n_atom_site.group_PDB")
        cif = "\n".join((line.replace(" HETATM ", " . HETATM ") if " HETATM " in line else line)
                        for line in cif.splitlines())+"\n1 1 ATOM A ALA A 1 C CA 2 3 4 1 1\n"
        cif = cif.encode()
        native = ["boltz","predict","input.yaml","--seed","17","--model","boltz2","--use_potentials"]
        inputs = {"input.yaml":input_bytes(), "prediction_config.json":chemistry.encoded({"potentials":True}),
                  "run_manifest.json":chemistry.encoded({"native_cli":native})}
        inputs["manifest.json"] = chemistry.encoded({"schema":"fixture", "member_hashes":{n:chemistry.sha(v) for n,v in inputs.items()}})
        inputs["checksums.sha256"] = "".join(chemistry.sha(value)+"  "+name+"\n" for name,value in sorted(inputs.items())).encode()
        self.pkg = self.root/"package.zip"
        with zipfile.ZipFile(self.pkg,"x") as out:
            for name,value in inputs.items():
                out.writestr(name,value)
                self.save("input/"+name,value)
        self.package_sum = chemistry.sha(self.pkg.read_bytes())
        self.handoff = self.root/"external-handoff.json"
        self.handoff.write_bytes(chemistry.encoded({"package_id":"pkg","input_sha256":self.package_sum,
                "research_id":"fixture","specification_sha256":"a"*64,"input_members":strict_json(inputs["manifest.json"])["member_hashes"],"state":"AWAITING_EXTERNAL_RESULT"}))
        self.save("capture/capture.json",chem.capture)
        self.save("capture/preprocessed.sdf",chem.graph)
        self.save(archive.OUT+"input_model_0.cif",cif)
        self.save(archive.OUT+"affinity_input.json",b'{"affinity_pred_value":1}')
        self.save(archive.OUT+"confidence_input_model_0.json",b'{"confidence_score":0.4}')
        # An object NPY body remains inert, preserved only in the raw archive.
        unsafe = io.BytesIO()
        header = b"{'descr': '|O', 'fortran_order': False, 'shape': (1,)}\n"
        with zipfile.ZipFile(unsafe,"w") as z:
            z.writestr("data.npy",b"\x93NUMPY\x01\x00"+len(header).to_bytes(2,"little")+header+b"opaque-pickle-bytes")
        self.save(archive.OUT+"pre_affinity_input.npz",unsafe.getvalue())
        self.save("events.jsonl",b'{"stage":"engineering fixture"}\n')
        cap = strict_json(chem.capture)
        cap["job_id"]="input"
        fixed = chemistry.encoded(cap)
        self.save("capture/capture.json",fixed)
        attached = chemistry.export_pose(self.attempt/"chemistry",input_path=self.attempt/"input/input.yaml",
                    capture_path=self.attempt/"capture/capture.json",graph_path=self.attempt/"capture/preprocessed.sdf",
                    cif_path=self.attempt/(archive.OUT+"input_model_0.cif"),rank=0)
        self.trace = {"schema":"assign.native-standard-trace.v1","status":"COMPLETED","research_id":"fixture",
            "package_id":"pkg","package_sha256":self.package_sum,"specification_sha256":"a"*64,
            "config_sha256":chemistry.sha(inputs["prediction_config.json"]),"input_yaml_sha256":chemistry.sha(input_bytes()),
            "full_inchikey":chem.map["full_inchikey"],"actual_command":native,"requested_seed":17,"executed_seed":17,
            "run_id":"r1","attempt_id":"a1","checkpoint_sha256":{"structure":"b"*64,"affinity":"c"*64},
            "loaded_boltz_version":"2.2.1","pid":42,"process_start_ticks":100,"gpu_uuid":"GPU-fixture-only",
            "stages":[],"pose_chemistry":{"status":"VERIFIED","attachment":attached},
            "preprocessing":{"capture_sha256":chemistry.sha(fixed),"graph_sha256":chemistry.sha(chem.graph)},
            "outputs":{archive.OUT+p.name:chemistry.sha(p.read_bytes()) for p in (self.attempt/archive.OUT).iterdir()}}
        self.save(archive.TRACE,chemistry.encoded(self.trace))
        (self.witness/"process-observations.json").write_bytes(chemistry.encoded(
            {"pid":42,"process_start_ticks":100,"gpu_uuid":"GPU-fixture-only","samples":[]}))
        (self.witness/"completion.json").write_bytes(b'{"status":"ENGINEERING_FIXTURE"}')
        (self.witness/"process.log").write_bytes(b"unmodified synthetic stdout")

    def save(self,name,data):
        path = self.attempt/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(data)

    def archive(self):
        dest=self.root/"sealed"
        self.report=archive.archive_attempt(attempt=self.attempt,package=self.pkg,handoff=self.handoff,
                witness_dir=self.witness,destination=dest)
        return dest

    def test_safe_exchange_reopens_and_does_not_self_endorse(self):
        with patch.object(archive,"verify_witness") as verify:
            dest=self.archive()
            verify.assert_called_once()
        self.assertEqual(self.report["exchange_status"],"READY_FOR_REVIEW",self.report)
        self.assertEqual(self.report["review_status"],"AWAITING_INDEPENDENT_REVIEW")
        transport=(dest/self.report["exchange_name"]).read_bytes()
        files=validate_inputs([(self.report["exchange_name"],transport)])
        self.assertNotIn(archive.OUT+"pre_affinity_input.npz",files)
        with zipfile.ZipFile(dest/self.report["raw_name"]) as raw:
            self.assertIn(archive.OUT+"pre_affinity_input.npz",raw.namelist())
            self.assertEqual(raw.read("source/ASSIGN_Prediction_Package.zip"),self.pkg.read_bytes())
            for name in files.keys() & set(raw.namelist()):
                self.assertEqual(files[name],raw.read(name))
        ctx=strict_json(files["prediction-import.json"])
        self.assertEqual(ctx["native_pose_ligands"][0]["coordinates_sha256"],self.trace["outputs"][archive.OUT+"input_model_0.cif"])
        # Exercise the candidate parser with its actual configured isolated YAML worker.
        if os.environ.get("ASSIGN_RDKIT_PYTHON"):
            result, = parse_native(files,ctx,[512*1024**2],research_id="fixture")
            self.assertEqual(result["execution_evidence"]["status"],"DECLARED")
            self.assertIsNone(result["verified_result_seed"])
            self.assertEqual(len(result["poses"]),1)

    def test_failed_attempt_still_preserves_raw(self):
        self.save(archive.TRACE,chemistry.encoded({**self.trace,"status":"FAILED"}))
        dest=self.archive()
        self.assertTrue((dest/self.report["raw_name"]).is_file())
        self.assertEqual(self.report["exchange_status"],"BLOCKED")
        self.assertFalse(list(dest.glob("*Native_Result.zip")))

    def test_tampering_excluded_and_no_overwrite(self):
        self.save(archive.OUT+"confidence_input_model_0.json",b'{"confidence_score":0.6}')
        self.archive()
        self.assertEqual(self.report["reason"],"STANDARD_OUTPUT_INVENTORY_CONFLICT")
        with self.assertRaises(FileExistsError):
            self.archive()

    def test_scientific_limitation_exports_no_pose_sdf(self):
        self.trace["pose_chemistry"]={"status":"SCIENTIFIC_LIMITATION","reason":"NATIVE_CHEM_POSE_STEREO_UNKNOWN"}
        self.save(archive.TRACE,chemistry.encoded(self.trace))
        with patch.object(archive,"verify_witness"):
            dest=self.archive()
        self.assertEqual(self.report["pose_chemistry_status"],"SCIENTIFIC_LIMITATION")
        with zipfile.ZipFile(dest/self.report["exchange_name"]) as z:
            self.assertNotIn("chemistry/posed.sdf",z.namelist())
            self.assertNotIn("native_pose_ligands",strict_json(z.read("prediction-import.json")))

    def test_independent_process_evidence_rejection_retains_only_raw(self):
        with patch.object(archive,"verify_witness",
                   side_effect=ValueError("MODEL_PID_NOT_WITNESSED")):
            dest=self.archive()
        self.assertEqual(self.report["reason"],"MODEL_PID_NOT_WITNESSED")
        self.assertFalse(list(dest.glob("*Native_Result.zip")))


if __name__=="__main__":
    unittest.main()
