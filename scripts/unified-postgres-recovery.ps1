# Caller holds the managed cluster operation lock and has validated the data path.
function Repair-ReusedPostmasterPid([string]$Data,[string]$Runtime){
    $file=Join-Path $Data 'postmaster.pid'
    if((Listening) -or !(Test-Path -LiteralPath $file -PathType Leaf)){return}
    $original=[IO.File]::ReadAllBytes($file)
    $first=([Text.Encoding]::ASCII.GetString($original) -split '\r?\n',2)[0].Trim()
    $oldPid=0
    if(![int]::TryParse($first,[ref]$oldPid) -or $oldPid -le 0){return}
    $occupant=Get-Process -Id $oldPid -ErrorAction SilentlyContinue
    if(!$occupant -or $occupant.ProcessName -match '(?i)^postgres(?:\.exe)?$'){return}
    $postgres=@(Get-CimInstance -ClassName Win32_Process -Filter "Name='postgres.exe'" -ErrorAction Stop)
    foreach($entry in $postgres){
        if(!$entry.CommandLine -or $entry.CommandLine.Replace('/','\').IndexOf($Data.Replace('/','\'),[StringComparison]::OrdinalIgnoreCase) -ge 0){return}
    }
    $backup=Join-Path $Runtime ('stale-postmaster-'+[DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffffffZ')+'.pid')
    $stream=[IO.File]::Open($backup,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try{$stream.Write($original,0,$original.Length);$stream.Flush($true)}finally{$stream.Dispose()}
    $current=Get-Process -Id $oldPid -ErrorAction SilentlyContinue
    if(!$current -or $current.ProcessName -match '(?i)^postgres(?:\.exe)?$' -or (Listening)){return}
    if([Convert]::ToBase64String([IO.File]::ReadAllBytes($file)) -cne [Convert]::ToBase64String($original)){return}
    [IO.File]::Delete($file)
    Write-Output "Backed up stale PostgreSQL PID file to $backup."
}

