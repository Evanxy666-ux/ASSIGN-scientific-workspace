# M1 capability and evidence

| Capability | Implementation | Evidence or limit |
|---|---|---|
| Local workspace | Next.js, FastAPI, dedicated PostgreSQL | Windows development host, migration and restore, ordinary Chrome |
| CSV / SMILES / SDF | Content-addressed source, strict threshold, rows and immutable screen versions | CCO/OCC alias; equality excluded; invalid and unresolved stereo recorded separately |
| Identity and descriptors | Separate pinned RDKit interpreter | REAL_COMPUTED. Formula, MW and cLogP describe the represented molecule |
| Parent choice and edits | Manual choice; three scoped local editing rules with explicit site, mapping and stereo QC | New chemical identity and provenance; no affinity evaluation or LLM suggestion |
| Pose contacts | Optional local PLIP/Open Babel/Gemmi/RDKit | Uploaded matched PDB/mmCIF and ligand SDF, selected chain/ligand, canonical coverage, XML hash. Jaccard restricted to compatible coverage and runtime |
| ADMET result reading | Model-specific JSON with endpoint/unit checks and source hash | REPLAYED or SIMULATED; separate optional CPU ADMET-AI 2.0.1 inference produces REAL_COMPUTED, 41 model endpoints with units, ranges and weight digests |
| Target fishing | Local query SDF, query manifest, returned CSV and identity checks | Manual website handoff. Target suggestions are hypotheses. |
| Reports | Frozen research data and per-artifact hashes, Chinese and English | HTML, CSV, PDF, ZIP; valid CJK font required for Chinese PDF |
| M2 external prediction import | Deferred | No acceptance claim |
| M3 or paid AI | Execution routes absent from M1 | No backend or API key required |

The capability page shows configuration probes. Each successful scientific operation has separate input and output evidence. Supplied pose contacts, predicted affinity and experimental binding are separate evidence types.
