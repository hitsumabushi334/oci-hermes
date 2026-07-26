[CmdletBinding()]
param(
    [string]$HermesHome = 'C:\Users\issho\AppData\Local\hermes',
    [string]$SourcePlugin = (
        Join-Path $PSScriptRoot '..\cursor\provider-plugin\cursor'
    ),
    [ValidateSet('', 'after-plugin-swap')]
    [string]$TestFailurePoint = ''
)

$ErrorActionPreference = 'Stop'

function Split-WindowsCommandLine {
    param([string]$CommandLine)
    $arguments = @()
    foreach ($match in [regex]::Matches($CommandLine, '"([^"]*)"|(\S+)')) {
        if ($match.Groups[1].Success) {
            $arguments += $match.Groups[1].Value
        }
        else {
            $arguments += $match.Groups[2].Value
        }
    }
    return $arguments
}

function Test-LegacyPythonCommand {
    param(
        [string]$ProcessName,
        [string]$CommandLine,
        [string]$ScriptPath
    )
    if (
        -not $ScriptPath -or
        $ProcessName -notmatch '^python(?:w)?\.exe$'
    ) {
        return $false
    }
    $arguments = @(Split-WindowsCommandLine -CommandLine $CommandLine)
    if ($arguments.Count -lt 2) {
        return $false
    }
    $index = 1
    $singleFlags = @('-B', '-E', '-I', '-O', '-OO', '-P', '-q', '-s', '-S', '-u', '-v')
    while ($index -lt $arguments.Count) {
        $argument = $arguments[$index]
        if ($argument -in $singleFlags) {
            $index += 1
            continue
        }
        if ($argument -in @('-W', '-X')) {
            $index += 2
            continue
        }
        if ($argument -match '^-(?:W|X).+') {
            $index += 1
            continue
        }
        if ($argument.StartsWith('-')) {
            return $false
        }
        break
    }
    if ($index -ge $arguments.Count) {
        return $false
    }
    try {
        $candidate = [IO.Path]::GetFullPath($arguments[$index])
    }
    catch {
        return $false
    }
    return $candidate.Equals($ScriptPath, [StringComparison]::OrdinalIgnoreCase)
}

$timestamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$homeResolved = (Resolve-Path -LiteralPath $HermesHome).Path.TrimEnd('\')
$sourceResolved = (Resolve-Path -LiteralPath $SourcePlugin).Path.TrimEnd('\')
$pluginParent = Join-Path $homeResolved 'plugins\model-providers'
$target = Join-Path $pluginParent 'cursor'
$temporary = Join-Path $pluginParent "cursor.installing.$([guid]::NewGuid().ToString('N'))"
$snapshot = Join-Path $homeResolved (
    "state-snapshots\cursor-direct-$timestamp-$([guid]::NewGuid().ToString('N'))"
)
$envPath = Join-Path $homeResolved '.env'
$configPath = Join-Path $homeResolved 'config.yaml'
$sha256 = [Security.Cryptography.SHA256]::Create()
try {
    $homeHashBytes = $sha256.ComputeHash(
        [Text.Encoding]::UTF8.GetBytes($homeResolved.ToLowerInvariant())
    )
}
finally {
    $sha256.Dispose()
}
$homeHash = [BitConverter]::ToString($homeHashBytes).Replace('-', '')
$installMutex = [Threading.Mutex]::new(
    $false,
    "Local\HermesCursorDirectInstall-$homeHash"
)
$installMutexAcquired = $false
try {
    $installMutexAcquired = $installMutex.WaitOne(0)
}
catch [Threading.AbandonedMutexException] {
    $installMutexAcquired = $true
}
if (-not $installMutexAcquired) {
    $installMutex.Dispose()
    throw 'Another Cursor Direct installation is already running'
}

try {
if (-not $target.StartsWith($homeResolved + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Refusing plugin target outside Hermes home'
}
if (-not (Test-Path -LiteralPath (Join-Path $sourceResolved 'plugin.yaml') -PathType Leaf)) {
    throw 'Cursor Direct source manifest is missing'
}
if (-not (Test-Path -LiteralPath (Join-Path $sourceResolved 'runtime\dist\cursor-direct-bridge.mjs') -PathType Leaf)) {
    throw 'Cursor Direct bundle is missing'
}
if (-not (Test-Path -LiteralPath $envPath -PathType Leaf)) {
    throw 'Hermes .env is missing'
}
if (-not (Test-Path -LiteralPath $configPath -PathType Leaf)) {
    throw 'Hermes config.yaml is missing'
}

$manifest = Get-Content -LiteralPath (Join-Path $sourceResolved 'plugin.yaml') -Raw -Encoding utf8
if ($manifest -notmatch '(?m)^version:\s*2\.0\.0\s*$') {
    throw 'Cursor Direct plugin version is not 2.0.0'
}

$envLines = @(Get-Content -LiteralPath $envPath -Encoding utf8)
$envValues = @{}
foreach ($line in $envLines) {
    if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$') {
        $envValues[$matches[1]] = $matches[2].Trim().Trim('"').Trim("'")
    }
}

$localKeyFile = $envValues['HERMES_CURSOR_DIRECT_KEY_FILE']
if (-not $localKeyFile) {
    $localKeyFile = $envValues['HERMES_CURSOR_ADAPTER_KEY_FILE']
}
$apiKeyFile = $envValues['CURSOR_API_KEY_FILE']
$accessTokenFile = $envValues['CURSOR_ACCESS_TOKEN_FILE']
$refreshTokenFile = $envValues['CURSOR_REFRESH_TOKEN_FILE']
$credentialFile = if ($apiKeyFile) { $apiKeyFile } else { $accessTokenFile }
if (-not $localKeyFile -or -not $credentialFile) {
    throw 'Existing Cursor key file paths are unavailable for migration'
}
$localKeyFile = [Environment]::ExpandEnvironmentVariables($localKeyFile)
$credentialFile = [Environment]::ExpandEnvironmentVariables($credentialFile)
if (-not [IO.Path]::IsPathRooted($localKeyFile)) {
    $localKeyFile = Join-Path $homeResolved $localKeyFile
}
if (-not [IO.Path]::IsPathRooted($credentialFile)) {
    $credentialFile = Join-Path $homeResolved $credentialFile
}
if (-not (Test-Path -LiteralPath $localKeyFile -PathType Leaf)) {
    throw 'Local bridge key file is missing'
}
if (-not (Test-Path -LiteralPath $credentialFile -PathType Leaf)) {
    throw 'Cursor credential file is missing'
}
$localKey = (Get-Content -LiteralPath $localKeyFile -Raw -Encoding utf8).Trim()
$cursorCredential = (Get-Content -LiteralPath $credentialFile -Raw -Encoding utf8).Trim()
if (-not $localKey -or -not $cursorCredential) {
    throw 'A required Cursor credential file is empty'
}
# OMP exchanges opaque Cursor API keys before AgentService calls. JWTs are
# already short-lived access tokens and may use a separate refresh-token file.
$credentialIsApiKey = [bool]$apiKeyFile -or ($cursorCredential.Split('.').Count -ne 3)
if ($credentialIsApiKey) {
    $apiKeyFile = $credentialFile
    $accessTokenFile = $null
    $refreshTokenFile = $null
}
else {
    $accessTokenFile = $credentialFile
    if ($refreshTokenFile) {
        $refreshTokenFile = [Environment]::ExpandEnvironmentVariables($refreshTokenFile)
        if (-not [IO.Path]::IsPathRooted($refreshTokenFile)) {
            $refreshTokenFile = Join-Path $homeResolved $refreshTokenFile
        }
        if (-not (Test-Path -LiteralPath $refreshTokenFile -PathType Leaf)) {
            throw 'Cursor refresh token file is missing'
        }
    }
}

$configLines = @(Get-Content -LiteralPath $configPath -Encoding utf8)
$insideCursor = $false
$configuredLocalKey = $null
foreach ($line in $configLines) {
    if ($line -match '^\s{2}cursor:\s*$') {
        $insideCursor = $true
        continue
    }
    if ($insideCursor -and $line -match '^\s{2}\S') {
        $insideCursor = $false
    }
    if ($insideCursor -and $line -match '^\s{4}api_key:\s*(.*)$') {
        $configuredLocalKey = $matches[1].Trim().Trim('"').Trim("'")
        break
    }
}
if ($configuredLocalKey -and $configuredLocalKey -cne $localKey) {
    throw 'Hermes cursor provider key does not match the local bridge key file'
}

$legacyScriptPath = $null
$legacyScriptValue = $envValues['HERMES_CURSOR_ADAPTER_SCRIPT']
if ($legacyScriptValue) {
    $legacyScriptPath = [Environment]::ExpandEnvironmentVariables($legacyScriptValue)
    if (-not [IO.Path]::IsPathRooted($legacyScriptPath)) {
        $legacyScriptPath = Join-Path $homeResolved $legacyScriptPath
    }
    $legacyScriptPath = [IO.Path]::GetFullPath($legacyScriptPath)
}

$directPort = 8764
$configuredPort = $envValues['HERMES_CURSOR_DIRECT_PORT']
if ($configuredPort) {
    $parsedPort = 0
    if (
        -not [int]::TryParse($configuredPort, [ref]$parsedPort) -or
        $parsedPort -lt 1 -or
        $parsedPort -gt 65535
    ) {
        throw 'Configured Cursor Direct port is invalid'
    }
    $directPort = $parsedPort
}
$currentListeners = @(
    Get-NetTCPConnection -State Listen -LocalPort $directPort -ErrorAction SilentlyContinue
)
foreach ($listener in $currentListeners) {
    $process = Get-CimInstance Win32_Process -Filter (
        "ProcessId=$($listener.OwningProcess)"
    ) -ErrorAction Stop
    $commandLine = [string]$process.CommandLine
    $isOwnedDirect = (
        $commandLine.IndexOf(
            'cursor-direct-bridge.mjs',
            [StringComparison]::OrdinalIgnoreCase
        ) -ge 0 -and
        $commandLine.IndexOf(
            $target,
            [StringComparison]::OrdinalIgnoreCase
        ) -ge 0
    )
    $isOwnedLegacy = Test-LegacyPythonCommand `
        -ProcessName $process.Name `
        -CommandLine $commandLine `
        -ScriptPath $legacyScriptPath
    if (-not $isOwnedDirect -and -not $isOwnedLegacy) {
        throw "Refusing to stop a foreign listener on port $directPort"
    }
    Stop-Process -Id $listener.OwningProcess -Force -ErrorAction Stop
}
if ($currentListeners.Count -gt 0) {
    for ($attempt = 0; $attempt -lt 50; $attempt += 1) {
        $remaining = @(
            Get-NetTCPConnection -State Listen -LocalPort $directPort -ErrorAction SilentlyContinue
        )
        if ($remaining.Count -eq 0) {
            break
        }
        Start-Sleep -Milliseconds 100
    }
    if ($remaining.Count -ne 0) {
        throw 'Cursor Direct listener did not stop before installation'
    }
}

New-Item -ItemType Directory -Path $snapshot -Force | Out-Null
New-Item -ItemType Directory -Path $temporary -Force | Out-Null
$envBackup = Join-Path $snapshot '.env.before'
Copy-Item -LiteralPath $envPath -Destination $envBackup -Force
$hadPlugin = Test-Path -LiteralPath $target
$oldPluginSnapshot = Join-Path $snapshot 'cursor-plugin-old'
$movedLegacy = @()

try {
    foreach ($file in Get-ChildItem -LiteralPath $sourceResolved -Recurse -File) {
        $relative = $file.FullName.Substring($sourceResolved.Length + 1)
        $parts = $relative -split '[\\/]'
        if (
            $parts -contains 'node_modules' -or
            $parts -contains '__pycache__' -or
            $file.Extension -in @('.pyc', '.log')
        ) {
            continue
        }
        $destination = Join-Path $temporary $relative
        New-Item -ItemType Directory -Path (Split-Path $destination -Parent) -Force | Out-Null
        Copy-Item -LiteralPath $file.FullName -Destination $destination -Force
    }

    if ($hadPlugin) {
        Move-Item -LiteralPath $target -Destination $oldPluginSnapshot
    }

    $legacyTargets = @(
        (Join-Path $homeResolved 'hooks\cursor-proxy-supervisor'),
        (Join-Path $homeResolved 'provider_availability.py'),
        (Join-Path $homeResolved 'timeout_contract.py')
    )
    foreach ($legacy in $legacyTargets) {
        if (Test-Path -LiteralPath $legacy) {
            $resolvedLegacy = (Resolve-Path -LiteralPath $legacy).Path
            if (-not $resolvedLegacy.StartsWith($homeResolved + '\', [StringComparison]::OrdinalIgnoreCase)) {
                throw 'Refusing legacy target outside Hermes home'
            }
            $legacySnapshot = Join-Path $snapshot (Split-Path $resolvedLegacy -Leaf)
            Move-Item -LiteralPath $resolvedLegacy -Destination $legacySnapshot
            $movedLegacy += [pscustomobject]@{
                Source = $resolvedLegacy
                Snapshot = $legacySnapshot
            }
        }
    }

    Move-Item -LiteralPath $temporary -Destination $target
    if ($TestFailurePoint -eq 'after-plugin-swap') {
        throw 'CURSOR_DIRECT_TEST_FAILURE_AFTER_PLUGIN_SWAP'
    }

    $managedKeys = @(
        'CURSOR_AGENT_BIN',
        'CURSOR_API_KEY_FILE',
        'HERMES_CURSOR_ADAPTER_AUTOSTART',
        'HERMES_CURSOR_ADAPTER_BASE_URL',
        'HERMES_CURSOR_ADAPTER_KEY',
        'HERMES_CURSOR_ADAPTER_KEY_FILE',
        'HERMES_CURSOR_ADAPTER_SCRIPT',
        'HERMES_CURSOR_PROXY_BASE_URL',
        'HERMES_CURSOR_DIRECT_AUTOSTART',
        'HERMES_CURSOR_DIRECT_NODE',
        'HERMES_CURSOR_DIRECT_HOST',
        'HERMES_CURSOR_DIRECT_PORT',
        'HERMES_CURSOR_DIRECT_KEY_FILE',
        'CURSOR_ACCESS_TOKEN_FILE',
        'CURSOR_REFRESH_TOKEN_FILE',
        'HERMES_CURSOR_DIRECT_DIAGNOSTICS_FILE'
    )
    $kept = @(
        $envLines | Where-Object {
            if ($_ -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=') {
                return $matches[1] -notin $managedKeys
            }
            return $true
        }
    )
    $diagnosticsFile = Join-Path $homeResolved 'logs\cursor-direct.jsonl'
    $credentialLines = if ($credentialIsApiKey) {
        @("CURSOR_API_KEY_FILE=$apiKeyFile")
    }
    else {
        @("CURSOR_ACCESS_TOKEN_FILE=$accessTokenFile")
        if ($refreshTokenFile) {
            @("CURSOR_REFRESH_TOKEN_FILE=$refreshTokenFile")
        }
    }
    $newLines = @(
        $kept
        ''
        '# Cursor Direct Provider (OMP AgentService bridge)'
        'HERMES_CURSOR_DIRECT_AUTOSTART=true'
        'HERMES_CURSOR_DIRECT_NODE=node'
        'HERMES_CURSOR_DIRECT_HOST=127.0.0.1'
        'HERMES_CURSOR_DIRECT_PORT=8764'
        "HERMES_CURSOR_DIRECT_KEY_FILE=$localKeyFile"
        $credentialLines
        "HERMES_CURSOR_DIRECT_DIAGNOSTICS_FILE=$diagnosticsFile"
    )
    $envTemporary = Join-Path $homeResolved ".env.cursor-direct.$([guid]::NewGuid().ToString('N')).tmp"
    [IO.File]::WriteAllLines($envTemporary, $newLines, [Text.UTF8Encoding]::new($false))
    Move-Item -LiteralPath $envTemporary -Destination $envPath -Force
}
catch {
    $installFailure = $_
    $rollbackErrors = @()
    try {
        if (Test-Path -LiteralPath $temporary) {
            Remove-Item -LiteralPath $temporary -Recurse -Force
        }
        if ($envTemporary -and (Test-Path -LiteralPath $envTemporary)) {
            Remove-Item -LiteralPath $envTemporary -Force
        }
    }
    catch {
        $rollbackErrors += 'temporary'
    }
    try {
        if (Test-Path -LiteralPath $oldPluginSnapshot) {
            if (Test-Path -LiteralPath $target) {
                Remove-Item -LiteralPath $target -Recurse -Force
            }
            Move-Item -LiteralPath $oldPluginSnapshot -Destination $target
        }
        elseif (-not $hadPlugin -and (Test-Path -LiteralPath $target)) {
            Remove-Item -LiteralPath $target -Recurse -Force
        }
    }
    catch {
        $rollbackErrors += 'plugin'
    }
    foreach ($entry in $movedLegacy) {
        try {
            if (
                (Test-Path -LiteralPath $entry.Snapshot) -and
                -not (Test-Path -LiteralPath $entry.Source)
            ) {
                Move-Item -LiteralPath $entry.Snapshot -Destination $entry.Source
            }
        }
        catch {
            $rollbackErrors += 'legacy'
        }
    }
    try {
        $envRollback = Join-Path $homeResolved ".env.rollback.$([guid]::NewGuid().ToString('N')).tmp"
        Copy-Item -LiteralPath $envBackup -Destination $envRollback -Force
        Move-Item -LiteralPath $envRollback -Destination $envPath -Force
    }
    catch {
        $rollbackErrors += 'env'
    }
    if ($rollbackErrors.Count -gt 0) {
        throw "Cursor Direct install failed and rollback was incomplete: $($rollbackErrors -join ',')"
    }
    throw $installFailure
}

[pscustomobject]@{
    Status = 'installed'
    PluginVersion = '2.0.0'
    LegacyRuntimeActive = $false
    CredentialsMigratedByPath = $true
    Snapshot = $snapshot
} | ConvertTo-Json
}
finally {
    if ($installMutexAcquired) {
        $installMutex.ReleaseMutex()
    }
    $installMutex.Dispose()
}
