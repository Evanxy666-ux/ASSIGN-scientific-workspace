> Historical upstream documentation. This partial source archive is not a runnable release. See the repository README and docs/CURRENT_STATUS.md.

# Windows installation

Use a short writable checkout, for example `C:\lab\assign`, and keep the package directory named `skill_agent_phase1_2`. Each installation owns its PostgreSQL server, credentials, data directory and ports. The preview and its HTTP API bind to loopback. The Windows helper runs the original application in foreground windows so each process has an identifiable owner.

## Prerequisites and dependencies

Install a supported PostgreSQL distribution with psql, CPython and Node/npm. See the independent installation report for the exact versions exercised in this release. Provision a scientific interpreter with the reviewed RDKit version. Use the same interpreter for the API only if all required packages are compatible.

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r skill_agent_phase1_2/requirements-platform.lock
Set-Location skill_agent_phase1_2/web
npm ci --ignore-scripts --no-audit --no-fund
Set-Location ../..
```

For an offline installation use `pip install --no-index --find-links=PATH_TO_YOUR_WHEELS -r skill_agent_phase1_2/requirements-platform.lock` and `npm ci --offline --ignore-scripts --no-audit --no-fund --cache PATH_TO_YOUR_NPM_CACHE`. Supply compatible wheels including psycopg/psycopg-binary and the platform-specific optional Next binaries. Caches and native runtimes are not redistributed.

The small scientific environment can be created separately with CPython 3.11. Run `py -3.11 -m venv .venv-chem`, then `.\.venv-chem\Scripts\python.exe -m pip install --only-binary=:all: --require-hashes -r examples/requirements-cpu.lock`. These wheel pins cover the existing reviewed CPU example. Use the resulting interpreter as `RdkitPython`. The platform environment and this environment may use different Python versions.

On Windows, choose a short ASCII-only path owned by your user for a *new* PostgreSQL data directory (for example `C:\lab\assign-pg`). A Windows PostgreSQL 18.6 initdb run under a path containing Chinese characters failed on a server-encoding conversion during release testing. A separate ASCII path allowed the same binaries to initialize the cluster. This applies to the cluster data directory independently of where the code is checked out.

## Start the preview

Create an **empty** database on your own PostgreSQL server. For example use `createdb -h 127.0.0.1 -p 25432 -U YOUR_LOCAL_ROLE assign_preview`. Configure PostgreSQL authentication using the deployment's local credential mechanism. Keep passwords out of shell history. Enter paths and usernames for your own environment.

```powershell
$params = @{
    DatabaseUrl = 'postgresql://YOUR_LOCAL_ROLE@127.0.0.1:25432/assign_preview'
    RdkitPython = 'C:\lab\chem\Scripts\python.exe'
}
.\scripts\preview.ps1 @params -Action Migrate
.\scripts\preview.ps1 @params -Action Build
.\scripts\preview.ps1 @params -Action Api
```

In a second PowerShell session, set the same two parameters and run `.\scripts\preview.ps1 @params -Action Web`. Open [the local preview](http://127.0.0.1:19770/). Read `http://127.0.0.1:19771/api/v1/health/local-review` to verify the API, schema `0034_research_management` and external execution disabled. An empty study shows inputs and next steps. Complete the study, switch language, then reload to check persistence. Stop each foreground process with Ctrl+C. The data remain in your database and in the checkout's ignored `assign_runs/preview` directory.

## Validation and portability

The PostgreSQL migration is an explicit action. Verify the DSN points to the **new** database before applying it. Tests involving concurrent queues and SQL require a dedicated disposable database and schema. Point the test process at its own database and short data directory. Use fixtures and reviewed CPU interpreters. Never send scientific jobs to a GPU to diagnose an installation.

Windows is the installation acceptance platform for this candidate. POSIX locking paths exist in the source. Linux, Docker Compose, background scheduling across Windows reboots and real GPU compute on a different laboratory's resources require independent verification. The original workstation's Windows production supervisor belongs to its original installation. The preview helper does not install or control that service.

