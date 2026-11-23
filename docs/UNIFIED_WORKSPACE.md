# Unified research workspace

The review branch is based on M1 commit `1e679cccff4589f7c316eb4a1a9086fdf8026af9`. The source freeze is `c6a993922a54e5637a61f017950aa2239e964243`. Development, database, artifacts, exports and QA use a separately provisioned workspace. Roll back a development instance by directing its launcher to a previously validated build paired with its database and artifact store. Preserve new work with a logical backup and a verified copy of the store before changing versions.

| User action | Data contract | Qualification |
|---|---|---|
| Create or reopen a research | Study ID, research management and local session | Same-name studies keep distinct identities |
| Import and screen molecules | Original bytes, screening version, source rows, canonical chemical identities | Strict Vina comparison and pinned RDKit |
| Compare and select parents | Selection tied to study, version and identity | Selection is a research decision |
| Inspect pose interactions | Structure and ligand file, pose, atom mapping, canonical coverage, XML | Optional local PLIP. Comparison requires compatible evidence |
| Apply a deterministic edit | Parent, site, child identity, edit and stereo checks | New structure has independent provenance |
| Run CPU ADMET | Identity, model version, endpoint units, raw outputs and weights | Model predictions have individual endpoint qualifiers |
| Prepare a target-fishing query | Study, screening version, selected chemical identity, 3D SDF and manifest hash | File exchange with the researcher |
| Register a return | Original bytes, query identifiers, source rank and binding state | An attributed return supports a target hypothesis |
| Review activity | Bounded, study-specific projection of committed records | No inference of running jobs from saved receipts |
| Download a report | Frozen version and localized artifact hashes | Synthetic, imported and computed evidence retain their origins |

## Runtime boundaries

The Web package uses a loopback API. PostgreSQL is the sole authoritative workflow store. The CPU factory registers only local study operations. Existing Worker and SSH contracts remain available as source for future backend development. No GPU, external model, remote sequence query or target-fishing website submission is part of this instance. M2 would import external result packages through immutable study-scoped evidence. M3 would require qualified execution, authorization, reconciliation and independent tests before exposing any launch action.

On the development host, source, environments, PostgreSQL data, packages, QA profiles and new artifacts belong under the dedicated workspace. System Chrome, Python, Node and PostgreSQL executables may remain installed outside it. Operator-provided optional science environments are recorded separately. Do not copy an active PostgreSQL data directory or join an existing study database. For installation and port selection use [Windows setup](M1_RUNTIME.md).
