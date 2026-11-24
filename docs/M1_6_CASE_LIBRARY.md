# Scientific case library

Open **Case library** in the workspace. A case is a frozen read-only record. A local research study and a case have separate identifiers and routes. Opening a case does not create a study, submit a scientific job or send information to a model provider.

The repository includes a synthetic ROR1 workflow example with a small CSV, locally calculated descriptors, parent–derivative identity and recorded parent ADMET predictions. This example illustrates the workflow. Its model values do not establish target activity. The default bundle includes molecular images and the example input. Original historical research assets and private report downloads are available only on installations that have separately provisioned them.

## Local showcase configuration

Provision a read-only directory containing the approved assets. Use the instance's existing project-scoped API settings to set both `ASSIGN_CASE_LIBRARY_ROOT` (absolute directory) and `ASSIGN_CASE_LIBRARY_SHA256` (the reviewed SHA-256 of its `catalog.json`). The directory must not be a drive root, linked directory or web static directory. Review the catalog digest outside the bundle before enabling it. Missing or mismatched settings cause a verification error. Clearing both settings restores the portable synthetic example.

From the repository root, the platform Python environment can check a configured or portable installation offline:

```text
python scripts/verify_case_library.py
```

The verifier checks every case manifest and asset, rejects missing or additional files and reports the catalog digest. Preserve each approved package as a unit. Do not point this setting at an entire production archive or database.

## Package contract

- `catalog.json` lists ordered summaries and the SHA-256 of each case manifest. The public route is `/cases/<case-id>`. The API lists records at `GET /api/v1/cases`.
- Each case directory contains `case.json`. Its summary must match its catalog entry. Sections contain localized column headings and rows of plain text. The record binds the source run or study, method, scientific status, scope and available assets.
- Asset keys are simple identifiers. The server resolves the file from an allowlisted key and type, checks its size and SHA-256, and uses the existing local session. Browsers never submit filesystem paths.
- Each asset has a viewing or download permission and a distribution scope. Historical packages allow only local viewing of curated projections. Downloads are separate explicit operations for permitted example assets. A local user who sees a projection necessarily receives its display bytes.
- Original acquisition and current replay are distinct. Keep historical source identity, qualifications, conditional provenance and hold notices intact. An unavailable result has no numerical value. Historical cases must not be used as inputs to a model merely by opening them.
