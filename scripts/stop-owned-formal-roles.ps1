# Internal role control: invoked by the DB drain holder, which keeps the table and advisory fences open.
[CmdletBinding()]param([Parameter(Mandatory)][ValidatePattern('^[a-f0-9]{40}$')][string]$ExpectedSha,[switch]$AllowMissing)
$ErrorActionPreference='Stop'
if ($env:ASSIGN_CUTOVER_DRAIN -ne 'held'){throw 'The database drain controller is required'}
$root='D:\ASSIGN';$repo=Join-Path "$root\releases" $ExpectedSha
$lib="$root\qa\m181\cutover-library.ps1"
if ((Get-FileHash -LiteralPath $lib).Hash -ne 'A9E89FD9D4212A5A3682926AEB725D2F67227651C13EB1D8659929AB798581B7'){throw 'Unverified role controller'}
. $lib
$captured=@()
try {
    foreach($pair in @(@('Web',20770),@('Api',20771))){
        $name=$pair[0];$port=[int]$pair[1];$r=Doc "$root\runtime\service\$name.json"
        $listeners=@(Get-NetTCPConnection -State Listen -ErrorAction Stop|Where-Object LocalPort -eq $port)
        $recordProcess=Get-Process -Id $r.pid -ErrorAction SilentlyContinue
        if($AllowMissing -and !$listeners.Count -and !$recordProcess){continue}
        $ids=@(Role $name $port $repo ([bool]$AllowMissing))
        $proc=Get-CimInstance Win32_Process -Filter ("ProcessId="+[int]$r.pid)
        $expected=(Join-Path $repo 'scripts\preview.ps1')
        if($proc.CommandLine.IndexOf($expected,[StringComparison]::OrdinalIgnoreCase) -lt 0 -or $proc.ExecutablePath -notmatch '(?i)\\(?:powershell|pwsh)\.exe$'){throw 'Role launcher path mismatch'}
        $held=@()
        foreach($idn in $ids){$p=Get-Process -Id $idn -ErrorAction Stop;$null=$p.Handle;$held+=$p}
        $captured+=@{name=$name;port=$port;ids=$ids;handles=$held}
    }
    foreach($role in $captured){
        $again=@(Role $role.name $role.port $repo ([bool]$AllowMissing))
        if (($role.ids -join ',') -cne ($again -join ',')){throw 'Role owner changed'}
    }
    foreach($role in $captured){
        foreach($p in $role.handles){
            if(!$p.HasExited){try{$p.Kill()}catch [InvalidOperationException]{if(!$p.HasExited){throw}}}
            if(!$p.WaitForExit(5000)){throw 'Only the originally verified process may be stopped'}
        }
        if($role.port -in @([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners().Port)){throw 'Listener remains after owned stop'}
    }
}finally{foreach($role in $captured){foreach($p in $role.handles){$p.Dispose()}}}
