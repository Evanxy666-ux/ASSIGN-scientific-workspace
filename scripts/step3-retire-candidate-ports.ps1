#requires -Version 5.1
[CmdletBinding(SupportsShouldProcess=$true)]
param([Parameter(Mandatory)][string]$RetirementReceipt,[switch]$Execute)
$ErrorActionPreference='Stop'
$base='D:\ASSIGN';$qa=Join-Path $base 'qa\m23-formal-20770-acceptance-20261205'
$fp=[IO.Path]::GetFullPath($RetirementReceipt)
if(!$fp.StartsWith($qa+'\',[StringComparison]::OrdinalIgnoreCase)){throw 'Retirement inventory must be stored in the designated acceptance folder.'}
function ReadJson([string]$p){Get-Content -Encoding UTF8 -Raw -LiteralPath $p|ConvertFrom-Json}
function Hash([string]$p){(Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant()}
function TextDigest([string]$s){
    $sha=[Security.Cryptography.SHA256]::Create()
    try{[BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($s))).Replace('-','').ToLowerInvariant()}finally{$sha.Dispose()}
}
$doc=ReadJson $fp;$formal=ReadJson "$base\runtime\service\Web.json"
$release=Split-Path -Leaf $formal.repo
if($release -cne $doc.release_sha -or $release -cnotmatch '^[a-f0-9]{40}$' -or $release -eq '61eeb86908069a29a30bdea959c99208f3e17f8a'){throw 'Formal release mismatch'}
foreach($n in @('V2','V3B','V4','V6','V8')){
    $raw=$doc.gates.$n
    if(!$raw){throw "Missing $n prior to candidate retirement"}
    $gatePath=[IO.Path]::GetFullPath($raw.path)
    if(!$gatePath.StartsWith($qa+'\',[StringComparison]::OrdinalIgnoreCase) -or (Hash $gatePath) -cne $raw.sha256){throw "Unbound $n evidence"}
    $v=ReadJson $gatePath
    if($v.release_sha -cne $release -or $v.environment -ne 'formal' -or $v.status -ne 'PASS' -or $v.gate -ne $n){throw "Formal $n incomplete"}
}
$ownedPorts=@(39770,39771,39773,39774,39775,43770,43771,43774,43775,43776,43777,43778,44770,44771,40872,43772)
function VerifyOwner($row){
    if([int]$row.port -notin $ownedPorts){throw 'Unapproved candidate port'}
    $records=@(Get-NetTCPConnection -State Listen -ErrorAction Stop|Where-Object LocalPort -eq ([int]$row.port))
    if(!$records.Count){return $null}
    foreach($l in $records){if($l.LocalAddress -notin @('127.0.0.1','::1') -or $l.OwningProcess -ne $row.pid){throw 'Unowned listener'}}
    $p=Get-Process -Id $row.pid -ErrorAction Stop;$c=Get-CimInstance Win32_Process -Filter ('ProcessId='+$row.pid)
    if($p.StartTime.ToUniversalTime().Ticks.ToString() -cne [string]$row.start_ticks -or [string]$p.Path -ine [string]$row.executable -or (TextDigest $c.CommandLine) -cne $row.argv_sha256){throw 'PID, executable, command line or birth time changed'}
    $anchor=[IO.Path]::GetFullPath($row.owner_receipt)
    if(!$anchor.StartsWith("$base\qa\m23",[StringComparison]::OrdinalIgnoreCase) -or (Hash $anchor) -cne $row.owner_receipt_sha256){throw 'Unknown owner receipt'}
    # Only accept an explicit receipt field for this precise process and a command rooted in its expected QA/release location.
    $owner=ReadJson $anchor;$cursor=$owner
    foreach($field in @($row.owner_pid_fields)){
        if($field -notmatch '^[A-Za-z0-9_-]+$'){throw 'Unsafe receipt field'}
        $cursor=$cursor.$field
    }
    if([int]$cursor -ne $p.Id){throw 'Candidate ownership receipt does not contain this PID'}
    $prefix=[IO.Path]::GetFullPath($row.owner_root).TrimEnd('\')
    if(!($prefix.StartsWith("$base\qa\m23",[StringComparison]::OrdinalIgnoreCase) -or $prefix.StartsWith("$base\development\m23",[StringComparison]::OrdinalIgnoreCase))){throw 'Owner root outside candidate'}
    if(($c.CommandLine.Replace('/','\')).IndexOf($prefix,[StringComparison]::OrdinalIgnoreCase) -lt 0){throw 'Cannot relate actual executable arguments to candidate data root'}
    $null=$p.Handle;return $p
}
$orig=@($doc.processes);$listed=@($orig|ForEach-Object {[int]$_.port}|Sort-Object -Unique)
if(@(Compare-Object ($ownedPorts|Sort-Object) $listed).Count -gt 0 -or $orig.Count -ne $ownedPorts.Count){throw 'Partial or duplicate candidate inventory'}
$held=@()
try{
    foreach($r in $orig){$p=VerifyOwner $r;$held+=@{row=$r;handle=$p}}
    foreach($row in $held|Where-Object {$_.row.port -in @(40872,43772) -and $_.handle}){
        & "$base\environments\platform\Scripts\python.exe" -B (Join-Path $PSScriptRoot 'verify_retired_candidate_db.py') ([string]$row.row.port) --release $release --preflight
        if($LASTEXITCODE -ne 0){throw 'Candidate scientific watermarks have changed; all existing services are retained'}
    }
    if(!$Execute){Write-Output 'PASS ownership preflight only';return}
    if(!$PSCmdlet.ShouldProcess('Verified, owned candidate listeners after formal acceptance','Retire with original data retained')){return}
    # Stop the web frontends before APIs; databases are gracefully stopped after client reconciliation.
    foreach($entry in $held|Sort-Object {if($_.row.port -in @(43772,40872)){2}elseif($_.row.port -in @(39770,43770,44770)){0}else{1}}){
        $row=$entry.row;$handle=$entry.handle
        if(!$handle){continue}
        $check=VerifyOwner $row;if(!$check){throw 'Owner changed after preflight'};$check.Dispose()
        if($row.port -in @(43772,40872)){
            $cluster=if($row.port -eq 43772){"$base\qa\m23-ab-delivery\science-43772\pgdata"}else{"$base\qa\m23a-reviewed\candidate-39770\pgdata"}
            & "$base\environments\platform\Scripts\python.exe" -B (Join-Path $PSScriptRoot 'verify_retired_candidate_db.py') ([string]$row.port) --release $release
            if($LASTEXITCODE -ne 0){throw 'Database identity, live clients or candidate contents changed'}
            & "$base\environments\postgresql\bin\pg_ctl.exe" stop -D $cluster -m smart -w -t 20
            if($LASTEXITCODE -ne 0){throw 'Graceful database shutdown incomplete'}
        }else{
            # This handle remains bound to the original process even if the PID is reused.
            if(@(Get-CimInstance Win32_Process -Filter ('ParentProcessId='+$row.pid)).Count){throw 'An owned listener has active children; reconcile before retirement'}
            $handle.Kill()
        }
        if(!$handle.WaitForExit(6000)){throw 'Candidate process did not exit'}
        if($row.port -in @([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners().Port)){throw 'Candidate listener remains'}
    }
    $result=@{status='PASS';release_sha=$release;inventory_sha256=(Hash $fp);ports=$ownedPorts;at=[DateTime]::UtcNow.ToString('o')}
    $receipt=Join-Path $qa ('retired-'+[DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffffffZ')+'.json')
    [IO.File]::WriteAllText($receipt,($result|ConvertTo-Json -Depth 5),[Text.UTF8Encoding]::new($false))
    Write-Output $receipt
}finally{foreach($entry in $held){if($entry.handle){$entry.handle.Dispose()}}}
