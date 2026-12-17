# Windows CPU workspace

The CPU application uses a dedicated PostgreSQL database, a platform Python environment and a separate RDKit interpreter. Keep all three outside existing research installations. Packages can be installed while online. Normal research operations are designed for loopback use after installation.

## Install and build

From a clean clone, use a dedicated 64-bit Windows platform Python (tested family 3.14), a 64-bit CPython 3.11 chemistry environment, PostgreSQL and a supported Node release. The frontend lock is under `skill_agent_phase1_2/web`. Build and serve this package for all research pages.

Use a layout with the checkout under `<workspace>/source`. The following commands run from that checkout. Project cache settings apply only to the current process.

```powershell
$workspaceRoot = (Get-Item ..).FullName
. ./scripts/unified-env.ps1
Set-UnifiedEnvironment $workspaceRoot | Out-Null
$platformPath = Join-Path $workspaceRoot 'environments/platform'
$chemistryPath = Join-Path $workspaceRoot 'environments/chemistry'
py -3.14 -m venv $platformPath
py -3.11 -m venv $chemistryPath
& "$platformPath/Scripts/python.exe" -m pip install --only-binary=:all: -r skill_agent_phase1_2/requirements-platform.lock
& "$chemistryPath/Scripts/python.exe" -m pip install --require-hashes --only-binary=:all: -r examples/requirements-cpu.lock
Push-Location skill_agent_phase1_2/web
npm.cmd ci --ignore-scripts
Pop-Location
```

On a new dedicated PostgreSQL server create the migration owner, runtime role and database using its administrative account. For example, in interactive psql:

```sql
CREATE ROLE assign_cpu_owner LOGIN;
CREATE ROLE assign_cpu_app LOGIN;
CREATE DATABASE assign_cpu_preview OWNER assign_cpu_owner;
```

Configure the two roles with your local authentication method. With SCRAM use the interactive psql password prompt for each role. For a dedicated local server on port 25432 the example settings below use PostgreSQL's protected password-file mechanism or integrated authentication:

```powershell
$env:ASSIGN_MIGRATION_URL='postgresql://assign_cpu_owner@127.0.0.1:25432/assign_cpu_preview'
$env:ASSIGN_CPU_DATABASE_URL='postgresql://assign_cpu_app@127.0.0.1:25432/assign_cpu_preview'
$env:ASSIGN_CPU_DATA=Join-Path $workspaceRoot 'runtime/artifacts'
```

Use a new local database and standard PostgreSQL authentication. Use integrated authentication or a protected PostgreSQL password file. Keep credentials out of shell histories. The migration account owns the new schema. Run the API with a separate account scoped to the new database and its tables. The database URI, artifact directory, interpreter and ports are instance settings. Application code accepts no client-supplied executable or storage root.

```powershell
# Use the real URI of your isolated database and an empty, dedicated data directory.
$install = @{DatabaseUrl=$env:ASSIGN_MIGRATION_URL; WorkspaceRoot=$workspaceRoot; RdkitPython=(Join-Path $chemistryPath 'Scripts/python.exe'); DataRoot=$env:ASSIGN_CPU_DATA}
./scripts/preview.ps1 -Action Migrate @install
# Grant the runtime role access to the M1 schema (substitute the actual local role/database).
psql -X --dbname=$env:ASSIGN_MIGRATION_URL --set=app_role=assign_cpu_app --set=m1_database=assign_cpu_preview -f scripts/configure_cpu_role.sql
$install.DatabaseUrl=$env:ASSIGN_CPU_DATABASE_URL
./scripts/preview.ps1 -Action Build @install
./scripts/preview.ps1 -Action Api @install
# In a second terminal with the same settings:
./scripts/preview.ps1 -Action Web @install
```

Open http://127.0.0.1:20770 in a normal browser. The default API port is 20771. When changing ports, set both ports consistently for the build and both processes. A compatible RDKit installation reports a version; scientific execution has a separate receipt. No SSH, GPU, API key, model allowance or production supervisor is required.

### Optional scientific environments

For native PLIP set `ASSIGN_PLIP_PYTHON` to an operator-owned interpreter. For WSL set `ASSIGN_PLIP_WSL_DISTRO` and `ASSIGN_PLIP_WSL_PYTHON` to the installed distribution and its absolute Linux interpreter path. The validated local environment used PLIP 3.0.0, Open Babel 3.1.0, RDKit 2024.9.6 and Gemmi 0.7.1. Obtain them separately. The CPU interface accepts a selected single protein chain and ligand, contiguous canonical mapping, complete standard residues and a matching posed SDF. Incompatible structures are retained as failed operations. See `examples/cpu_plip` for compatible inputs. The XML and canonical residue coverage are recorded with tool digests. The contact analysis concerns the supplied pose.

For optional ADMET inference set `ASSIGN_ADMET_PYTHON`, or `ASSIGN_ADMET_WSL_DISTRO` and `ASSIGN_ADMET_WSL_PYTHON`. Use an operator-verified installation of ADMET-AI 2.0.1 including both five-member model ensembles. Acquire weights from their authorized source independently. The tested CPU environment used Torch 2.10.0+cpu, Chemprop 2.2.2 and RDKit 2025.9.5. The worker checks the installed checkpoint files against the distribution hashes, binds model and endpoint versions, and records results against the selected identity. Source, unit and range qualify each endpoint. Model applicability remains unestablished. Uploaded outputs keep separate provenance. No model weights are included in the repository.

The explicit structure and model settings are optional. To render Chinese PDF reports, install a licensed Chinese TrueType font and set `ASSIGN_REPORT_CJK_FONT` if Windows Deng.ttf is unavailable. For browser regression instructions see [CPU browser QA](CPU_BROWSER_QA.md).

### Research integrity

Each branch commit has its own manifest. The original freeze is preserved in Git. M1 changes have their own Git commits and release acceptance. Track the scientific method revision with each result; RDKit properties, simulated evidence and experimentally measured activity have different meanings.
