> Historical upstream documentation. This partial source archive is not a runnable release. See the repository README and docs/CURRENT_STATUS.md.

# Run a study

Install the Windows preview, give it an independent PostgreSQL database, migrate it and start the API and web processes. Configure an RDKit interpreter for chemical identity checks. On the Research and Task Center, open an existing study or create your own. Upload your screening CSV and specify its target and Vina threshold. A value exactly equal to the threshold is excluded. Confirm which qualified molecules are in scope. Start with one molecule when testing your installation.

The study retains the input file, chemical identity, stereo exceptions, filter version and selection. The task center shows the preparation receipts, the current scientific decision, resource status and seed progress. The inference request requires a frozen construct, an explicit validated MSA, a qualified model and explicit authorization. An operator using an external alignment service must configure and authorize the destination and the exact sequence scope. Keep provider credentials server-side. Refreshing the page or receiving signatures grants no permission to create an extra launch.

For a qualified research batch, confirm the launch once. The Worker executes seeds 17, 29 and 43 through its original adapter. After an ambiguous transport outcome, reconcile the original job before releasing its budget. After assembly, download the pinned CSV, HTML, PDF and evidence ZIP. Each seed's **predicted IC50-like (nM)** and **predicted binder probability** have distinct units and model outputs. A missing historical probability remains unavailable. The evidence records the seed, selected model sample and original model-output checksum. Interpret contacts and comparisons in the context of their qualified target, construct and protocol.

## Bring your own compute

Windows and Linux operators supply an independent PostgreSQL database, artifact storage, GPU runtime, model weights and MSA provider. The supported adapter uses the configured trusted SSH endpoint. A local Linux GPU topology uses the same registered Linux adapter and must pass deployment acceptance. Check [external compute](COMPUTE.md) for configuration and scientific approvals. Check the exact D2 component bundle using Python on the operator's computer:

```sh
python skill_agent_phase1_2/scripts/check_d2_components.py /absolute/path/to/operator-d2-bundle
```

The command reads twelve SHA-pinned files, including both launchers, the D2 evidence writer and the two QC sources. A mismatch or missing file returns a nonzero exit code. The exact sources must be legally available from the project's rights holder. Boltz and its model weights alone cannot satisfy this dependency. A successful hash check verifies component bytes. Physical acceptance additionally requires registered compute, a licensed environment, frozen scientific inputs, and an authorized real run on the operator's GPU.

Set the deployment manifest's `host_alias` to the operator's registered SSH alias. Use the operating system's OpenSSH config or set the absolute `ASSIGN_SSH_CONFIG` and `ASSIGN_SSH_CONFIG_SHA256` together. The config and private keys remain in the operator's protected account. Only trust configurations and included files maintained by that operator. The release uses `ssh` on Linux and `ssh.exe` on Windows, with non-interactive authentication and strict host-key validation. Keep the D2 package together under the installation root. Point the instance manifest's relative `source.assets_manifest` at its `01_source_baseline/EXPECTED_PRODUCTION_ASSETS.json`. The registry verifies exact source hashes; the QC reader locates `07_qc` relative to that manifest.

## Reviewer workflow

From a fresh checkout, verify the manifest, install the pinned dependencies, import the public CPU example and inspect the results. Use a fresh test database for API and Worker tests. Label synthetic transport outputs **SIMULATED**, previously computed examples **REPLAYED** and a new physical prediction **REAL COMPUTED**. No additional resource or publication approval is implied by access to the source. The exported archive excludes private historical fixtures and physical credentials.

Use `examples/screening_demo.csv` to exercise column mapping, the strict threshold and duplicate structure handling. The scores in this file are synthetic. Run `python examples/reviewer_demo.py reviewer-results` in the installed application environment for bilingual HTML/PDF, CSV, the synthetic source JSON and a SHA256 manifest. Every example molecule, target, file and report is labeled SIMULATED. See [explicit MSA configuration](../skill_agent_phase1_2/EXPLICIT_MSA_SETUP.md) for the transfer and provider requirements of a real deployment.


After the scientific scope is reviewed, the preflight prepares a local CPU ligand
conformer for each selected, registered molecule with pending prediction work.
Open the task center to inspect qualification or select between multiple
qualified coordinate sources. A generated conformer records its chemical
identity, stereochemistry checks and source receipt. It describes the ligand
input used in prediction and does not establish a bound pose. The GPU starts
only after the approved batch is explicitly launched.
