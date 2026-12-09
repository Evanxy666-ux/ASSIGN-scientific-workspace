[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$WorkspaceRoot,
    [Parameter(Mandatory)][string]$ReleaseRoot,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{64}$')][string]$RuntimeHash,
    [Parameter(Mandatory)][int]$WebPort,
    [Parameter(Mandatory)][int]$ApiPort,
    [Parameter(Mandatory)][int]$DatabasePort
)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'unified-env.ps1')
. (Join-Path $PSScriptRoot 'unified-process.ps1')
$root=Set-UnifiedEnvironment $WorkspaceRoot
$release=(Resolve-Path -LiteralPath $ReleaseRoot).Path
Assert-UnifiedPath $release
if((Split-Path $release -Parent) -ne (Join-Path $root 'releases') -or (Split-Path $release -Leaf) -notmatch '^[a-f0-9]{40}$'){throw 'Managed release outside selected workspace.'}
if((@($WebPort,$ApiPort,$DatabasePort) -join ',') -ne $(if($root -eq 'D:\ASSIGN'){'20770,20771,20872'}else{'46770,46771,46872'})){throw 'Ports outside selected managed workspace.'}
$journal=Join-Path $root 'runtime/service'
$lock=Enter-UnifiedLock (Join-Path $journal 'launcher.lock') 100
if(!$lock){throw 'Managed service startup is still active.'}
$handles=[Collections.Generic.List[object]]::new()
function Capture([int]$ProcessId,[DateTime]$MinTime){
    $p=Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if(!$p){return}
    try{$null=$p.Handle}catch{$p.Dispose();throw}
    if($p.StartTime -lt $MinTime){$p.Dispose();throw 'Process identity predates its managed parent.'}
    $handles.Add($p)
    return $p.StartTime
}
try{
    $processes=@(Get-CimInstance Win32_Process)
    foreach($pair in @(@('Web',$WebPort),@('Api',$ApiPort))){
        $name,$port=$pair
        $listener=PortOwner $port
        $path=Join-Path $journal "$name.json"
        Assert-UnifiedPath $path
        if(!(Test-Path -LiteralPath $path)){
            if($listener){throw "Unrecorded $name listener."}
            continue
        }
        $r=Get-Content -Raw -LiteralPath $path|ConvertFrom-Json
        $top=Get-Process -Id ([int]$r.pid) -ErrorAction SilentlyContinue
        $ours=$top -and $top.StartTime.ToUniversalTime().Ticks.ToString() -eq $r.started
        if(!$ours){
            if($listener){throw "Unverified $name listener."}
            continue
        }
        if($r.repo -ne $release -or $r.port -ne $port -or $r.m2_manifest -cne $RuntimeHash -or ($listener -and !(Owned $listener $r))){
            throw "Active $name ownership mismatch."
        }
        $wrapper=$processes|Where-Object ProcessId -eq $top.Id|Select-Object -First 1
        $expected=Join-Path $release 'scripts\preview.ps1'
        if(!$wrapper -or $wrapper.ExecutablePath -notmatch '(?i)\\(?:powershell|pwsh)\.exe$' -or
           !$wrapper.CommandLine -or $wrapper.CommandLine.IndexOf($expected,[StringComparison]::OrdinalIgnoreCase) -lt 0){
            throw "Active $name launcher identity mismatch."
        }
        $queue=[Collections.Generic.Queue[object]]::new()
        $queue.Enqueue(@{id=[int]$top.Id; started=$top.StartTime})
        while($queue.Count){
            $entry=$queue.Dequeue()
            $actualStart=Capture $entry.id $entry.started
            if($actualStart){
                foreach($descendant in ($processes|Where-Object ParentProcessId -eq $entry.id)){
                    if($descendant.CreationDate -ge $actualStart){
                        $queue.Enqueue(@{id=[int]$descendant.ProcessId; started=$actualStart})
                    }
                }
            }
        }
    }
    for($i=$handles.Count-1;$i -ge 0;$i--){
        $p=$handles[$i]
        if(!$p.HasExited){try{$p.Kill()}catch [InvalidOperationException]{if(!$p.HasExited){throw}}}
        if(!$p.WaitForExit(5000)){throw 'Verified process did not stop.'}
    }
    $deadline=[DateTime]::UtcNow.AddSeconds(5)
    do{
        $listeners=@([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners().Port)
        if($WebPort -notin $listeners -and $ApiPort -notin $listeners){break}
        Start-Sleep -Milliseconds 200
    }while([DateTime]::UtcNow -lt $deadline)
    if($WebPort -in $listeners -or $ApiPort -in $listeners){throw 'An unexpected application listener remains.'}
    $dbScript=Join-Path $release 'scripts/unified-postgres.ps1'
    if(!(Select-String -Path $dbScript -SimpleMatch "'Stop'" -Quiet)){
        $dbScript=Join-Path $PSScriptRoot 'unified-postgres.ps1'
    }
    & $dbScript -Action Stop -WorkspaceRoot $root -PgBin (Join-Path $root 'environments/postgresql/bin') -Port $DatabasePort
}finally{
    foreach($p in $handles){$p.Dispose()}
    $lock.Dispose()
}

