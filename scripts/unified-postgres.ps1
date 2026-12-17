[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Initialize','Start','Status','Stop')][string]$Action,
    [Parameter(Mandatory)][string]$WorkspaceRoot,
    [Parameter(Mandatory)][string]$PgBin,
    [ValidateRange(1024,65535)][int]$Port=20872,
    [string]$SspiPrincipal
)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'unified-env.ps1')
. (Join-Path $PSScriptRoot 'unified-process.ps1')
. (Join-Path $PSScriptRoot 'unified-postgres-recovery.ps1')
$root=Set-UnifiedEnvironment $WorkspaceRoot
$PgBin=(Resolve-Path -LiteralPath $PgBin).Path
$runtime=Join-Path $root 'runtime/postgres'
$data=Join-Path $runtime 'data'
$marker=Join-Path $runtime 'unified-cluster.json'
foreach ($p in $runtime,$data,$marker,(Join-Path $runtime 'server.log')) { Assert-UnifiedPath $p }
foreach ($name in 'pg_hba.conf','pg_ident.conf','postgresql.conf','postgresql.auto.conf','postmaster.pid','postmaster.opts','PG_VERSION') {
    Assert-UnifiedPath (Join-Path $data $name)
}
if ($Port -in @(5432,15432,18770,18771,19770,19771,19872,19880,19881)) {throw 'Choose an isolated PostgreSQL port.'}
function CheckExit([string]$Label) {if($LASTEXITCODE -ne 0){throw "$Label failed (exit $LASTEXITCODE)."}}
function Listening {return [bool]([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |Where-Object Port -eq $Port)}
function WritePlain([string]$Path,[string]$Value) {[IO.File]::WriteAllText($Path,$Value,[Text.UTF8Encoding]::new($false))}
if($Action -eq 'Initialize') {
    if(((Test-Path -LiteralPath $runtime) -and (Get-ChildItem -Force -LiteralPath $runtime)) -or (Listening)) {throw 'A new cluster requires an unused runtime/postgres directory and port.'}
    if(!$SspiPrincipal) {
        $account=[Security.Principal.WindowsIdentity]::GetCurrent().Name -split '\\',2
        $SspiPrincipal=('{0}@{1}' -f $account[1],$account[0])
    }
    if($SspiPrincipal -notmatch '^[^\x00-\x1f\x7f"\\/#@]{1,200}@[^\x00-\x1f\x7f"\\/#@]{1,200}$') {throw 'A verified Windows SSPI user principal is required.'}
    [IO.Directory]::CreateDirectory($runtime)|Out-Null
    Push-Location -LiteralPath $runtime
    try {
        & (Join-Path $PgBin 'initdb.exe') -D $data --username=assign_unified_owner --encoding=UTF8 --locale=C --auth-local=reject --auth-host=sspi
        CheckExit 'Initialize empty database cluster'
    } finally { Pop-Location }
    WritePlain (Join-Path $data 'pg_hba.conf') ("host assign_unified assign_unified_app 127.0.0.1/32 sspi map=unified_owner include_realm=1`nhost all assign_unified_owner 127.0.0.1/32 sspi map=unified_owner include_realm=1`nhost all all 0.0.0.0/0 reject`nhost all all ::/0 reject`n")
    [IO.File]::WriteAllText((Join-Path $data 'pg_ident.conf'),("unified_owner `"$SspiPrincipal`" assign_unified_owner`nunified_owner `"$SspiPrincipal`" assign_unified_app`n"),[Text.Encoding]::GetEncoding([Globalization.CultureInfo]::CurrentCulture.TextInfo.ANSICodePage))
    [IO.File]::AppendAllText((Join-Path $data 'postgresql.conf'),"`nlisten_addresses='127.0.0.1'`nport=$Port`n",[Text.UTF8Encoding]::new($false))
    WritePlain $marker (@{port=$Port;data=[IO.Path]::GetFullPath($data);database='assign_unified'}|ConvertTo-Json)
}
if(!(Test-Path -LiteralPath $marker)){throw 'Unified cluster marker is missing.'}
$config=Get-Content -LiteralPath $marker -Raw|ConvertFrom-Json
if($config.port -ne $Port -or $config.database -ne 'assign_unified' -or $config.data -ne [IO.Path]::GetFullPath($data)){throw 'Cluster marker mismatch.'}
$clusterLock=Enter-UnifiedLock (Join-Path $runtime 'cluster-operation.lock') 95
if(!$clusterLock){throw 'A managed PostgreSQL operation is in progress.'}
try {
if($Action -in @('Start','Initialize')){Repair-ReusedPostmasterPid $data $runtime}
& (Join-Path $PgBin 'pg_ctl.exe') -D $data status 2>$null | Out-Null
$ours=($LASTEXITCODE -eq 0)
if($Action -eq 'Status') {if(!$ours -or !(Listening)){throw 'Unified database is offline.'};Write-Output 'Unified cluster is online.';return}
if($Action -eq 'Stop'){
    $listener=PortOwner $Port
    if(!$ours -and !$listener){Write-Output 'Unified PostgreSQL is already stopped.';return}
    $pidFile=Join-Path $data 'postmaster.pid'
    $owner=0
    if(!$listener -or !$ours -or !(Test-Path -LiteralPath $pidFile) -or
       ![int]::TryParse((Get-Content -LiteralPath $pidFile -TotalCount 1),[ref]$owner) -or $owner -ne $listener){
        throw 'PostgreSQL process is not proved to own this cluster and port.'
    }
    $process=Get-CimInstance -ClassName Win32_Process -Filter "ProcessId=$owner" -ErrorAction Stop
    if(!$process -or $process.ExecutablePath -ne (Join-Path $PgBin 'postgres.exe') -or !$process.CommandLine -or
       $process.CommandLine.Replace('/','\').IndexOf($data,[StringComparison]::OrdinalIgnoreCase) -lt 0){
        throw 'PostgreSQL executable or data directory does not match.'
    }
    $stopper=Start-Process -FilePath (Join-Path $PgBin 'pg_ctl.exe') -ArgumentList @('stop','-D',('"'+$data+'"'),'-m','fast','-w','-t','90') -WorkingDirectory $runtime -WindowStyle Hidden -PassThru
    try{$stopper.WaitForExit();if($stopper.ExitCode -ne 0 -or (Listening)){throw 'Unified PostgreSQL did not stop.'}}
    finally{$stopper.Dispose()}
    Write-Output 'Unified PostgreSQL stopped.'
    return
}
if(!$ours){
    if(Listening){throw 'A different process owns the selected port.'}
    $log=Join-Path $runtime 'server.log'
    $starter=Start-Process -FilePath (Join-Path $PgBin 'pg_ctl.exe') -ArgumentList @('start','-D',('"' + $data + '"'),'-l',('"' + $log + '"'),'-w','-t','90') -WorkingDirectory $runtime -WindowStyle Hidden -PassThru
    $starter.WaitForExit()
    if($starter.ExitCode -ne 0){throw 'Unified PostgreSQL failed to start.'}
}
if($Action -eq 'Initialize'){
    $psql=Join-Path $PgBin 'psql.exe'
    & $psql -X -w -v ON_ERROR_STOP=1 -h 127.0.0.1 -p $Port -U assign_unified_owner -d postgres -c 'CREATE ROLE assign_unified_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS'
    CheckExit 'Create scoped runtime login'
    & $psql -X -w -v ON_ERROR_STOP=1 -h 127.0.0.1 -p $Port -U assign_unified_owner -d postgres -c 'CREATE DATABASE assign_unified OWNER assign_unified_owner'
    CheckExit 'Create empty application database'
}
if(!(Listening)){throw 'Managed PostgreSQL has not started listening.'}
Write-Output "Unified PostgreSQL is ready on 127.0.0.1:$Port."
}finally{$clusterLock.Dispose()}
