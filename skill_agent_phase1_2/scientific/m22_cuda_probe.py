"""Fixed synthetic CUDA check for Stage 3B.3B; invoke only through the authorized supervisor."""
import json
import os
import time
from pathlib import Path


def wait_for_observation(directory, label):
    """Keep the context alive until the separate observer attributes this specific step."""
    (directory / ("ready-" + label)).touch(exist_ok=False)
    deadline = float(os.environ["ASSIGN_PROBE_STEP_DEADLINE"])
    while not (directory / ("seen-" + label)).is_file():
        if time.monotonic() >= deadline:
            raise RuntimeError("DEVICE_WITNESS_MISSING")
        time.sleep(0.05)


def core(torch, device):
    """Small, deterministic inputs also usable on CPU during engineering review."""
    from boltz.model.potentials.potentials import get_potentials

    def sync():
        if device.type == "cuda":
            torch.cuda.synchronize(device)

    dense = {}
    for dtype in (torch.float32, torch.bfloat16):
        matrix = torch.arange(256, device=device).reshape(16, 16).to(dtype)
        actual = matrix @ torch.eye(16, dtype=dtype, device=device)
        sync()
        if not torch.equal(matrix, actual):
            raise ValueError("DENSE_RESULT_MISMATCH")
        dense[str(dtype)] = True
    x = torch.arange(8, dtype=torch.float32, device=device, requires_grad=True)
    x.square().sum().backward()
    sync()
    if not torch.equal(x.grad, 2 * x.detach()):
        raise ValueError("AUTOGRAD_RESULT_MISMATCH")
    yield "dense", dense

    args = {"fk_steering": True, "physical_guidance_update": True, "contact_guidance_update": True}
    methods = {type(p).__name__: p for p in get_potentials(args, boltz2=True)}
    points = torch.tensor([[1., 0., 0.], [0., 0., 0.], [0., 1., 0.], [0., 1., 1.]], device=device)
    mirrored = points.clone()
    mirrored[:, 2] *= -1
    xyz = torch.stack((points, mirrored, points))
    for name, prefix in (("ChiralAtomPotential", "chiral_atom"), ("StereoBondPotential", "stereo_bond")):
        features = {prefix + "_index": torch.arange(4, device=device).view(1, 4, 1),
                    prefix + "_orientations": torch.tensor([[True]], device=device)}
        method = methods[name]
        params = method.compute_parameters(0.5)
        energy = method.compute(xyz, features, params)
        gradient = method.compute_gradient(xyz, features, params)
        sync()
        # Compute a CPU reference using the same fixed fixture and pinned native version.
        cpu = {key: value.cpu() for key, value in features.items()}
        expected = method.compute(xyz.cpu(), cpu, params)
        grad_expected = method.compute_gradient(xyz.cpu(), cpu, params)
        if not (torch.isfinite(gradient).all() and torch.allclose(energy.cpu(), expected, atol=1e-5, rtol=1e-4)
                and torch.allclose(gradient.cpu(), grad_expected, atol=1e-5, rtol=1e-4)
                and gradient.abs().max().item() > 0):
            raise ValueError("NATIVE_POTENTIAL_MISMATCH")
        # Analytic, non-model expectation for this signed dihedral and its reflection.
        import math
        k = params["buffer"]
        target = [math.pi / 2 + k, 0.0, math.pi / 2 + k] if prefix == "chiral_atom" else [math.pi / 2 - k] * 3
        torch.testing.assert_close(energy.cpu(), torch.tensor(target), atol=1e-5, rtol=1e-4)
        yield prefix, {"energy": energy.tolist(), "reference": target, "gradient_max": gradient.abs().max().item()}

    weights = torch.softmax(torch.tensor([[0., 1., 2.]], device=device), dim=1)
    indices = torch.multinomial(weights, 3, replacement=True)
    sample = xyz[indices[0]]
    sync()
    if not (torch.allclose(weights.sum(1), torch.ones(1, device=device))
            and indices.shape == (1, 3) and indices.min() >= 0 and indices.max() < 3
            and sample.shape == (3, 4, 3)):
        raise ValueError("FK_RESAMPLING_INVALID")
    yield "fk", {"particle_count": 3, "shape": list(sample.shape)}


def main():
    # Refuse before importing torch; no local default or auto-selection of CUDA.
    if (os.environ.get("ASSIGN_STANDARD_SUPERVISOR_PID") != str(os.getppid())
            or os.environ.get("ASSIGN_APPROVED_GPU_PHASE") != "P2B"):
        raise SystemExit("SEPARATE_P2B_AUTHORIZATION_REQUIRED")
    directory = Path(os.environ["ASSIGN_PROBE_DIRECTORY"])
    import torch
    torch.cuda.init()
    if torch.cuda.device_count() != 1 or torch.cuda.get_device_capability(0) != (8, 9):
        raise ValueError("CUDA_MAPPING_OR_ARCHITECTURE_MISMATCH")
    wait_for_observation(directory, "init")
    report = {"name": torch.cuda.get_device_name(0), "capability": [8, 9],
              "torch": str(torch.__version__), "cuda_build": torch.version.cuda,
              "compiled_arches": torch.cuda.get_arch_list(), "steps": {}}
    for label, result in core(torch, torch.device("cuda:0")):
        wait_for_observation(directory, label)
        report["steps"][label] = result
    report["torch_peak_allocated"] = torch.cuda.max_memory_allocated()
    report["torch_peak_reserved"] = torch.cuda.max_memory_reserved()
    report["loaded_libraries"] = sorted({line.split()[-1] for line in Path("/proc/self/maps").read_text().splitlines()
        if "/" in line and any(lib in line.split()[-1].split("/")[-1] for lib in ("libcuda", "libcublas", "libtorch_cuda"))})
    with (directory / "probe-result.json").open("x") as out:
        json.dump(report, out, allow_nan=False)


if __name__ == "__main__":
    main()
