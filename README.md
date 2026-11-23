# ASSIGN Scientific Workspace · Unified CPU workspace

The unified development branch brings the original research navigation and the M1 scientific tools into a single-user, loopback research workspace for Windows. Use a dedicated PostgreSQL database and two Python environments. The Next.js client and FastAPI service run locally. [Installation](docs/M1_RUNTIME.md) · [中文](README_CN.md) · [Qualification](docs/CURRENT_STATUS.md)

Create a study and choose a target identifier. Upload a CSV, SMILES list or SDF, map the columns, set a strict Vina threshold and compare chemical identities and RDKit descriptors. Save a parent selection, reopen the research, inspect row exclusions and export frozen bilingual HTML, PDF, CSV or ZIP reports.

For a first run use `examples/screening_demo.csv`. At thresholds −5, −4.5 and −4.4, respectively, the three rows yield one, one and two qualifying identities. Two rows represent ethanol. Local manual and deterministic edits register the parent, changed atom and stereochemical checks. The examples are synthetic. Software-generated descriptors and pose contacts have computational provenance. Missing affinity is displayed separately from synthetic demonstration values.

An optional compatible PLIP environment can analyze an explicitly selected receptor and ligand in a supplied bound structure using the companion SDF. Saved ADMET results can be reviewed with provenance. An optional local CPU-only ADMET-AI 2.0.1 installation can predict 41 endpoints for a selected qualified identity. GPU submission, provider inference and import of external Boltz runs are outside M1. [Tool boundaries](docs/CAPABILITIES_MATRIX.md)

This private development branch is offered for review. The original source freeze and historical scientific-method versions remain separately identifiable. [Source integrity](GITHUB_SNAPSHOT_MANIFEST.md) · [Software rights](LICENSE) · [Dependencies](THIRD_PARTY_NOTICES.md)

The Target Fishing page prepares a 3D query file from a selected identity. The researcher handles any external submission. Upload returned files locally to preserve their provenance and inspect target hypotheses. The activity view reads saved operations for the current study. [Workflow and installation boundaries](docs/UNIFIED_WORKSPACE.md)
