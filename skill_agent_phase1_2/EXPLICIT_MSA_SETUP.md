> Historical upstream documentation. This partial source archive is not a runnable release. See the repository README and docs/CURRENT_STATUS.md.

# Explicit MSA preparation

The research Worker checks exact alignments after a construct decision. Prediction consumes registered CSV and processed NPZ artifacts under the existing frozen D2 protocol. The separate preparation task can use an existing installation of Boltz 2.2.1. It does not load a model or reserve a GPU.

## Exact local cache

Set `ASSIGN_MSA_CATALOG` to an absolute, administrator-controlled JSON file and `ASSIGN_MSA_CATALOG_SHA256` to its file hash. Use schema `ExplicitMsaCatalog.v1` with an `entries` list. Each entry contains `scope`, `method`, `version`, `source`, `usage_basis`, and `files`. The scope binds the study UUID, accession, query sequence SHA256, construct SHA256, mapping SHA256, Boltz CSV parser SHA256 and parser cap 8192. The files object contains `a3m`, `csv` and `npz` objects with a relative path and SHA256. Keep referenced files inside the catalog directory. ASSIGN checks the query, alignment, source bytes, CSV rows and processed arrays. Supply `ASSIGN_BOLTZ_DATA_SOURCE` when using an independently installed, compatible Boltz parser.

## New sequence under a transfer authorization

Instance administrators configure `ASSIGN_MSA_TRANSFER_GRANT` and `ASSIGN_MSA_TRANSFER_GRANT_SHA256`. Keep this file outside the artifact tree and restrict write access. One configured grant covers one exact study selection. The same enrolled public-key infrastructure as scientific review verifies this separate transfer permission. Signers retain their own private keys.

1. Obtain the current `msa_transfer_scope` from the study preflight evidence. It contains `research_id`, `accession`, `revision`, `mapping_sha256` and `query_sha256`.
2. Prepare an authorization object with `schema="ExplicitMsaTransfer.v1"`, the exact `scope`, `method="boltz-2.2.1/unpaired-env"`, `max_submissions=1`, the approved HTTPS `endpoint`, `runtime`, `python`, the actual installed `decoder_sha256`, an ISO 8601 `expires_at` with time zone, and the enrolled `preparer_id` and `transfer_authorizer_id`. Choose `local` or an enrolled trusted SSH host alias for the runtime. The Python path is absolute. Remote execution requires pinned SSH host keys and an existing Boltz installation. Permission covers the query sent to the named MSA service and the alignment, query and CPU decoder sent to the named runtime. The current transport supports an HTTPS service requiring no API credential.
3. Each authorized holder signs identical canonical JSON bytes (UTF-8, sorted keys, compact separators, no trailing newline) under SSH signature namespace `assign-explicit-msa-transfer-v1`. Put the object under `authorization` and the two armored signature strings under `signatures.preparer_signature` and `signatures.transfer_authorizer_signature`. Configure the instance pin only after approval. Removing the grant or changing its pin invalidates subsequent use.
4. Recheck the existing selection. The original Worker records an intent before the only POST. Follow-up checks use the service ticket. The installed Boltz client decodes the captured service archive, then the installed CSV parser produces the processed NPZ. ASSIGN independently replays CSV parsing, checks the arrays and registers the A3M, archive, explicit inputs and receipt. The ticket can survive browser and Worker restarts.
5. If a submit acknowledgement is lost, the task enters reconciliation. Obtain service-side proof for the original request before administrative recovery. A lookup, reload or replacement grant must never re-send that unresolved sequence. A known ticket can be polled with a valid grant for its original destination. Provider downtime and archive errors leave the scientific inputs unqualified.

## Evidence levels

The offline tests cover scope, rights, archive parsing and one-submission recovery. Acceptance of a new target requires a valid transfer grant, a newly obtained raw alignment, successful parser comparison, and a registered receipt. A historical alignment or the presence of a client flag alone cannot supply that evidence.
