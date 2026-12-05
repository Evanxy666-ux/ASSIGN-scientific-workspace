#requires -Version 5.1
[CmdletBinding(SupportsShouldProcess=$true)]
param([Parameter(Mandatory)][string]$StagedReceipt)
$ErrorActionPreference='Stop'
if($PSCmdlet.ShouldProcess('Formal ASSIGN application, port 20770','Switch to the isolated-verified release')){
    & 'D:\ASSIGN\environments\platform\Scripts\python.exe' -B (Join-Path $PSScriptRoot 'switch_unified_release.py') publish --staged $StagedReceipt
    if($LASTEXITCODE -ne 0){throw 'Application switch stopped; preserve the journal and current data.'}
}
