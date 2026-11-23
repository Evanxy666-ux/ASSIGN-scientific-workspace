# Compatibility entry point for the original Windows Worker. The service owner configures
# the interpreter. Scientific nodes pass a fixed module and a vector of arguments.
$ErrorActionPreference = 'Stop'
$interpreter = $env:ASSIGN_RDKIT_PYTHON
if (-not $interpreter -or -not [IO.Path]::IsPathRooted($interpreter) -or -not (Test-Path -LiteralPath $interpreter -PathType Leaf)) {
    throw 'LOCAL_RDKIT_ENVIRONMENT_REQUIRED'
}
if ($args.Count -eq 0) { throw 'SCIENTIFIC_MODULE_REQUIRED' }
& $interpreter @args
exit $LASTEXITCODE
