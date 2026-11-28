"""Synthetic process evidence only; no CUDA initialization or scientific records."""
import copy
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from skill_agent_phase1_2.scientific import m22_device_witness as dw
from skill_agent_phase1_2.scientific.m22_standard_witness_validation import verify_standard_observations

GPU = "GPU-00000000-0000-0000-0000-000000000001"


def proof():
    ids = {"run_id": "fixture", "attempt_id": "attempt_0001"}
    r = dict(ids, schema="assign.external-runtime-receipt.v2", status="COMPLETED", execution_device="GPU",
             actual_command=["boltz", "predict", "input.yaml", "--model", "boltz2", "--seed", "17", "--use_potentials"],
             package_sha256="a"*64,specification_sha256="b"*64,config_sha256="c"*64,input_yaml_sha256="d"*64,
             research_id="engineering",requested_seed=17,executed_seed=17,
             checkpoint_sha256={"structure":"1"*64,"affinity":"2"*64},output_hashes={"coordinates_0":"3"*64})
    witness = dict(ids,pid=17,process_start_ticks=123,gpu_uuid=GPU,phase="STAGE4")
    complete = dict(ids,phase="STAGE4",gate="STAGE4_PROCESS",gpu_uuid=GPU,status="PASS",authorization_sha256="f"*64)
    trace = dict(r,**{k:v for k,v in witness.items() if k not in r}, cuda_visible_devices=GPU,
                 loaded_boltz_version="2.2.1", runtime_environment={
                     "python_version":"3.10.20","python_executable":"/fixture/bin/python","boltz_version":"2.2.1",
                     "torch_version":"2.10.0+cu128","torch_distribution":"2.10.0+cu128","torch_cuda_build":"12.8"},
                 outputs={"path.cif":"3"*64},stages=[],authorization_sha256="f"*64)
    obs = dict(witness, schema="assign.gpu-process-observations.v1", samples=[[10.5,GPU,17,200],[20.5,GPU,17,300]], returncode=0)
    argv = ["/fixture/bin/python","-B","-m","skill_agent_phase1_2.scientific.m22_standard_runner",
            "--authorization","/fixture/authorization.json","--authorization-sha256","f"*64,
            "--package","/fixture/input.zip","--handoff","/fixture/handoff.json","--attempt-dir","/fixture/attempt_0001"]
    trace["os_argv"] = list(argv)
    obs["os_argv"] = list(argv)
    for stage, rec, n, start in (("structure",3,1,10),("affinity",5,3,20)):
        structure = stage == "structure"
        trace["stages"].append(dict(stage=stage,status="COMPLETED",started_unix=start,finished_unix=start+1,
                   checkpoint_sha256=r["checkpoint_sha256"][stage],steering={"fk_steering":structure,"physical_guidance_update":structure,
                   "contact_guidance_update":structure,"num_particles":3},prediction={"recycling_steps":rec,"sampling_steps":200,
                   "diffusion_samples":n,"max_parallel_samples":1}))
        if not structure:
            trace["stages"][-1]["affinity_mw_correction"] = False
    return [r,trace,witness,obs,complete]


class ObservationTests(unittest.TestCase):
    def test_stage_and_device_binding(self):
        data=proof()
        verify_standard_observations(*data)
        for idx,key,value in [(1,"gpu_uuid","wrong"),(3,"process_start_ticks",234),(2,"pid",18),(4,"phase","P2B"),
                              (1,"executed_seed",None),(3,"samples",[[0,GPU,17,300]]),(3,"returncode",1),
                              (1,"outputs",{}),(1,"authorization_sha256","a"*64),(4,"status","UNKNOWN")]:
            with self.subTest(key=key):
                other=copy.deepcopy(data)
                other[idx][key]=value
                with self.assertRaises(ValueError): verify_standard_observations(*other)
        for stage,key,value in [(0,"steering",{}),(1,"prediction",{}),(0,"status","STARTED"),
                                (1,"affinity_mw_correction",True),(1,"affinity_mw_correction",0)]:
            other=copy.deepcopy(data)
            other[1]["stages"][stage][key]=value
            with self.assertRaises(ValueError): verify_standard_observations(*other)

    def test_unsubstantiated_runtime_or_missing_mw_flag_rejected(self):
        for key, value in (("python_version","3.10.19"),("torch_version","2.10.0+cpu"),("torch_cuda_build","12.6"),
                           ("torch_distribution","2.10.0+cu126"),("boltz_version","2.2.0"),("python_executable",None)):
            with self.subTest(key=key):
                data = proof()
                data[1]["runtime_environment"][key] = value
                with self.assertRaisesRegex(ValueError,"WITNESS_MISMATCH"):
                    verify_standard_observations(*data)
        data = proof()
        del data[1]["stages"][1]["affinity_mw_correction"]
        with self.assertRaisesRegex(ValueError,"WITNESS_MISMATCH"):
            verify_standard_observations(*data)

    def test_os_command_requires_independent_argv_and_exact_runner_entry(self):
        for index, value, tamper_with_trace in ((3, "other_runner", False),(3, "other_runner", True),
                                               (7,"a"*64,True),(1,"-c",True),(5,"relative-path",True)):
            data = proof()
            data[3]["os_argv"][index] = value
            if tamper_with_trace:
                data[1]["os_argv"][index] = value
            with self.subTest(index=index,value=value,tamper_with_trace=tamper_with_trace), \
                    self.assertRaisesRegex(ValueError,"WITNESS_MISMATCH"):
                verify_standard_observations(*data)

    def test_probe_over_target_and_missing_device_cannot_pass(self):
        req={"phase":"P2B","gpu_uuid":GPU,"run_id":"test","attempt_id":"attempt_0001"}
        for condition,expected in [([(GPU,12,"513")],"PROBE_MEMORY_TARGET_EXCEEDED"),
                                   ([(GPU,12,"N/A")],"UNATTRIBUTABLE_GPU_SAMPLE")]:
            with self.subTest(signal=expected), tempfile.TemporaryDirectory() as t:
                proc=Mock(pid=12,returncode=1)
                proc.poll.side_effect=[None,1]
                with patch.object(dw,"start_ticks",return_value=123), patch.object(dw,"apps",return_value=condition):
                    with self.assertRaisesRegex(ValueError,expected):
                        dw.observe(req,proc,123,Path(t),time.monotonic()+60)
                self.assertEqual(json.loads((Path(t)/"process-observations.json").read_text())["returncode"],1)
