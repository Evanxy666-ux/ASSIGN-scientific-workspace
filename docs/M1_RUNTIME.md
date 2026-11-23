# Windows CPU workspace

The CPU application uses a dedicated PostgreSQL database, a platform Python environment and a separate RDKit interpreter. Keep all three outside existing research installations. Packages can be installed while online. Normal research operations are designed for loopback use after installation.

## Install and build

From a clean clone, use a dedicated 64-bit Windows platform Python (tested family 3.14), a 64-bit CPython 3.11 chemistry environment, PostgreSQL and a supported Node release. The frontend lock is under `skill_agent_phase1_2/web/cpu`. The sibling web package is the archived frontend.

```powershell
py -3.14 -m venv .venv
py -3.11 -m venv .venv-chem
.venv/Scripts/python.exe -m pip install --only-binary=:all: -r skill_agent_phase1_2/requirements-platform.lock
.venv-chem/Scripts/python.exe -m pip install --require-hashes --only-binary=:all: -r examples/requirements-cpu.lock
Push-Location skill_agent_phase1_2/web/cpu
npm.cmd ci --ignore-scripts
Pop-Location
```

Use a new local database and standard PostgreSQL authentication. Use integrated authentication or a protected PostgreSQL password file. Keep credentials out of shell histories. The migration account owns the new schema. Run the API with a separate account scoped to the new database and its tables. The database URI, artifact directory, interpreter and ports are instance settings. Application code accepts no client-supplied executable or storage root.

```powershell
# Use the real URI of your isolated database and an empty, dedicated data directory.
$install = @{DatabaseUrl=$env:ASSIGN_MIGRATION_URL; RdkitPython=(Resolve-Path .venv-chem/Scripts/python.exe).Path; DataRoot=$env:ASSIGN_CPU_DATA}
./scripts/preview.ps1 -Action Migrate @install
$install.DatabaseUrl=$env:ASSIGN_CPU_DATABASE_URL
./scripts/preview.ps1 -Action Build @install
./scripts/preview.ps1 -Action Api @install
# In a second terminal with the same settings:
./scripts/preview.ps1 -Action Web @install
```

Open http://127.0.0.1:19770 in a normal browser. The default API port is 19771. When changing ports, set both ports consistently for the build and both processes. A compatible RDKit installation reports a version; scientific execution has a separate receipt. No SSH, GPU, API key, model allowance or production supervisor is required.

### Research integrity

The source-freeze commit and MANIFEST describe the earlier private preservation snapshot. M1 changes have their own Git commits and release acceptance. Track the scientific method revision with each result; RDKit properties, simulated evidence and experimentally measured activity have different meanings.
