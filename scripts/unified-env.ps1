function Assert-UnifiedPath {
    param([Parameter(Mandatory)][string]$Path)
    $item = [IO.Path]::GetFullPath($Path)
    while ($item) {
        try {
            $attrs = [IO.File]::GetAttributes($item)
            if ($attrs -band [IO.FileAttributes]::ReparsePoint) {
                throw 'Indirect unified runtime path rejected.'
            }
        } catch {
            $reason = $_.Exception.GetBaseException()
            if ($reason -isnot [IO.FileNotFoundException] -and $reason -isnot [IO.DirectoryNotFoundException]) { throw }
        }
        $item = [IO.Path]::GetDirectoryName($item)
    }
}

function Set-UnifiedEnvironment {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$WorkspaceRoot)
    if (![IO.Path]::IsPathRooted($WorkspaceRoot)) { throw 'An absolute development workspace is required.' }
    $workspace = [IO.Path]::GetFullPath($WorkspaceRoot).TrimEnd('\','/')
    if ($workspace -eq [IO.Path]::GetPathRoot($workspace).TrimEnd('\','/') -or $workspace -match '^\\\\') {
        throw 'Use a dedicated local workspace.'
    }
    $cache = Join-Path $workspace 'cache'
    $locations = [ordered]@{
        PIP_CACHE_DIR='pip'; npm_config_cache='npm'; HF_HOME='huggingface'; TORCH_HOME='torch';
        PLAYWRIGHT_BROWSERS_PATH='playwright'; TEMP='temp'; TMP='temp'; TMPDIR='temp';
        XDG_CACHE_HOME='xdg'; MPLCONFIGDIR='matplotlib'; PYTHONPYCACHEPREFIX='pycache'
    }
    foreach ($name in $locations.Keys) {
        $path = Join-Path $cache $locations[$name]
        Assert-UnifiedPath $path
        [IO.Directory]::CreateDirectory($path) | Out-Null
        [Environment]::SetEnvironmentVariable($name,$path,'Process')
    }
    $keys = @($locations.Keys)
    $pass = @($env:WSLENV -split ':' | Where-Object { $_ -and (($_ -split '/')[0] -notin $keys) })
    $env:WSLENV = (@($pass) + @($keys | ForEach-Object { "$_/p" })) -join ':'
    $env:PIP_DISABLE_PIP_VERSION_CHECK='1'
    $env:NEXT_TELEMETRY_DISABLED='1'
    $env:PYTHONDONTWRITEBYTECODE='1'
    return $workspace
}
