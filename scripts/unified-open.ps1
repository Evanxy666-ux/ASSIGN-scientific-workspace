[CmdletBinding()]
param(
    [ValidateSet('Open','Api','Web','Verify')][string]$Action='Open',
    [string]$WorkspaceRoot,
    [ValidateRange(1024,65535)][int]$WebPort=20770,
    [ValidateRange(1024,65535)][int]$ApiPort=20771,
    [ValidateRange(1024,65535)][int]$DatabasePort=20872,
    [string]$DatabaseName='assign_unified',
    [string]$AppRole='assign_unified_app',
    [string]$SettingsFile,
    [string]$M2RuntimeHash,
    [string]$PgBin,
    [switch]$ManagedDatabase
)
$ErrorActionPreference='Stop'
$repo=(Get-Item -LiteralPath (Join-Path $PSScriptRoot '..')).FullName
$repo=(Resolve-Path -LiteralPath $repo).Path
if(!$WorkspaceRoot){$WorkspaceRoot=(Get-Item -LiteralPath $repo).Parent.FullName}
. (Join-Path $PSScriptRoot 'unified-env.ps1')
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
$journal=Join-Path $runtime 'service'
Assert-UnifiedPath $journal
[IO.Directory]::CreateDirectory($journal)|Out-Null
if(!$PgBin){$PgBin=Join-Path $root 'environments/postgresql/bin'}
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
function PortOwner([int]$number) {
    $connection=Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue -LocalPort $number|Select-Object -First 1
    if($connection) { return [int]$connection.OwningProcess }
    return 0
}
function Owned([int]$listener,$record) {
    $top=Get-Process -Id ([int]$record.pid) -ErrorAction SilentlyContinue
    if(!$top -or $top.StartTime.ToUniversalTime().Ticks.ToString() -ne $record.started){return $false}
    for($i=0;$i -lt 7 -and $listener -gt 0;$i++){
        if($listener -eq $top.Id){return $true}
        $processInfo=Get-CimInstance -ClassName Win32_Process -Filter "ProcessId=$listener"
        if(!$processInfo){return $false}
        $listener=[int]$processInfo.ParentProcessId
    }
    return $false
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
    $listener=PortOwner $number
    if($listener -gt 0){
        if(!(Test-Path -LiteralPath $receipt)){throw "Port $number is occupied outside this launcher."}
        $old=Get-Content -LiteralPath $receipt -Raw|ConvertFrom-Json
        if($M2RuntimeHash -and $old.m2_manifest -cne $M2RuntimeHash){throw "Active $Role has a different M2 runtime manifest."}
        if($old.repo -ne $repo -or $old.port -ne $number -or !(Owned $listener $old)){throw "Port $number has a different process owner."}
    }else{
        if($Action -eq 'Verify'){throw "$Role is offline."}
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
        $old | ConvertTo-Json | Set-Content -LiteralPath $receipt
    }
    foreach($attempt in 1..20){
        if(Ready $number){$listener=PortOwner $number;if(Owned $listener $old){Write-Output "$Role ready on 127.0.0.1:$number";return}}
        Start-Sleep -Milliseconds 400
    }
    throw "$Role did not reach the expected unified schema under the recorded process. Inspect runtime/service."
}
if($Action -in @('Api','Open','Verify')){EnsureRole 'Api' $ApiPort}
if($Action -in @('Web','Open','Verify')){EnsureRole 'Web' $WebPort}
if($Action -eq 'Open'){Start-Process "http://127.0.0.1:$WebPort"}
