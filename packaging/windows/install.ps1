$ErrorActionPreference = "Stop"

$root = $PSScriptRoot
$pluginDirs = @(Get-ChildItem -LiteralPath $root -Filter "*.lrplugin" -Directory)
if ($pluginDirs.Count -ne 1) {
    throw "Expected exactly one .lrplugin folder next to install.ps1, found $($pluginDirs.Count)."
}
$src = $pluginDirs[0].FullName
$name = $pluginDirs[0].Name

$engine = Join-Path $src "NegativeCutter\NegativeCutter.exe"
if (-not (Test-Path -LiteralPath $engine -PathType Leaf)) {
    throw "Engine executable missing: $engine"
}

function Assert-Manifest([string]$PluginRoot) {
    $manifest = Join-Path $PluginRoot "RELEASE-MANIFEST.sha256"
    if (-not (Test-Path -LiteralPath $manifest -PathType Leaf)) {
        throw "Missing manifest: $manifest"
    }
    $seen = @{}
    foreach ($line in (Get-Content -LiteralPath $manifest -Encoding UTF8)) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        if ($line.StartsWith("link  ")) { throw "Symlink manifest entry is not supported on Windows: $line" }
        if ($line -notmatch '^([0-9a-f]{64})  ([^/].*)$') { throw "Malformed manifest line" }
        $expected = $Matches[1]
        $rel = $Matches[2]
        if ($rel.Contains("..")) { throw "Unsafe manifest path: $rel" }
        $full = Join-Path $PluginRoot ($rel.Replace('/', '\'))
        if (-not (Test-Path -LiteralPath $full -PathType Leaf)) { throw "Missing payload file: $rel" }
        $actual = (Get-FileHash -LiteralPath $full -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actual -ne $expected) { throw "Checksum mismatch: $rel" }
        $seen[$rel] = $true
    }
    $actualFiles = @(Get-ChildItem -LiteralPath $PluginRoot -Recurse -File -Force |
        Where-Object { $_.FullName -ne $manifest } |
        ForEach-Object { $_.FullName.Substring($PluginRoot.Length + 1).Replace('\', '/') })
    if ($actualFiles.Count -ne $seen.Count) { throw "Manifest file count mismatch" }
    foreach ($f in $actualFiles) {
        if (-not $seen.ContainsKey($f)) { throw "Unlisted file in payload: $f" }
    }
}

Assert-Manifest $src

if ($env:NEGATIVECUTTER_MODULES_DIR) {
    $modulesDir = $env:NEGATIVECUTTER_MODULES_DIR
} else {
    $modulesDir = Join-Path $env:APPDATA "Adobe\Lightroom\Modules"
}
New-Item -ItemType Directory -Force -Path $modulesDir | Out-Null

$target = Join-Path $modulesDir $name
$incoming = Join-Path $modulesDir (".$name.incoming-" + $PID)
$backup = Join-Path $modulesDir (".$name.backup-" + $PID)

try {
    if (Test-Path -LiteralPath $incoming) { Remove-Item -LiteralPath $incoming -Recurse -Force }
    Copy-Item -LiteralPath $src -Destination $incoming -Recurse -Force
    Assert-Manifest $incoming
    if (Test-Path -LiteralPath $target) {
        Move-Item -LiteralPath $target -Destination $backup
    }
    Move-Item -LiteralPath $incoming -Destination $target
    if (Test-Path -LiteralPath $backup) { Remove-Item -LiteralPath $backup -Recurse -Force }
} catch {
    if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Recurse -Force }
    if (Test-Path -LiteralPath $backup) { Move-Item -LiteralPath $backup -Destination $target }
    throw
} finally {
    if (Test-Path -LiteralPath $incoming) { Remove-Item -LiteralPath $incoming -Recurse -Force }
}

Write-Host "Installed $name to $target"
