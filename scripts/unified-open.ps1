[CmdletBinding()]
param(
    [ValidateSet('Open','Start','Api','Web','Verify')][string]$Action='Open',
    [string]$WorkspaceRoot,
    [ValidateRange(1024,65535)][int]$WebPort=20770,
    [ValidateRange(1024,65535)][int]$ApiPort=20771,
    [ValidateRange(1024,65535)][int]$DatabasePort=20872,
    [string]$DatabaseName='assign_unified',
    [string]$AppRole='assign_unified_app',
    [string]$SettingsFile,
    [string]$M2RuntimeHash,
    [string]$PgBin,
    [ValidateRange(5,180)][int]$ReadyTimeoutSeconds=75,
    [switch]$ManagedDatabase
)
$ErrorActionPreference='Stop'
$repo=(Get-Item -LiteralPath (Join-Path $PSScriptRoot '..')).FullName
$repo=(Resolve-Path -LiteralPath $repo).Path
if(!$WorkspaceRoot){$WorkspaceRoot=(Get-Item -LiteralPath $repo).Parent.FullName}
. (Join-Path $PSScriptRoot 'unified-env.ps1')
. (Join-Path $PSScriptRoot 'unified-process.ps1')
$root=Set-UnifiedEnvironment $WorkspaceRoot
if($M2RuntimeHash){
    . (Join-Path $PSScriptRoot 'unified-m2-runtime.ps1')
    Set-M2ReleaseEnvironment $M2RuntimeHash $root $repo
}
$reserved=@(18770,18771,18881,18882,18883,19770,19771,19872,19880,19881,15432)
if($WebPort -eq $ApiPort -or $DatabasePort -in @($ApiPort,$WebPort) -or $WebPort -in $reserved -or $ApiPort -in $reserved -or $DatabasePort -in $reserved){throw 'Select distinct, unused unified ports.'}
if($DatabaseName -notmatch '^[a-z][a-z0-9_]+$' -or $DatabaseName -in @('postgres','template0','template1','assign','assign_m1') -or $AppRole -notmatch '^[a-z][a-z0-9_]+$'){throw 'Invalid isolated database configuration.'}
$runtime=Join-Path $root 'runtime'
$secretRoot=Join-Path $runtime 'secrets'
Assert-UnifiedPath $secretRoot
$env:ASSIGN_SECRETS_ROOT=$secretRoot
$env:ASSIGN_ENABLE_M3_CLOUD='1'
$env:ASSIGN_MULTI_STUDY='1'
$env:ASSIGN_CUTOVER_LOCK=Join-Path $root 'qa/m23-formal-20770-acceptance-20261205/official-cutover.lock'
$journal=Join-Path $runtime 'service'
Assert-UnifiedPath $journal
[IO.Directory]::CreateDirectory($journal)|Out-Null
if(!$PgBin){$PgBin=Join-Path $root 'environments/postgresql/bin'}
$explicit=$Action -in @('Open','Start') -and $env:ASSIGN_SUPERVISOR_CHILD -ne '1'
$recovery=$launchGuard=$cutover=$null
try {
if($explicit){
    $recovery=Enter-UnifiedLock (Join-Path $journal 'supervisor-recovery.lock') 100
    if(!$recovery){throw 'ASSIGN recovery is already in progress.'}
    $cutoverPath=Join-Path $root 'qa/m23-formal-20770-acceptance-20261205/official-cutover.lock'
    Assert-UnifiedPath $cutoverPath
    [IO.Directory]::CreateDirectory((Split-Path $cutoverPath -Parent))|Out-Null
    $cutover=Enter-UnifiedLock $cutoverPath
    if(!$cutover){throw 'ASSIGN is undergoing a formal release switch.'}
    $pause=Join-Path $journal 'supervisor.paused'
    Assert-UnifiedPath $pause
    [IO.File]::Delete($pause)
}
if($Action -ne 'Verify'){
    $launchGuard=Enter-UnifiedLock (Join-Path $journal 'launcher.lock') 100
    if(!$launchGuard){throw 'ASSIGN service startup is already in progress.'}
}
if($ManagedDatabase -and $Action -ne 'Verify') {
    & (Join-Path $PSScriptRoot 'unified-postgres.ps1') -Action Start -WorkspaceRoot $root -PgBin $PgBin -Port $DatabasePort
}
if($SettingsFile){
    Assert-UnifiedPath $SettingsFile
    $trusted=Get-Content -Raw -LiteralPath $SettingsFile|ConvertFrom-Json
    $keys=@('ASSIGN_PLIP_PYTHON','ASSIGN_PLIP_WSL_DISTRO','ASSIGN_PLIP_WSL_PYTHON','ASSIGN_ADMET_PYTHON','ASSIGN_ADMET_WSL_DISTRO','ASSIGN_ADMET_WSL_PYTHON','ASSIGN_REPORT_CJK_FONT')
    foreach($prop in $trusted.psobject.Properties){
        if($prop.Name -notin $keys -or $prop.Value -isnot [string] -or $prop.Value -match '[\r\n]'){throw 'Unsupported optional tool setting.'}
        [Environment]::SetEnvironmentVariable($prop.Name,$prop.Value,'Process')
    }
}
# The locally installed catalogue has an administrator-pinned digest. Credentials never belong here.
$caseConfig=Join-Path $runtime 'case-library.json'
if(Test-Path -LiteralPath $caseConfig){
    Assert-UnifiedPath $caseConfig
    $catalogue=Get-Content -Raw -LiteralPath $caseConfig | ConvertFrom-Json
    if(@($catalogue.psobject.Properties.Name).Count -ne 2 -or
        !$catalogue.root -or ($catalogue.root -notmatch '^[A-Za-z]:[\\/]') -or
        $catalogue.sha256 -notmatch '^[a-f0-9]{64}$'){throw 'Invalid local case library settings.'}
    Assert-UnifiedPath $catalogue.root
    $env:ASSIGN_CASE_LIBRARY_ROOT=$catalogue.root
    $env:ASSIGN_CASE_LIBRARY_SHA256=$catalogue.sha256
}
function Ready([int]$number) {
    $request=[Net.HttpWebRequest]::Create("http://127.0.0.1:$number/api/v1/health/local-review")
    $request.Proxy=$null; $request.Timeout=5000
    try{
        $response=$request.GetResponse()
        try{
            $reader=[IO.StreamReader]::new($response.GetResponseStream())
            try{$health=ConvertFrom-Json ($reader.ReadToEnd())}finally{$reader.Dispose()}
        }finally{$response.Dispose()}
        return ($health.mode -eq 'local-review' -and $health.status -eq 'READY' -and $health.revision -eq '0034_research_management')
    }catch{return $false}
}
function EnsureRole([string]$Role,[int]$number) {
    $receipt=Join-Path $journal "$Role.json"
    Assert-UnifiedPath $receipt
    $proc=$null
    $stderr=$null
    $listener=PortOwner $number
    if($listener -gt 0){
        if(!(Test-Path -LiteralPath $receipt)){throw "Port $number is occupied outside this launcher."}
        $old=Get-Content -LiteralPath $receipt -Raw|ConvertFrom-Json
        if($M2RuntimeHash -and $old.m2_manifest -cne $M2RuntimeHash){throw "Active $Role has a different M2 runtime manifest."}
        if($old.repo -ne $repo -or $old.port -ne $number -or !(Owned $listener $old)){throw "Port $number has a different process owner."}
    }else{
        if($Action -eq 'Verify'){throw "$Role is offline."}
        if(Test-Path -LiteralPath $receipt){
            $previous=Get-Content -Raw -LiteralPath $receipt|ConvertFrom-Json
            $existing=Get-Process -Id ([int]$previous.pid) -ErrorAction SilentlyContinue
            if($existing -and $existing.StartTime.ToUniversalTime().Ticks.ToString() -eq $previous.started){
                if($previous.repo -ne $repo -or $previous.port -ne $number -or $previous.m2_manifest -cne $M2RuntimeHash){
                    throw "A recorded $Role has not finished exiting."
                }
                $old=$previous
                $proc=$existing
            }
        }
        if(!$proc){
        $launch=Join-Path $PSScriptRoot 'preview.ps1'
        $params=@('-NoProfile','-ExecutionPolicy','RemoteSigned','-File',('"' + $launch + '"'),'-Action',$Role,
                  '-DatabaseUrl',"postgresql://${AppRole}@127.0.0.1:${DatabasePort}/${DatabaseName}",
                  '-WorkspaceRoot',('"' + $root + '"'),'-Python',('"' + (Join-Path $root 'environments/platform-m3/Scripts/python.exe') + '"'),
                  '-RdkitPython',('"' + (Join-Path $root 'environments/chemistry/Scripts/python.exe') + '"'),
                  '-WebPort',[string]$WebPort,'-ApiPort',[string]$ApiPort)
        $stamp=[DateTime]::UtcNow.ToString('yyyyMMddHHmmssfff')
        $exe=(Get-Process -Id $PID).Path
        $stdout=Join-Path $journal "$Role-$stamp.out"
        $stderr=Join-Path $journal "$Role-$stamp.err"
        Assert-UnifiedPath $stdout
        Assert-UnifiedPath $stderr
        $proc=Start-Process -FilePath $exe -ArgumentList $params -WorkingDirectory $repo -WindowStyle Hidden -PassThru -RedirectStandardOutput $stdout -RedirectStandardError $stderr
        $old=[PSCustomObject]@{role=$Role;pid=$proc.Id;started=$proc.StartTime.ToUniversalTime().Ticks.ToString();port=$number;repo=$repo}
        if($M2RuntimeHash){$old|Add-Member -MemberType NoteProperty -Name m2_manifest -Value $M2RuntimeHash}
        $temp=$receipt+'.'+[guid]::NewGuid().ToString('N')+'.tmp'
        try{
            [IO.File]::WriteAllText($temp,($old|ConvertTo-Json),[Text.UTF8Encoding]::new($false))
            if(Test-Path -LiteralPath $receipt){[IO.File]::Replace($temp,$receipt,[NullString]::Value)}
            else{[IO.File]::Move($temp,$receipt)}
        }finally{[IO.File]::Delete($temp)}
        }
    }
    $hint=if($stderr){$stderr}else{"runtime/service/$Role-*.err"}
    $watch=[Diagnostics.Stopwatch]::StartNew()
    do{
        if($proc -and $proc.HasExited){throw "$Role exited during startup. Inspect $hint."}
        if(Ready $number){$listener=PortOwner $number;if(Owned $listener $old){Write-Output "$Role ready on 127.0.0.1:$number";return}}
        if($proc -and $proc.HasExited){throw "$Role exited during startup. Inspect $hint."}
        if($watch.Elapsed.TotalSeconds -lt $ReadyTimeoutSeconds){Start-Sleep -Milliseconds 500}
    }while($watch.Elapsed.TotalSeconds -lt $ReadyTimeoutSeconds)
    throw "$Role did not become ready in $ReadyTimeoutSeconds seconds. Inspect $hint."
}
if($Action -in @('Api','Open','Start','Verify')){EnsureRole 'Api' $ApiPort}
if($Action -in @('Web','Open','Start','Verify')){EnsureRole 'Web' $WebPort}
if($explicit){
    $supervisor=Join-Path $journal 'assign_supervisor.py'
    $pythonw=Join-Path $root 'environments/platform-m3/Scripts/pythonw.exe'
    foreach($p in $supervisor,$pythonw){Assert-UnifiedPath $p}
    if((Test-Path -LiteralPath $supervisor -PathType Leaf) -and (Test-Path -LiteralPath $pythonw -PathType Leaf)){
        Start-Process -FilePath $pythonw -ArgumentList @('-B',('"'+$supervisor+'"'),'daemon','--workspace-root',('"'+$root+'"')) -WorkingDirectory $root -WindowStyle Hidden
    }
}
}finally{
    foreach($handle in $launchGuard,$cutover,$recovery){if($handle){$handle.Dispose()}}
}
if($Action -eq 'Open'){Start-Process "http://127.0.0.1:$WebPort"}
