# Local PLIP contacts on a supplied complex

The CPU contacts tool analyzes one supplied protein chain and one supplied noncovalent ligand pose. A result records an executed contact analysis, the user-supplied coordinate source and chemical identity. The tool produces no affinity prediction. Configure the scientific interpreter separately from the web/API environment.

## Scientific runtime

The tested profile was Windows hosting an existing Ubuntu WSL installation with Python 3.12.15, PLIP 3.0.0, Open Babel 3.1.1 (binding reports 3.1.0), RDKit 2024.09.6, gemmi 0.7.1 and lxml 6.0.2. Obtain dependencies under their upstream terms. This test used an installed environment. Installation from a new environment is a separate qualification.

- For WSL set `ASSIGN_PLIP_WSL_DISTRO` to the installed distribution and `ASSIGN_PLIP_WSL_PYTHON` to its absolute scientific Python executable. The source and run directories must be on a local drive mounted under `/mnt`. The subprocess uses WSL's normal mount mappings and GNU timeout.
- For a native environment set `ASSIGN_PLIP_PYTHON` to an absolute interpreter with these dependencies. This transport requires separate local validation.
- The application chooses the executable at startup from administrator configuration. A research request supplies molecular data only. Missing configuration returns `PLIP_RUNTIME_NOT_CONFIGURED`.

## Inputs and coverage

Provide a single-model PDB or mmCIF complex, one 3D SDF record in the same coordinate frame, the isomeric SMILES, explicit receptor and ligand chain identifiers, ligand residue name and integer author residue number, and a canonical sequence with the one-based start of the represented continuous chain. The canonical sequence is caller-supplied. Its match with the observed residues is checked and its hash is recorded. This path does not fetch or authenticate an accession.

Each ligand heavy atom must have a unique element/position correspondence within 0.02 Å. The SDF supplies bond order and formal charge. The tool checks isomeric identity against the submitted SMILES and recomputes stereochemistry from the bound coordinates. A topology-only 2D SDF requires a separate qualified mapping method. The current analyzer rejects it.

For the receptor the tool requires backbone continuity, full ordinary heavy-atom sets for each standard amino acid, unambiguous occupancy and exact amino-acid mapping to the supplied sequence. Modified residues, ambiguous alternates, selected ligands with reported covalent links, unresolved internal receptor gaps and incomplete side chains require a different validated preparation. The normalized PDB export uses three decimal places in Å. Its hash and source residue identifiers are retained. Other chains, waters and cofactors lie outside this method's evidence scope.

## Verification and output

Use the synthetic example in [examples/cpu_plip](../examples/cpu_plip/README.md). Values for the selectors are in `selection.json`, with PDB and mmCIF forms of the same controlled example. Verify the result's XML and JSON downloads against their SHA-256. Two interaction events can refer to the same residue.

Python callers use `scientific.m1_plip.analyze(payload, directory)` with an empty, server-owned working directory. `report.xml` is the raw PLIP output. `plip-evidence.json` records the original and analyzed input hashes, tool versions and fingerprints, atom mapping, residue mapping, contact coverage and actual contact rows. `parse_xml(raw, mapping)` independently decodes a normalized A/B export. That operation returns `execution_verified=false`. `compare(left, right)` expects verified execution receipts, consistent target sequence, method, tool versions and fingerprints. It computes residue Jaccard over the common mapped coverage; an empty union yields null.

With a configured runtime, run `python -m pytest skill_agent_phase1_2/tests/scientific/test_m1_local_plip.py`. Without PLIP the capability-negative tests are available; skipped live-tool tests do not establish PLIP execution.
