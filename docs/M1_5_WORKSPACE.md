# Scientific workspace for local CPU research

Create a study under **Study management**, enter its name and target accession, then open **Candidate screening**. Upload CSV, SMILES or SDF using **Save original file**. For CSV, check the mapped fields and enter a strict Vina threshold. Each saved screening records its input and unique chemical identities. Choose a saved input and screening version when reviewing a result.

Use **Parent prioritization** to save a molecule and rationale. **SynCraft editing** displays deterministic changes and the mapped parent and child. Local ADMET estimates belong to the molecule and model identified in the receipt. The optional PLIP environment analyzes a matched complex and ligand file; the structure view records the pose, numbering and comparable coverage. Missing measurements remain unavailable.

Use **Scientific evidence** to find the sources and **Research reports** to save a report snapshot. The download control checks the returned bytes against the recorded digest. Study-level structure analyses have a different scope from a screening version. Query preparation and a returned Target Fishing file record a manual handoff. They do not attest that an external website executed the original query.

The local interface works with configured CPU tools. External Boltz result import and GPU submission remain future interfaces. A local installation can enable a separately verified historical replay for a specific demonstration study. Private research files and weights are supplied locally under their respective permissions.

The repository includes a browser journey in `scripts/test_cpu_journey.py` and a navigation regression in `scripts/test_unified_navigation.py`. Run these only on a disposable development instance with its own database and artifact directory. Publication screenshots and deployment recovery receipts are instance artifacts, maintained separately from this source tree.
