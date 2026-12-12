#requires -Version 5.1
[CmdletBinding(SupportsShouldProcess=$true)]
param([Parameter(Mandatory)][string]$ProtectionPoint,[string]$ReleaseSha,[ValidateSet('restore','apply-extension','check-extension','roundtrip')][string]$Action='restore')
$ErrorActionPreference='Stop'
if($PSCmdlet.ShouldProcess('ASSIGN isolated PostgreSQL 127.0.0.1:45872',$Action)){
    if($Action -eq 'roundtrip'){
        if($ReleaseSha -cnotmatch '^[0-9a-f]{40}$'){throw 'Exact frozen SHA is required'}
        & 'D:\ASSIGN\environments\platform\Scripts\python.exe' -B (Join-Path $PSScriptRoot 'verify_same_data_roundtrip.py') --protection $ProtectionPoint --sha $ReleaseSha
    }else{
    & 'D:\ASSIGN\environments\platform\Scripts\python.exe' -B (Join-Path $PSScriptRoot 'unified_ops_replica.py') $Action --proof $ProtectionPoint
    }
    if($LASTEXITCODE -ne 0){throw 'Replica verification failed. Keep files and inspect the first error.'}
}
