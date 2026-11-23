[CmdletBinding()]
param(
  [Parameter(Mandatory)]
  [ValidateSet('Migrate','Api','Build','Web')]
  [string]$Action,
  [Parameter(Mandatory)][string]$DatabaseUrl,
  [Parameter(Mandatory)][string]$RdkitPython,
  [string]$Python,
  [string]$DataRoot,
  [ValidateRange(1024,65535)][int]$ApiPort=19771,
  [ValidateRange(1024,65535)][int]$WebPort=19770
)
$ErrorActionPreference='Stop'
$projectRoot=(Get-Item -LiteralPath (Join-Path $PSScriptRoot '..')).FullName
$projectRoot=(Resolve-Path -LiteralPath $projectRoot).Path
if(!$Python){$Python=Join-Path $projectRoot '.venv/Scripts/python.exe'}
if($WebPort -eq $ApiPort -or $WebPort -in @(18770,18771,18881,18882,18883) -or $ApiPort -in @(18770,18771,18881,18882,18883)){throw 'Select distinct unused preview ports.'}
$uri=[Uri]$DatabaseUrl
if($uri.Scheme -notin @('postgresql','postgres') -or $uri.Host -notin @('localhost','127.0.0.1','[::1]') -or $uri.Port -eq 15432 -or $uri.AbsolutePath.Trim('/') -in @('','postgres','template0','template1','assign') -or $uri.Query -or $uri.Fragment){throw 'An explicitly chosen, local preview database is required.'}
$Python=(Resolve-Path -LiteralPath $Python).Path
$env:ASSIGN_RDKIT_PYTHON=(Resolve-Path -LiteralPath $RdkitPython).Path
$env:ASSIGN_DATABASE_URL=$DatabaseUrl
$env:ASSIGN_INSTANCE_MODE='local-review'
$env:ASSIGN_SOURCE_PROFILE='standalone'
$env:ASSIGN_SCHEMA_RELEASE='workspace3'
$env:ASSIGN_WEB_MODE='platform'
$env:NEXT_PUBLIC_ASSIGN_ACCEPTANCE_PROFILE='local-review'
$env:NEXT_TELEMETRY_DISABLED='1'
$env:ASSIGN_LOOPBACK_API_PORT=[string]$ApiPort
$env:ASSIGN_PLATFORM_ORIGIN="http://127.0.0.1:$WebPort"
if (!$DataRoot) {$DataRoot=Join-Path $projectRoot 'assign_runs/preview'}
if (![IO.Path]::IsPathRooted($DataRoot)) {throw 'CPU instance directory must be absolute.'}
$DataRoot=[IO.Path]::GetFullPath($DataRoot)
if ($DataRoot -eq $projectRoot -or $DataRoot -eq [IO.Path]::GetPathRoot($DataRoot)) {throw 'Select an isolated data directory.'}
New-Item -ItemType Directory -Force -Path $DataRoot | Out-Null
$marker=Join-Path $DataRoot '.assign-cpu-instance'
if (!(Test-Path -LiteralPath $marker)) {
  if (Get-ChildItem -Force -LiteralPath $DataRoot | Select-Object -First 1) {throw 'Use an empty dedicated CPU instance directory.'}
  [IO.File]::WriteAllText($marker,'ASSIGN_LOCAL_CPU_V1')
}
$env:ASSIGN_INSTANCE_DATA_ROOT=(Resolve-Path -LiteralPath $dataRoot).Path
Push-Location -LiteralPath $projectRoot
try {
  switch($Action){
    'Migrate' { & $Python -m alembic -c skill_agent_phase1_2/backend/alembic-workspace3.ini upgrade 0034_research_management }
    'Api' { & $Python -m uvicorn skill_agent_phase1_2.backend.app:app --host 127.0.0.1 --port $ApiPort }
    'Build' { Set-Location -LiteralPath 'skill_agent_phase1_2/web/cpu'; & npm.cmd run build }
    'Web' { Set-Location -LiteralPath 'skill_agent_phase1_2/web/cpu'; & node.exe node_modules/next/dist/bin/next start -H 127.0.0.1 -p $WebPort }
  }
  if($LASTEXITCODE -ne 0){throw "Preview action failed ($LASTEXITCODE)."}
} finally {Pop-Location}

