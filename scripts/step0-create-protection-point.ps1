#requires -Version 5.1
[CmdletBinding(SupportsShouldProcess=$true)]
param()
$ErrorActionPreference='Stop'
if($PSCmdlet.ShouldProcess('ASSIGN 20872, 40872, 43772 and the selected local evidence roots','Create and verify a new read-only source backup')){
    & 'D:\ASSIGN\environments\platform\Scripts\python.exe' -B (Join-Path $PSScriptRoot 'unified_ops_protection.py') --capture
    if($LASTEXITCODE -ne 0){throw 'ASSIGN protection point failed; consult the terminal and retain incomplete files.'}
}
