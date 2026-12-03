# Compute backends

* LOCAL_CPU: M1 development branch runs local Research / RDKit, optional PLIP and optional CPU ADMET using separate environments. See M1_RUNTIME.md for the lab configuration and CURRENT_STATUS.md for acceptance.
* REMOTE_SSH_GPU: existing original Worker and Boltz adapter interfaces cover discovery, preflight, submission, status, cancellation, reconciliation, collection and verification. Historical Linux RTX 4090 / Boltz-2 2.2.1 / Torch 2.10.0+cu128 execution is upstream evidence. A new laboratory deployment has not been accepted. Some instance-specific validation branches in this freeze are intentionally unavailable.
* LOCAL_GPU: a native local transport is not implemented. Same-host Linux SSH is a potential topology, not a validated portable release. WSL2 and other transports are unverified.

An operator supplies their own pinned SSH host configuration, compatible code and weight inventory, project and job storage, explicit validated MSA, device eligibility and resource budget. The 12 external D2 component files are withheld. A stock model installation is insufficient to reproduce a historical research contract. Mandatory host identity, authorization, task identity, limits and artifact verification belong to deployment qualification. Never submit an uncertain task again without reconciliation. This snapshot provides no default GPU permission.
