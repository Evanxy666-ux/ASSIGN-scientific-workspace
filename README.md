# ASSIGN Scientific Workspace · Unified CPU workspace

**ASSIGN: Agent-aSsisted, Structure-Informed and reference-Guided computational screeNing of small molecules**

## Reviewer film · From structure to evidence

Follow six steps of a P2Y14R study in English. The structural sequences show [PDB 9J0I](https://www.rcsb.org/structure/9J0I) and [EMD-61055](https://www.ebi.ac.uk/emdb/EMD-61055), five computational repeats, and a mapped aromatic C–H to N edit. The bilayer and ligand approach illustrate orientation. They do not represent a simulation of binding.

[![View the ASSIGN films and soundtracks](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/download/v0.8.2-structure-grounded-english-reviewer-showcase/ASSIGN_v0.8.2_Poster_1080p.png)](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/tag/v0.8.2-structure-grounded-english-reviewer-showcase)

| Film | 1080p60 video | 48 kHz stereo master |
|---|---|---|
| Full workflow · 75 s | [MP4](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/download/v0.8.2-structure-grounded-english-reviewer-showcase/ASSIGN_v0.8.2_Showcase_Full_1080p60.mp4) | [M4A](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/download/v0.8.2-structure-grounded-english-reviewer-showcase/ASSIGN_v0.8.2_Showcase_Full_48k.m4a) |
| Concept film · 15 s | [MP4](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/download/v0.8.2-structure-grounded-english-reviewer-showcase/ASSIGN_v0.8.2_Intro_15s_1080p60.mp4) | [M4A](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/download/v0.8.2-structure-grounded-english-reviewer-showcase/ASSIGN_v0.8.2_Intro_15s_48k.m4a) |

The 75-second film opens with 15 seconds of music. British English narration follows. Switch to the instrumental track or select English or Chinese subtitles in your player. The web theater also offers bilingual captions.

[Instrumental · 48 kHz](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/download/v0.8.2-structure-grounded-english-reviewer-showcase/ASSIGN_v0.8.2_Showcase_BGM_48k.m4a) · [English captions](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/download/v0.8.2-structure-grounded-english-reviewer-showcase/ASSIGN_v0.8.2_Showcase_Subtitles_EN.vtt) · [Chinese captions](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/download/v0.8.2-structure-grounded-english-reviewer-showcase/ASSIGN_v0.8.2_Showcase_Subtitles_ZH.vtt)

[GitHub Release](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/tag/v0.8.2-structure-grounded-english-reviewer-showcase) · [showcase_manifest.json](https://github.com/Evanxy666-ux/ASSIGN-scientific-workspace/releases/download/v0.8.2-structure-grounded-english-reviewer-showcase/showcase_manifest.json)

Boltz-2 affinity estimates (Predicted IC50-like) and 3D binding poses are computational predictions. Nominated molecules are computational probes awaiting experimental validation. The target fishing example uses WORKFLOW_FIXTURE data and illustrates hypotheses for follow-up.

## Getting started

The unified development branch brings the original research navigation and the M1 scientific tools into a single-user, loopback research workspace for Windows. Use a dedicated PostgreSQL database and two Python environments. The Next.js client and FastAPI service run locally. [Installation](docs/M1_RUNTIME.md) · [中文](README_CN.md) · [Qualification](docs/CURRENT_STATUS.md)

Create a study and choose a target identifier. Upload a CSV, SMILES list or SDF, map the columns, set a strict Vina threshold and compare chemical identities and RDKit descriptors. Save a parent selection, reopen the research, inspect row exclusions and export frozen bilingual HTML, PDF, CSV or ZIP reports.

For a first run use `examples/screening_demo.csv`. At thresholds −5, −4.5 and −4.4, respectively, the three rows yield one, one and two qualifying identities. Two rows represent ethanol. Local manual and deterministic edits register the parent, changed atom and stereochemical checks. The examples are synthetic. Software-generated descriptors and pose contacts have computational provenance. Missing affinity is displayed separately from synthetic demonstration values.

An optional compatible PLIP environment can analyze an explicitly selected receptor and ligand in a supplied bound structure using the companion SDF. Saved ADMET results can be reviewed with provenance. An optional local CPU-only ADMET-AI 2.0.1 installation can predict 41 endpoints for a selected qualified identity. GPU submission, provider inference and import of external Boltz runs are outside M1. [Tool boundaries](docs/CAPABILITIES_MATRIX.md)

This public repository provides the source code for review. The original source freeze and historical scientific-method versions remain separately identifiable. [Source integrity](GITHUB_SNAPSHOT_MANIFEST.md) · [Software rights](LICENSE) · [Dependencies](THIRD_PARTY_NOTICES.md)

The Target Fishing page prepares a 3D query file from a selected identity. The researcher handles any external submission. Upload returned files locally to preserve their provenance and inspect target hypotheses. The activity view reads saved operations for the current study. [Workflow and installation boundaries](docs/UNIFIED_WORKSPACE.md)
