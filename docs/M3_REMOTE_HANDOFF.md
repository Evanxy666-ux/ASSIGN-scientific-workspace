# Research Agent handoff to remote execution

Status: contract only. M2.3A exposes no remote tools.

The research run and objective version own the decision. A scientific task owns the method and its input identities. A remote job and attempt own provider state and cost. A server-approved execution would additionally bind the study, scientific task, authorization, specification digest, input-package digest and attempt ID before claiming any resource. All values must resolve to the same study. M3 must verify the actual sealed specification, grant and live ledger on the server.

| Research action | Existing boundary | Required evidence |
| --- | --- | --- |
| Submit | `CloudBoltzAdapter.submit`, `RemoteJobLedger.find_execution/create_intent` | Allocate a durable job/attempt intent and resource reservation once. Duplicate requests return the existing identity. |
| Query / reconcile | `status`, `reconcile`, `reserve_query` | Use the original job/attempt. An unknown status or unknown charge retains the reservation. |
| Cancel | `cancel` | Preserve the cancellation request separately from a verified remote stop. The job may finish first. |
| Return | `collect` | Verify origin, model and package/member hashes; preserve partial results, Raw and qualified Native separately. Use the normal Native preview/registration contract. A returned file does not automatically register a result. |

Closing the browser or pausing the Agent leaves the scientific task and any submitted job independently addressable. Superseding the objective prevents new actions from its old plan; late results stay attributable to the original task. Never submit again to discover whether an earlier submission succeeded.

The shipped legacy exact-batch v2 validates a historical three-seed protocol. Its constraints and its missing `scientific.cloud_preflight` import in this release require separate Standard qualification in M3. No transport is attached to the Research Agent. Actual provider registration, remote access, data transfer, GPU cost and retry policy require a separate grant.
