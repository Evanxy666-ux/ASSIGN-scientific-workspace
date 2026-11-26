function Set-M2ReleaseEnvironment([string]$fileDigest,[string]$root,[string]$repo) {
    if ($fileDigest -cnotmatch '^[0-9a-f]{64}$') { throw 'A pinned M2 runtime manifest digest is required.' }
    $file=Join-Path $root ("runtime/m2-releases/"+$fileDigest+".json")
    Assert-UnifiedPath $file
    $bytes=[IO.File]::ReadAllBytes($file)
    if ($bytes.Length -gt 8192) {throw 'M2 release manifest exceeds its limit.'}
    $alg=[Security.Cryptography.SHA256]::Create()
    try { $hash=[BitConverter]::ToString($alg.ComputeHash($bytes)).Replace('-','').ToLowerInvariant() } finally {$alg.Dispose()}
    if ($hash -cne $fileDigest) {throw 'M2 release manifest hash mismatch.'}
    $cfg=[Text.Encoding]::UTF8.GetString($bytes)|ConvertFrom-Json
    $keys=@('contract','release_sha','profile','provider_relative_path','provider_sha256')
    $actual=@($cfg.psobject.Properties.Name)
    if($actual.Count -ne $keys.Count -or (Compare-Object $actual $keys)){throw 'Invalid M2 release manifest fields.'}
    if($cfg.contract -cne 'ASSIGN_M2_LOCAL_RUNTIME_V1' -or $cfg.release_sha -cnotmatch '^[a-f0-9]{40}$' -or $cfg.profile -cnotin @('formal','product') -or $cfg.provider_sha256 -cnotmatch '^[a-f0-9]{64}$'){throw 'Invalid M2 local release identity or scope.'}
    $releasePath=[IO.Path]::GetFullPath((Join-Path $root ("releases/"+$cfg.release_sha)))
    if($releasePath -ne [IO.Path]::GetFullPath($repo)){throw 'M2 runtime manifest refers to a different release.'}
    $head=& git -C $repo rev-parse --verify HEAD
    if($LASTEXITCODE -ne 0 -or $head -cne $cfg.release_sha){throw 'M2 running source does not match the frozen release.'}
    $relative=$cfg.provider_relative_path
    if($relative -isnot [string] -or $relative -cnotmatch '^(?:qa/m2/|runtime/)(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_.-]+\.json$'){throw 'Invalid M2 local D2 input-provider reference.'}
    $provider=Join-Path $root $relative
    Assert-UnifiedPath $provider
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $provider).Hash -ine $cfg.provider_sha256){throw 'M2 input-provider manifest has changed.'}
    $env:ASSIGN_RELEASE_SHA=$cfg.release_sha
    $env:ASSIGN_M2_VALIDATION_PROFILE=$cfg.profile
    $env:ASSIGN_M2_D2_INPUT_PROVIDER=$provider
    $env:ASSIGN_M2_D2_INPUT_PROVIDER_SHA256=$cfg.provider_sha256
}

