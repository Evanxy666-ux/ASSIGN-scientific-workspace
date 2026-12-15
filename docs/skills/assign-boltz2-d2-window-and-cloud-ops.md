---
name: assign-boltz2-d2-window-and-cloud-ops
description: Use when preparing protein constructs or domain windows, freezing ColabFold MSAs, preflighting ligand stereochemistry, dispatching multi-seed Boltz-2 or Protocol D2 cloud GPU jobs, or screening batch SynCraft derivatives in ASSIGN or structural biology pipelines.
---

# ASSIGN Boltz-2 / Protocol D2 Construct Windowing & Cloud Ops Playbook

## Overview

Battle-tested scientific and operational guardrails distilled from ROR1 (`07_construct_revision_20261026`), `MSA_ROOT_CAUSE_AND_BOUNDARIES`, and `SciAdv_Revision_20261214` (865-job Dual-RTX-4090 `Full D2` production campaign). Apply these rules before cutting protein constructs, freezing MSAs, validating ligands, or launching multi-seed cloud Boltz-2 / SynCraft campaigns.

## 1. Construct & Domain-Window Cutting Decision Tree

| Protein Profile | Rule | Canonical Example |
| :--- | :--- | :--- |
| `<= 450 aa` single-domain or 7TM GPCR | Use **`FULL_LENGTH_JUSTIFIED`** (`1..N`) so transmembrane helices and extracellular pocket loops are never severed. | `P2Y14R` (`Q15391`, `338 aa`, `1–338`) |
| `> 450–500 aa` multi-domain RTK / kinase / large off-target (`> 768 aa` high-VRAM risk) | Slice a **single contiguous canonical interval** (`200–750 aa`) covering the UniProt functional/catalytic domain + experimental PDB span + `15–25 aa` terminal folding buffer. | `ROR1` (`Q01973`, `937 aa` -> PKD `473–746` or crystal span `453–752`); `EPHA2` (`P29317`, `976 aa` -> kinase domain) |
| Reference crystal with fusion tags (e.g., T4 lysozyme, BRIL) | Filter residues strictly to `1 <= resseq + offset <= len(canonical_seq)` and exclude fusion partners before computing `4.0 Å` contacts or Cα alignment. | GPCR crystal complexes (`2RH1`, `9J0B`, `9J0I`) |

### Hard Prohibitions (Never Violate)
- **No non-contiguous splicing**: Never concatenate disconnected loops or domains into a synthetic sequence.
- **No arbitrary 50–80 aa fragments**: Every window must correspond to an autonomously foldable structural domain (`>= 120–200 aa`).
- **No cross-window SAR attribution**: Parent vs. derivative predicted IC50 comparisons MUST lock identical `(construct_id, sequence_sha256, frozen_msa_sha256)`. Different construct lengths are never directly comparable.
- **Off-target construct scope**: Off-target D2 selectivity checks bind `target_accession` to the off-target `construct["accession"]` rather than forcing the study's primary target accession.

## 2. ColabFold MSA Freezing Invariants

1. **Transient `404` Download Retry**: When a ColabFold ticket transitions to `status == "COMPLETE"`, retry `GET https://api.colabfold.com/result/download/{tid}` up to **6 times** with `2–3 s` backoff on HTTP `404` (CDN propagation lag) instead of discarding the completed ticket and re-POSTing.
2. **Boltz `key,sequence` CSV Format**:
   - Header strictly `key,sequence`; rows formatted `-1,<seq>` with strict **POSIX LF (`\n`)** line endings (zero `\r\n`).
   - Row 0 MUST equal the exact target query sequence.
   - **Preserve A3M lowercase insertion letters intact**: every aligned row must satisfy `sum(1 for c in row if not c.islower()) == len(query_seq)`.
3. **Explicit `8192` Sequence Cap**: Pin `max_msa_seqs = 8192` identically in both reference preprocessing and prediction runtime (avoiding `16384 vs 8192` deletion-array comparison drift).
4. **No Silent Remote Re-generation**: Lock `raw_msa_sha256` before GPU execution and block implicit remote MSA fetches during multi-seed prediction runs.

## 3. Ligand Stereochemistry & Cloud `schema.standardize` Preflight

