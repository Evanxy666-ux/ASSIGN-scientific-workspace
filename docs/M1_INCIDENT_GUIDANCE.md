# Offline CPU incident guidance

The CPU application provides bilingual, read-only explanations for known application error codes. No model, administrator session, network provider or GPU is involved. When an operation fails, retain the source data and the recorded error. The response identifies the smallest useful next action.

`GET /api/v1/cpu/guidance/{code}?lang=en` returns a matched flag, a stable revision-specific fingerprint, the affected component, a title and an action. Use `lang=zh` for Chinese. Requests use the same local boundary as the CPU application. The lookup accepts enumerated application codes. Unknown input returns generic guidance without reproducing the text or sending it to another service. This interface cannot submit work or change scientific eligibility.

| Current symptom | Applicable check | Recovery |
|---|---|---|
| CSV headers, row count or file encoding rejected | Inspect the selected source and column mapping. | Correct a copy and import it as a new source. |
| Invalid or ambiguous molecular identity | Review the row's original representation and stereo evidence. | Retain the excluded row; proceed with the qualified identities. |
| RDKit unavailable or version differs | Compare the chemistry environment with the locked runtime. | Repair the isolated chemistry environment, then rerun the local operation. |
| Study, screening or parent selection differs | Reopen the stored research and its screening version. | Re-select an existing valid identity using the normal page. |
| Database connection or migration mismatch | Check the isolated database and schema for this release. | Restore connectivity or migrate the correct instance and reopen the saved study. |
| Artifact/report hash differs | Compare the immutable source and its backup. | Withhold the affected output and verify the original before reporting. |
| Same operation key, different input | Inspect saved results after refresh. | Submit the intended new operation only when still needed. |
| PLIP structure, ligand, coverage or environment differs | Inspect the selected single structure, SDF, source chain, atom coordinates and optional runtime. | Correct independent inputs or proceed with other CPU tools. |
| ADMET result cannot bind its model, units or exact molecule | Match the existing file to the selected screening version. | Select the correct prior file or retain the evidence as unavailable. |
| A chemical edit is ineligible | Recheck the chosen parent and rule site. | Use an eligible site with fully specified chemistry. |

Historical owner-session, source-version and evidence-mixing incidents informed the categories. Their private logs, identifiers and legacy recovery commands are excluded. The current code mapping is in `backend/cpu_guidance.py`. Add a mapping only for an actual bounded application error, with bilingual text and a regression. A matched fingerprint identifies the error category; it does not prove the cause of a particular user's failure.
