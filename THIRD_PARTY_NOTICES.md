# Third-party software, models and data

The dependency inventories identify the versions referenced by the supplied locks. A lock entry records a package a user may install. This candidate distributes first-party integration source and configuration examples. Libraries, model weights, scientific databases, licensed website downloads and GPU environments must be acquired separately. Retain the notices shipped with every distribution you install or subsequently redistribute.

| Component | Role and acquisition | License scope |
|---|---|---|
| Boltz-2 | External structure and affinity engine. Install the chosen release and obtain the exact checkpoints and chemical assets independently. | Upstream applies MIT to its code and released weights. The upstream statement does not establish rights to private inputs, original research outputs, or independently sourced chemical or MSA databases. [Upstream](https://github.com/jwohlwend/boltz) |
| DrugCLIP | Manual website screening and Target Fishing handoff. The receiving researcher supplies their own authorized exports. | The Drug-The-Whole-Genome project separates Apache-2.0 implementation, MIT Uni-Mol portions, CC BY 4.0 database, and CC BY-NC 4.0 weights **and outputs**. Verify the actual service/version and permitted downstream use of each website file. [Upstream licensing](https://github.com/THU-ATOM/Drug-The-Whole-Genome#license) |
| SynCraft-Core | Optional external editing tool, with separate provider access if configured. | MIT for the upstream code. Retain the upstream notice if copying code. Its license does not convey a provider account, hosted model access, or third-party data rights. [License](https://github.com/catalystforyou/SynCraft-Core/blob/main/LICENSE) |
| ADMET-AI | Optional model inference. Obtain the matching model and dependencies independently. | MIT for upstream implementation. Verify the exact checkpoint, Chemprop version, training-data licenses and output restrictions independently before any redistribution. [Upstream](https://github.com/swansonk14/admet_ai) |
| PLIP and Open Babel | Contact analysis runs in a separately configured Python environment. The scientific worker imports PLIP Python modules and Open Babel bindings and adapts ligand graph handling for the run. | PLIP declares GPL-2.0-only. Open Babel has GPL terms with component exceptions. This integration requires review of the exact combination and distribution method before licensing or distributing a linked worker, modified dependency, executable or container. [PLIP metadata](https://github.com/pharmai/plip/blob/master/pyproject.toml) · [Open Babel licensing](https://github.com/openbabel/openbabel/blob/master/COPYING) |
| RDKit, NumPy, Pillow and lxml | Chemistry, array processing, depiction and XML support. | RDKit and NumPy have BSD-family notices and third-party components. Pillow has MIT-CMU/HPND-derived notices. lxml uses BSD-family notices with separate libxml2/libxslt licensing in binary wheels. Inspect wheel notices when shipping binaries. [RDKit](https://github.com/rdkit/rdkit/blob/master/license.txt) · [NumPy](https://github.com/numpy/numpy/blob/main/LICENSE.txt) · [Pillow](https://github.com/python-pillow/Pillow/blob/main/LICENSE) · [lxml](https://lxml.de/FAQ.html#what-is-the-license) |
| Mol*, Next.js, React, TypeScript | Interactive structure visualization and web client. | Mol*, Next.js and React use MIT, TypeScript uses Apache-2.0. Preserve the licenses of transitive JS packages, optional native packages and platform binaries if bundling a distribution. [Mol*](https://github.com/molstar/molstar/blob/master/LICENSE) · [Next.js](https://github.com/vercel/next.js/blob/canary/license.md) · [React](https://github.com/facebook/react/blob/main/LICENSE) · [TypeScript](https://github.com/microsoft/TypeScript/blob/main/LICENSE.txt) |
| PostgreSQL, Psycopg, FastAPI | Database server, client and local API. | PostgreSQL License for the server. The locked Psycopg client and binary distributions declare LGPL-3.0-only. Check libpq and other bundled native notices before redistributing wheels. FastAPI uses MIT. Connection configuration and database content have separate rights and access controls. [PostgreSQL](https://www.postgresql.org/about/licence/) · [Psycopg](https://www.psycopg.org/psycopg3/docs/) · [FastAPI](https://github.com/fastapi/fastapi/blob/master/LICENSE) |
| PyTorch, CUDA and runtime | External GPU capability. Use a compatible, independently configured installation. | PyTorch includes BSD-family and third-party notices. NVIDIA runtime components have separate distribution terms. The cloud account, hardware, SSH identity and paid resources belong to the deployer. [PyTorch license](https://github.com/pytorch/pytorch/blob/main/LICENSE) · [NVIDIA CUDA terms](https://docs.nvidia.com/cuda/eula/index.html) |
| Structure, annotation and reference providers | When enabled, record upstream accession, revision, dataset/entry-specific rights and citation. | UniProt uses CC BY 4.0; Reactome database data use CC0, with separate software and illustration provisions. GO and ChEMBL have distinct database terms. RCSB distinguishes archive data from other content. PubChem provider-specific notices apply; Europe PMC/PMC article rights vary by article. Keep fetched records out of the public example unless individually cleared. [UniProt](https://www.uniprot.org/help/license) · [Reactome](https://reactome.org/license) · [GO](https://geneontology.org/docs/go-citation-policy/) · [ChEMBL](https://chembl.gitbook.io/chembl-interface-documentation/about) · [RCSB](https://www.rcsb.org/pages/policies) · [PubChem](https://pubchem.ncbi.nlm.nih.gov/docs/copyright) · [Europe PMC](https://europepmc.org/Copyright) |

**Scope of the software citation.** Confirm the actual software authors, rights holder and corresponding release before citing an ASSIGN code release. The software author list may differ from the manuscript author list. The source license does not license manuscripts, clinical records, private structures, service credentials, model weights, research evidence or upstream databases.

## Mol* 5.13.1

Bundled viewer for local rendering of structural data. Package integrity: `sha512-iExD98bJN2P4JK6+pVMwdJlPePldBH8oNT0pZhs8ucxOp086NU2b/gThKwYMC3SWkdmv++a1g4fGwKfu4Glx1w==`.

The MIT License

    Copyright (c) 2017 - now, Mol* contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
