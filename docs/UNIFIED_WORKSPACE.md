# Unified research workspace

## Research interaction standard

Avoid unnecessary auxiliary labels and explanations.
Let the layout explain itself.

避免不必要的辅助标签与说明。
让布局本身发挥解释作用。

Show the current scientific result and primary action first. Group related structures, measures and actions. Use alignment, space and typography to establish hierarchy. Keep repeated labels, decorative badges, raw JSON and internal IDs out of the main view. Open technical receipts through progressive disclosure. Use consistent interaction patterns across tools, persistent research context and stable links to minimize repeated input.

For scientific review preserve units, provenance, prediction versus experiment, method and applicability, observable coverage and accessible control names. Distinguish unavailable data, computation failure, historical replay and measured zero. Follow [root development instructions](../AGENTS.md).

Independent frontend review begins at the ordinary homepage. Record clicks and repeated selections, verify the selected molecule and exported evidence, use keyboard and mobile navigation, and check browser history, multiple tabs, refresh and reopening. Examine the initial viewport and remove duplicated explanatory copy while retaining scientific qualifications. No character-count threshold applies.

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

## UI recovery and dependencies

The single application entry is `skill_agent_phase1_2/web/app/layout.tsx`. Each public page delegates to the research navigation and uses the CPU session client. The original Web root supplies the research shell style and icons. The M1 scientific components moved from `web/cpu/app` to `web/components/local-science`. For file-level source tracking use `git diff --name-status --find-renames 1e679cc..eafa08a -- skill_agent_phase1_2/web`.

| Page | Data source or supported action |
|---|---|
| Home, Research, Workflow | Local studies, raw input, immutable screening versions, currently selected research |
| Candidates, Nominations | Strict filtering, canonical identity, parent selection and its rationale |
| Constructs, Interactions | Supplied structures, local pose evidence and canonical contacts. Automatic construct generation belongs to a different execution profile |
| ADMET, SynCraft | Optional CPU model, reviewed input evidence, deterministic local edits |
| Target Fishing | Research-scoped handoff export, source retrieval and attribution of returned files |
| Reports, Evidence | Saved scientific outputs and frozen, localized downloads |
| Tasks, History | Committed local operation receipts and explicit failure records |
| Literature, Approvals, Replay, System | Local evidence and capability boundaries. A visible page grants no external execution permission |
| Historical candidate and run deep links | Identify the historical context and offer a route back to local research |

The cloud bootstrap and archived API factory are outside the running import graph. Approval and budget tables have no write grants for the CPU application role. The original Worker, SSH transport and Boltz interfaces require a separately qualified runtime. Capability probes report installed tools. A successful scientific receipt requires an actual analysis. The original instance, method version and research outputs are preserved independently.

## Reproduce the integration checks

1. Verify the committed payload using `python -B scripts/verify_release.py --tracked`.
2. Install the platform and chemistry locks, migrate an empty database and grant the runtime role using the Windows setup guide.
3. Start the built Web application and API. Use the ordinary local entry in both languages. Run the independent Chrome journey on a dedicated instance using the public instructions.
4. Inspect the downloaded ZIP manifest, screening version, reported identity and source hashes. For a target-fishing handoff, compare the SDF, manifest and imported file to their original digests. Document any missing external query evidence.

Validate the product through real Chrome user interactions, not merely through direct API calls, scripts, or database inspection.

通过真实Chrome用户交互验收产品，而不是仅通过API、科研脚本或数据库检查。

A successful backend execution does not constitute a successful user-facing workflow.

后台执行成功不等于用户端科研工作流成功。

## Browser and independent release review
Start at the regular homepage in visible Chrome. Record inputs, controls, repeated selections, actual tasks, source receipts, download hashes, refresh and reopening. Builders provide technical tests separately. An independent reviewer verifies the user journey on a restored candidate and on the released application using separate science caches. Retain honest scientific outcomes for every source, method and environment.

Scientific comparison figures in the workspace, downloaded graphics and research reports must identify the same immutable result, molecule order, display precision, units and rendering specification. Show exact identity, unresolved stereochemistry and a confirmed mismatch as distinct outcomes.

### Structure and reference workflows

Structure and construct owns imports, instances and source evidence. Structure contacts owns per-pose analyses and paired comparisons. Carry the study, screening version, pose, method and threshold across their links. Keep the last successful result for the selected analyses while retrying. Bind failure, residue highlighting and downloads to that same selection. The study reference library defaults to the active objective version; original assay records remain traceable across objectives.
