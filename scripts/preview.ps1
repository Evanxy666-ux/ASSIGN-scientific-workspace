[CmdletBinding()]
param(
  [Parameter(Mandatory)]
  [ValidateSet('Migrate','Api','Build','Web')]
  [string]$Action,
  [Parameter(Mandatory)][string]$DatabaseUrl,
  [Parameter(Mandatory)][string]$RdkitPython,
  [string]$Python,
  [string]$DataRoot,
  [string]$WorkspaceRoot,
  [ValidateRange(1024,65535)][int]$ApiPort=20771,
  [ValidateRange(1024,65535)][int]$WebPort=20770
)
$ErrorActionPreference='Stop'
$projectRoot=(Get-Item -LiteralPath (Join-Path $PSScriptRoot '..')).FullName
$projectRoot=(Resolve-Path -LiteralPath $projectRoot).Path
if(!$WorkspaceRoot){$WorkspaceRoot=(Get-Item -LiteralPath $projectRoot).Parent.FullName}
. (Join-Path $PSScriptRoot 'unified-env.ps1')
$WorkspaceRoot=Set-UnifiedEnvironment $WorkspaceRoot
if(!$Python){$Python=Join-Path $WorkspaceRoot 'environments/platform/Scripts/python.exe'}
if($WebPort -eq $ApiPort -or $WebPort -in @(18770,18771,18881,18882,18883,19770,19771,19872,19880,19881) -or $ApiPort -in @(18770,18771,18881,18882,18883,19770,19771,19872,19880,19881)){throw 'Select distinct unused preview ports.'}
$uri=[Uri]$DatabaseUrl
if($uri.Scheme -notin @('postgresql','postgres') -or $uri.Host -notin @('localhost','127.0.0.1','[::1]') -or $uri.Port -in @(15432,19872) -or $uri.AbsolutePath.Trim('/') -in @('','postgres','template0','template1','assign','assign_m1','assign_m1_clean_install') -or $uri.Query -or $uri.Fragment){throw 'An explicitly chosen, local preview database is required.'}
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
if (!$DataRoot) {$DataRoot=Join-Path $WorkspaceRoot 'runtime/artifacts'}
if (![IO.Path]::IsPathRooted($DataRoot)) {throw 'CPU instance directory must be absolute.'}
$DataRoot=[IO.Path]::GetFullPath($DataRoot)
if(!$DataRoot.StartsWith($WorkspaceRoot.TrimEnd('\','/')+[IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)){throw 'Artifact directory must be inside the unified workspace.'}
for($part=[IO.DirectoryInfo]::new($DataRoot);$null -ne $part; $part=$part.Parent) {
  if ($part.Exists -and ($part.Attributes -band [IO.FileAttributes]::ReparsePoint)) {throw 'Indirect artifact directory rejected.'}
}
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
    'Api' { & $Python -m uvicorn skill_agent_phase1_2.backend.app:app --host 127.0.0.1 --port $ApiPort --no-proxy-headers --no-access-log }
    'Build' { Set-Location -LiteralPath 'skill_agent_phase1_2/web'; & npm.cmd run build }
    'Web' { Set-Location -LiteralPath 'skill_agent_phase1_2/web'; & node.exe node_modules/next/dist/bin/next start -H 127.0.0.1 -p $WebPort }
  }
  if($LASTEXITCODE -ne 0){throw "Preview action failed ($LASTEXITCODE)."}
} finally {Pop-Location}