1. **Labile Pseudo-Stereo Normalization (`normalize_stereo`)**: Strip labile tetrahedral tags on `P(=O)(O)` (phosphonate/phosphate with `=O/=S` and terminal `-OH`/`-O-`) and protonated `[NH+]` centers while preserving true quaternary nitrogen, sulfoximines, and all registered `R/S` and `E/Z` stereocenters. Assert `InChIKey` invariance before and after normalization.
2. **Unspecified Chiral Centers -> 2D Identity SDF**: If a ligand carries unspecified stereocenters, serialize a **2D identity SDF** rather than embedding an arbitrary 3D conformer that silently fabricates unregistered `R/S` assignments on readback.
3. **Boltz Cloud Standardization Idempotence**: Preflight ligand SMILES through `boltz.data.parse.schema.standardize` (or equivalent tautomer/protonation check) before queuing batches. When `schema.standardize` normalizes tautomer bond orders or formal charges relative to a raw crystal reference `ligand_molblock`, use bond-order/charge-agnostic heavy-atom graph isomorphism (`makeBondsGeneric=True` matching atomic number and heavy-atom degree) to verify crystal RMSD and `4.0 Å` contact self-alignment.

## 4. Cloud Dual-GPU `Full D2` Execution & Fault Isolation

1. **Mandatory `Full D2` (Never Bare Physical Guidance)**: Running `--affinity_use_physical_guidance` without the D2 atom-remapping overlay (`GUIDANCE_ONLY_D`) triggers frequent `UNMAPPED_INDEX_ERROR` CUDA index asserts (113/342 failures in `SciAdv_Revision`). Always run **`Full D2`** (`--use_potentials --affinity_use_physical_guidance --affinity_mw_correction` + `featurizer_d2_hook` + `affinity_atom_remap` + `d2_remap_provenance_observer`) after SHA-256 verifying all 9 `02_protocol_d_overlay/*.py` files against the installed `boltz==2.2.1` package hashes.
2. **1 Job = 1 Fresh Subprocess**: Execute every single Boltz-2 prediction in an isolated child Python process so a CUDA/numerical error in one job can never poison GPU context state for subsequent jobs.
3. **Dual-GPU Atomic Scheduling & Cross-GPU Retry**: On multi-GPU hosts (`2 × RTX 4090`), assign workers to dedicated `CUDA_VISIBLE_DEVICES` slots via atomic lockfiles validated by `(PID, /proc/<pid>/stat start_time, /proc/sys/kernel/random/boot_id)`. If a job hits a transient numerical-library init error, automatically retry once on the alternate GPU slot (`1 - gpu_idx`) using identical frozen inputs and seed.
4. **Never Coerce Failures to Zero**: Missing, crashed, or `UNMAPPED_INDEX_ERROR` outputs remain explicit non-predictions and are never treated as zero IC50 or non-binding.

## 5. Multi-Seed Consensus, SynCraft Funnel & Scientific Boundaries

- **Seed Policy**:
  - Primary on-target evaluation: **`5 seeds (17, 29, 43, 53, 71)`** -> report **median `Predicted IC50-like (nM)`**, IQR (`Q25–Q75`), `>= 3/5` majority contact consensus, and stereo retention count (`e.g. 5/5`).
  - Off-target window panels: **`3 seeds (17, 29, 43)`** -> report median `Predicted IC50-like (nM)` and `>= 2/3` majority consensus.
- **SynCraft Multi-Strategy Funnel**: Launch `30–50` candidates across `Anchor-Informed k=2`, `Anchor-Informed k=5`, `Exploratory`, and `Round-2 Simplification` arms -> run local RDKit chemical/stereo/3D QC + full local ADMET across all unique valid products -> shortlist Top `6–10` qualified derivatives for Cloud `5-Seed Full D2` on the exact parent construct & frozen MSA.
- **Scientific Wording**:
  - Boltz-2 outputs are strictly **predicted IC50 / predicted IC50-like** values (never experimentally measured IC50s).
  - Target Fishing hits are **exploratory target hypotheses only**; absence of the primary target from Top-100 proteome pockets is **not** evidence of non-binding.
  - Final selections are **nominated computational/mechanistic probes pending experimental validation** (never validated inhibitors or drugs).

See [references/window-and-cloud-pitfalls.md](./references/window-and-cloud-pitfalls.md) for exact failure codes, diagnostic checks, and deterministic remediations.
