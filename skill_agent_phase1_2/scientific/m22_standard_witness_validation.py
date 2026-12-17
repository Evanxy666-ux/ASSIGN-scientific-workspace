"""Validate an explicitly reviewed Standard On execution against independent process observations."""
import math
import re

from .m22_native_provenance import scientific_command


def approved_runtime(environment):
    return (isinstance(environment, dict) and environment.get("python_version") == "3.10.20"
            and environment.get("boltz_version") == "2.2.1" and environment.get("torch_version") == "2.10.0+cu128"
            and environment.get("torch_cuda_build") == "12.8"
            and environment.get("torch_distribution") in ("2.10.0", "2.10.0+cu128"))


def verify_standard_observations(receipt, trace, witness, observations, completion):
    def check(ok):
        if not ok:
            raise ValueError("STANDARD_NATIVE_EXECUTION_WITNESS_MISMATCH")

    check(all(isinstance(x, dict) for x in (receipt, trace, witness, observations, completion)))
    environment = trace.get("runtime_environment")
    check(approved_runtime(environment) and trace.get("loaded_boltz_version") == environment["boltz_version"]
          and isinstance(environment.get("python_executable"), str) and environment["python_executable"].startswith("/"))
    argv = observations.get("os_argv")
    check(isinstance(argv, list) and len(argv) == 14 and all(isinstance(a, str) and a for a in argv)
          and argv == trace.get("os_argv") and argv[0].startswith("/")
          and argv[1:4] == ["-B", "-m", "skill_agent_phase1_2.scientific.m22_standard_runner"]
          and argv[4::2] == ["--authorization", "--authorization-sha256", "--package", "--handoff", "--attempt-dir"]
          and argv[7] == trace.get("authorization_sha256") and all(argv[i].startswith("/") for i in (5, 9, 11, 13)))
    device = witness.get("gpu_uuid")
    check(isinstance(device, str) and re.fullmatch(r"GPU-[\da-fA-F]{8}(?:-[\da-fA-F]{4}){3}-[\da-fA-F]{12}", device))
    check(trace.get("gpu_uuid") == trace.get("cuda_visible_devices") == observations.get("gpu_uuid")
          == completion.get("gpu_uuid") == device)
    check(completion.get("status") == "PASS" and completion.get("phase") == "STAGE4"
          and completion.get("gate") == "STAGE4_PROCESS"
          and observations.get("schema") == "assign.gpu-process-observations.v1"
          and observations.get("phase") == "STAGE4" and type(observations.get("returncode")) is int
          and observations["returncode"] == 0)
    check(trace.get("status") == "COMPLETED" and isinstance(trace.get("authorization_sha256"), str)
          and re.fullmatch(r"[0-9a-f]{64}",trace["authorization_sha256"])
          and trace["authorization_sha256"] == completion.get("authorization_sha256"))
    for key in ("run_id", "attempt_id"):
        check(isinstance(trace.get(key), str) and trace[key] == receipt.get(key) == observations.get(key)
              == witness.get(key) == completion.get(key))
    for key in ("pid", "process_start_ticks"):
        check(type(witness.get(key)) is int and witness[key] > 0 and witness[key] == trace.get(key) == observations.get(key))
    for key in ("package_sha256","specification_sha256","config_sha256","input_yaml_sha256","checkpoint_sha256","research_id"):
        check(trace.get(key) is not None and trace.get(key) == receipt.get(key))
    check(receipt.get("executed_seed") == receipt.get("requested_seed") == trace.get("executed_seed")
          == trace.get("requested_seed") == 17 and type(trace.get("executed_seed")) is int)
    check(trace.get("actual_command") == receipt.get("actual_command")
          and scientific_command(trace.get("actual_command")).get("--use_potentials") is True)
    check(isinstance(trace.get("outputs"),dict) and bool(receipt.get("output_hashes"))
          and set(receipt["output_hashes"].values()) <= set(trace["outputs"].values()))
    rows = observations.get("samples")
    check(isinstance(rows,list) and 0 < len(rows) <= 15000)
    times = []
    for row in rows:
        check(isinstance(row,list) and len(row)==4 and type(row[0]) in (int,float) and math.isfinite(row[0])
              and row[1] == device and row[2] == trace["pid"] and type(row[3]) is int and row[3] > 0)
        times.append(row[0])
    check(times == sorted(times))
    stages = trace.get("stages")
    check(isinstance(stages,list) and len(stages)==2 and all(isinstance(s,dict) for s in stages))
    previous_end = 0
    for s, kind in zip(stages, ("structure","affinity")):
        begin, end = s.get("started_unix"), s.get("finished_unix")
        check(s.get("stage") == kind and s.get("status") == "COMPLETED" and type(begin) in (int,float)
              and type(end) in (int,float) and previous_end <= begin < end and any(begin <= t <= end for t in times))
        previous_end = end
        steering, params = s.get("steering"), s.get("prediction")
        structure = kind == "structure"
        check(isinstance(steering,dict) and isinstance(params,dict) and steering.get("fk_steering") is structure
              and steering.get("physical_guidance_update") is structure and steering.get("contact_guidance_update") is structure
              and (not structure or steering.get("num_particles") == 3)
              and s.get("checkpoint_sha256") == receipt["checkpoint_sha256"].get(kind)
              and (params.get("recycling_steps"),params.get("sampling_steps"),params.get("diffusion_samples"))
              == ((3,200,1) if structure else (5,200,3)))
        if not structure:
            check(params.get("max_parallel_samples") == 1 and s.get("affinity_mw_correction") is False)
