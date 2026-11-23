[CmdletBinding()]
param([Parameter(Mandatory)][string]$OutputRoot)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'unified-env.ps1')
Assert-UnifiedPath $OutputRoot
$run = Join-Path $OutputRoot ('runtime-path-tests-' + [Guid]::NewGuid().ToString('N'))
$normal = Join-Path $run 'normal'
$alias = Join-Path $run 'linked'
[IO.Directory]::CreateDirectory($normal) | Out-Null
New-Item -ItemType Junction -Path $alias -Target $normal | Out-Null
$result = @()
foreach ($relative in @('linked','linked/runtime/service/Api.json','linked/runtime/postgres/data/pg_hba.conf','linked/runtime/artifacts/.assign-cpu-instance')) {
    try {
        Assert-UnifiedPath (Join-Path $run $relative)
        throw 'Expected indirect path rejection'
    } catch {
        if ($_.Exception.Message -ne 'Indirect unified runtime path rejected.') { throw }
        $result += [PSCustomObject]@{ relative=$relative; disposition='rejected' }
    }
}
Assert-UnifiedPath (Join-Path $normal 'runtime/service/Api.json')
if ((Get-ChildItem -Force -LiteralPath $normal | Measure-Object).Count) { throw 'Path checks unexpectedly created a file.' }
[PSCustomObject]@{result='PASS'; regular_path='accepted'; checked=$result} | ConvertTo-Json -Depth 3
