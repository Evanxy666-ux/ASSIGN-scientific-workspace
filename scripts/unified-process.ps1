# Shared direct-path Windows process ownership and launcher locking.
function Enter-UnifiedLock([string]$Path,[int]$WaitSeconds=0){
    Assert-UnifiedPath $Path
    $deadline=[DateTime]::UtcNow.AddSeconds($WaitSeconds)
    do{
        $stream=[IO.File]::Open($Path,[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::ReadWrite)
        try{$stream.Lock(0,1);return $stream}
        catch [IO.IOException]{$stream.Dispose()}
        if([DateTime]::UtcNow -ge $deadline){return $null}
        Start-Sleep -Milliseconds 250
    }while($true)
}
function Get-UnifiedListeners([int]$Number){
    if(-not ($Number -in @([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners().Port))){return}
    Get-NetTCPConnection -State Listen -LocalPort $Number -ErrorAction Stop
}
function PortOwner([int]$Number){
    $listeners=@(Get-UnifiedListeners $Number)
    $owners=@($listeners | Select-Object -ExpandProperty OwningProcess -Unique)
    if($owners.Count -gt 1 -or @($listeners|Where-Object LocalAddress -ne '127.0.0.1').Count){throw "Unexpected listener binding on port $Number."}
    if($owners.Count){return [int]$owners[0]}
    return 0
}
function Owned([int]$Listener,$Record){
    $top=Get-Process -Id ([int]$Record.pid) -ErrorAction SilentlyContinue
    if(!$top -or $top.StartTime.ToUniversalTime().Ticks.ToString() -ne $Record.started){return $false}
    for($i=0;$i -lt 10 -and $Listener -gt 0;$i++){
        if($Listener -eq $top.Id){return $true}
        $processInfo=Get-CimInstance -ClassName Win32_Process -Filter "ProcessId=$Listener"
        if(!$processInfo){return $false}
        $Listener=[int]$processInfo.ParentProcessId
    }
    return $false
}


function Stop-UnifiedProcess($Process){
    if($Process.HasExited){return}
    try{$Process.Kill()}
    catch{
        $reason=$_.Exception.GetBaseException()
        $exitRace=$reason -is [InvalidOperationException] -or (
            $reason -is [ComponentModel.Win32Exception] -and $reason.NativeErrorCode -eq 5)
        if($exitRace -and $Process.WaitForExit(5000)){return}
        throw
    }
    if(!$Process.WaitForExit(5000)){throw 'Verified process did not stop.'}
}
