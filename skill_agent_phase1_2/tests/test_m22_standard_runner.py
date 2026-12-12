"""CPU-only engineering fixtures; Trainer and model loaders below are sentinels."""
from contextlib import contextmanager
import copy
import importlib.util
import os
from pathlib import Path
import random
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from skill_agent_phase1_2.scientific import m22_native_capture as capture
from skill_agent_phase1_2.scientific import m22_standard_runner as runner
from skill_agent_phase1_2.scientific.m22_native_pose_chemistry import encoded, sha


class ProbeTarget:
    def __init__(self):
        self.named_atoms = [{"rdkit_index":0, "structure_index":8}, {"rdkit_index":1, "structure_index":6}]
        self.pos = [1.25, -2.5, 0.03125]


class ModelSentinel:
    @classmethod
    def load_from_checkpoint(cls, path, **opts):
        return ("model-sentinel", path, opts)


class StandardRunner(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        (self.root/"input").mkdir()
        self.yaml_path = self.root/"input"/"input.yaml"
        self.yaml_path.write_bytes(b'{"engineering":true}')
        self.output = self.root/"input"/"results"/"boltz_results_input"
        self.dest = self.root/"capture"
        self.cache = self.root/"cache"
        self.target = ProbeTarget()
        self.req = {"requested_seed":17,"run_id":"engineering","attempt_id":"attempt_0001",
                    "full_inchikey":"engineering-key","heavy_atoms":2,"sequence_length":2}
        self.trace = {"input_yaml_sha256":sha(self.yaml_path.read_bytes()), "executed_seed":None, "stages":[]}
        self.events, self.trainer_count, self.model_count = [], 0, 0
        self.action = "success"
        owner = self
        class TrainerSentinel:
            def __init__(self):
                owner.trainer_count += 1
            def predict(self, model):
                return model
        self.native = types.SimpleNamespace(process_inputs=self._native_process, seed_everything=lambda seed: seed,
                                           parse_yaml=lambda *args: self.target, Boltz2=ModelSentinel,
                                           download_boltz2=lambda path: self.fail("No downloads"), Trainer=TrainerSentinel)

    def capture_target(self, target, raw, **scope):
        self.assertIs(target, self.target)
        self.assertTrue(scope["stage3b"])
        graph = b"engineering graph"
        proof = {"run_id":scope["run_id"],"attempt_id":scope["attempt_id"],"input_yaml_sha256":sha(raw),
                 "graph_sha256":sha(graph),"full_inchikey":self.req["full_inchikey"],"ligand_chain":"B",
                 "job_id":"input","evidence_version":2, "named_atoms":target.named_atoms,
                 "constraint_coverage":{"covered_chiral_centers":1}}
        if self.action == "no_constraints":
            proof["constraint_coverage"]["covered_chiral_centers"] = 0
        if self.action == "bad_map":
            proof["named_atoms"] = [target.named_atoms[0],target.named_atoms[0]]
        if self.action == "wrong_molecule":
            proof["full_inchikey"] = "other"
        return encoded(proof), graph

    def _native_process(self, **kw):
        # Match the pinned CLI's behaviour: swallowed exceptions and persisted manifest.
        if self.action not in {"skip", "empty"}:
            try:
                target = self.native.parse_yaml(self.yaml_path, {}, self.cache, True)
                self.assertIs(target, self.target)
                if self.action == "double_swallowed":
                    self.native.parse_yaml(self.yaml_path, {}, self.cache, True)
            except ValueError:
                pass
        chains = [{"chain_name":"A","chain_id":0,"mol_type":0,"num_residues":2,"msa_id":"input_0"},
                  {"chain_name":"B","chain_id":1,"mol_type":3,"num_residues":1,"msa_id":-1}]
        record = {"id":"input","chains":chains,"affinity":{"chain_id":1}}
        if self.action == "wrong_binder":
            record["affinity"]["chain_id"] = 0
        records = [] if self.action == "empty" else [record]
        processed = kw["out_dir"]/"processed"
        processed.mkdir(parents=True)
        (processed/"manifest.json").write_bytes(encoded({"records":records}))
        for name in ("structures/input.npz","constraints/input.npz","msa/input_0.npz","mols/input.pkl"):
            p = processed/name
            p.parent.mkdir()
            if self.action == "missing_msa" and name.startswith("msa"):
                continue
            p.write_bytes(b"opaque generated fixture")
        if self.action == "changed_evidence":
            (self.dest/"capture.json").write_bytes(b"{}")

    @contextmanager
    def observe(self):
        native = self.native
        with patch.object(capture, "capture_target", side_effect=self.capture_target):
            with capture._observe_parser(native, native.parse_yaml, self.yaml_path, self.dest,
                                         run_id="engineering", attempt_id="attempt_0001", stage3b=True) as state:
                with runner.native_observers(native, state, self.root, self.dest, self.req, self.trace,
                                             self.cache, lambda e,p: self.events.append(e)):
                    yield

    def simulate(self):
        self.native.seed_everything(17)
        self.native.process_inputs(data=[self.yaml_path], out_dir=self.output, boltz2=True,
                                   use_msa_server=False, preprocessing_threads=1)
        trainer = self.native.Trainer()
        for i, name in enumerate(runner.WEIGHTS):
            args = {"recycling_steps":(3,5)[i], "sampling_steps":200,"diffusion_samples":(1,3)[i],
                    "max_parallel_samples":1}
            steering = {"num_particles":3,"fk_steering":not i,"physical_guidance_update":not i,
                        "contact_guidance_update":not i}
            if self.action == "off":
                steering["physical_guidance_update"] = False
            kw = {"affinity_mw_correction": self.action == "wrong_correction"} if i == 1 else {}
            model = self.native.Boltz2.load_from_checkpoint(self.cache/name, predict_args=args, steering_args=steering,
                                                          **kw)
            self.model_count += 1
            trainer.predict(model)

    def test_valid_process_identity_stages_and_restoration(self):
        original = dict(vars(self.native))
        before = copy.deepcopy(vars(self.target))
        raw_rng = random.getstate()
        numpy_rng = None
        try:
            import numpy
            numpy_rng = numpy.random.get_state()
        except ImportError:
            pass
        with self.observe():
            self.simulate()
        self.assertEqual(random.getstate(),raw_rng)
        if numpy_rng is not None:
            after = numpy.random.get_state()
            self.assertEqual(numpy_rng[0], after[0])
            self.assertEqual(numpy_rng[1].tobytes(),after[1].tobytes())
            self.assertEqual(numpy_rng[2:],after[2:])
        self.assertEqual(dict(vars(self.native)), original)
        self.assertEqual(self.trace["executed_seed"], 17)
        self.assertNotIn("affinity_mw_correction",self.trace["stages"][0])
        self.assertIs(self.trace["stages"][1]["affinity_mw_correction"], False)
        self.assertEqual(self.model_count,2)
        self.assertTrue(all(s["started_unix"] <= s["finished_unix"] and s["status"] == "COMPLETED" for s in self.trace["stages"]))
        self.assertEqual(self.trace["preprocessing"]["enters"],1)
        self.assertEqual(vars(self.target), before)

    @unittest.skipUnless(importlib.util.find_spec("torch") and importlib.util.find_spec("numpy"),
                         "CPU Torch and NumPy required for this RNG qualification")
    def test_observation_preserves_three_rng_states_and_fixed_output(self):
        import numpy as np
        import torch
        def rng_state():
            npstate = np.random.get_state()
            return (random.getstate(), (npstate[0], npstate[1].tobytes(), *npstate[2:]),
                    bytes(torch.get_rng_state().tolist()))
        emitted = encoded(vars(self.target))
        original_rng = rng_state()
        with self.observe():
            self.simulate()
        self.assertEqual(original_rng, rng_state())
        self.assertEqual(emitted, encoded(vars(self.target)))

    @unittest.skipUnless(all(importlib.util.find_spec(k) for k in ("torch", "numpy", "rdkit")),
                         "Requires installed CPU Torch, NumPy, and RDKit")
    def test_actual_rdkit_capture_preserves_rng_atom_order_and_writer_material(self):
        import numpy as np
        import torch
        from rdkit import Chem
        from skill_agent_phase1_2.scientific import m22_native_pose_chemistry as chem
        from skill_agent_phase1_2.tests.test_m22_native_chemistry import input_bytes
        from skill_agent_phase1_2.tests.test_m22_stage3b_chemistry import Stage3bChemistry
        fixture = Stage3bChemistry("test_crosswalk_keeps_actual_distinct_index_spaces_and_coverage")
        fixture.setUp()
        self.yaml_path.write_bytes(input_bytes())
        def fixed_writer_inputs():
            return (Chem.MolToMolBlock(fixture.mol, forceV3000=True),
                    copy.deepcopy(fixture.target.structure.atoms),
                    copy.deepcopy(fixture.target.residue_constraints.chiral_atom_constraints),
                    sha(fixture.cif))
        def rng_state():
            n = np.random.get_state()
            return (random.getstate(), n[0], n[1].tobytes(), *n[2:], bytes(torch.get_rng_state().tolist()))
        baseline = fixed_writer_inputs()
        rng = rng_state()
        native = types.SimpleNamespace(parse_yaml=lambda *args: fixture.target)
        with patch.object(chem, "installed_source", return_value=chem.SOURCE):
            with capture._observe_parser(native, native.parse_yaml, self.yaml_path, self.dest, run_id="r1",
                                         attempt_id="a1", stage3b=True) as state:
                actual = native.parse_yaml(self.yaml_path, {}, self.cache, True)
                self.assertIs(actual, fixture.target)
                state.check()
        self.assertEqual(rng_state(),rng)
        self.assertEqual(fixed_writer_inputs(),baseline)
        self.assertEqual((self.dest/"capture.json").read_bytes(),fixture.capture)
        self.assertEqual((self.dest/"preprocessed.sdf").read_bytes(),fixture.graph)

    def test_capture_failure_always_precedes_trainer_and_load(self):
        for action in ("skip","empty","double_swallowed","no_constraints","bad_map","wrong_molecule",
                       "changed_evidence","wrong_binder","missing_msa","old_cache"):
            with self.subTest(action=action):
                case = StandardRunner()
                case.setUp()
                try:
                    case.action = action
                    if action == "old_cache":
                        (case.output/"processed").mkdir(parents=True)
                    with self.assertRaises(ValueError), case.observe():
                        case.simulate()
                    self.assertEqual((case.trainer_count,case.model_count),(0,0))
                finally:
                    case.doCleanups()

    def test_wrong_actual_stage_rejected_before_load(self):
        self.action = "off"
        with self.assertRaisesRegex(ValueError,"STAGE_CONFIG"), self.observe():
            self.simulate()
        self.assertEqual(self.model_count,0)

    def test_affinity_mw_drift_is_rejected_before_affinity_load(self):
        self.action = "wrong_correction"
        with self.assertRaisesRegex(ValueError,"STAGE_CONFIG"), self.observe():
            self.simulate()
        self.assertEqual(self.model_count,1)
        self.assertEqual([s["stage"] for s in self.trace["stages"]], ["structure"])

    def test_cpu_metadata_gates_actual_interpreter_torch_binary_and_cuda_build(self):
        torch_path = self.root/"torch"/"__init__.py"
        for python, version, cuda, package, imported, valid in (
                ("3.10.20","2.10.0+cu128","12.8","2.10.0+cu128",torch_path,True),
                ("3.10.20","2.10.0+cu128","12.8","2.10.0",torch_path,True),
                ("3.10.19","2.10.0+cu128","12.8","2.10.0+cu128",torch_path,False),
                ("3.10.20","2.10.0+cpu",None,"2.10.0",torch_path,False),
                ("3.10.20","2.10.0+cu128","12.6","2.10.0+cu128",torch_path,False),
                ("3.10.20","2.10.0+cu128","12.8","2.10.0+cu126",torch_path,False),
                ("3.10.20","2.10.0+cu128","12.8","2.10.0+cu128",self.root/"shadow.py",False)):
            module = types.SimpleNamespace(__version__=version,version=types.SimpleNamespace(cuda=cuda),__file__=str(imported))
            distributions = {"torch":types.SimpleNamespace(version=package, locate_file=lambda name: self.root/name),
                             "boltz":types.SimpleNamespace(version="2.2.1")}
            with self.subTest(python=python,torch=version,cuda=cuda,package=package,path=imported), \
                    patch.dict(sys.modules,{"torch":module}), patch.object(runner, "distribution", distributions.__getitem__), \
                    patch.object(runner.platform,"python_version",return_value=python):
                if valid:
                    observed = runner.installed_runtime()
                    self.assertEqual((observed["python_version"],observed["torch_version"],observed["torch_cuda_build"]),
                                     (python,version,cuda))
                else:
                    with self.assertRaisesRegex(ValueError,"INSTALLED_VERSION"):
                        runner.installed_runtime()

    def test_unbound_approval_or_engineering_phase_refused(self):
        raw = encoded({"phase":"STAGE3B"})
        with self.assertRaisesRegex(ValueError,"PIN"):
            runner.validate_request(raw, "0"*64)
        with self.assertRaisesRegex(ValueError,"APPROVAL"):
            runner.validate_request(raw,sha(raw))

    def test_capture_failure_latch_handles_swallowed_original_exception(self):
        def fail(*args):
            raise RuntimeError("simulated native parse exception")
        self.native.parse_yaml = fail
        with self.assertRaisesRegex(ValueError,"CAPTURE_UNAVAILABLE"):
            with self.observe():
                try:
                    self.native.parse_yaml(self.yaml_path,{},self.cache,True)
                except RuntimeError:
                    pass
        self.assertIs(self.native.parse_yaml, fail)


if __name__ == "__main__":
    unittest.main()
