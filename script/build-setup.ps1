[CmdletBinding()]
param(
    # Reuse dist\git-relay.exe as-is instead of rebuilding it first.
    [switch]$SkipExe
)

# Builds dist\git-relay-setup-<version>.exe from dist\git-relay.exe.
# Requires Inno Setup 6 (winget install JRSoftware.InnoSetup). Kept ASCII-only
# on purpose: Windows PowerShell 5.1 reads a BOM-less script as ANSI.

$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = Split-Path -Parent $scriptDir
Set-Location $root

$dist = Join-Path $root "dist"
$appExe = Join-Path $dist "git-relay.exe"
$iss = Join-Path $root "packaging\git-relay.iss"

if (-not $SkipExe) {
    & (Join-Path $scriptDir "build-exe.ps1")
}

if (-not (Test-Path $appExe)) {
    throw "dist\git-relay.exe not found. Run script\build-exe.ps1 first, or drop -SkipExe."
}

$versionFile = Join-Path $root "src\relay_common.py"
$match = Select-String -Path $versionFile -Pattern '^VERSION\s*=\s*"([^"]+)"' | Select-Object -First 1
if (-not $match) {
    throw "Cannot find VERSION in src\relay_common.py"
}
$version = $match.Matches[0].Groups[1].Value

function Find-Compiler {
    $candidates = @()
    if ($env:INNO_SETUP) { $candidates += $env:INNO_SETUP }
    $candidates += (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6")
    foreach ($base in @(${env:ProgramFiles(x86)}, $env:ProgramFiles)) {
        if ($base) { $candidates += (Join-Path $base "Inno Setup 6") }
    }
    foreach ($dir in $candidates) {
        $exe = Join-Path $dir "ISCC.exe"
        if (Test-Path $exe) { return $exe }
    }
    $onPath = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($onPath) { return $onPath.Source }
    return $null
}

$iscc = Find-Compiler
if (-not $iscc) {
    throw "Inno Setup 6 not found. Install it with: winget install --id JRSoftware.InnoSetup`nOr set INNO_SETUP to its folder."
}

# The .iss resolves its paths relative to its own directory.
Push-Location (Split-Path -Parent $iss)
try {
    Write-Host "[setup] Compiling installer for git-relay $version"
    & $iscc "/Qp" "git-relay.iss" "/DVersion=$version"
    if ($LASTEXITCODE -ne 0) {
        throw "Inno Setup failed with exit code $LASTEXITCODE"
    }
} finally {
    Pop-Location
}

$setup = Join-Path $dist "git-relay-setup-$version.exe"
if (-not (Test-Path $setup)) {
    throw "Compiler reported success but $setup is missing"
}

# Keep only the current installer after a successful compile.
$oldInstallers = Get-ChildItem -LiteralPath $dist -Filter "git-relay-setup-*.exe" -File |
    Where-Object { $_.FullName -ne $setup }
foreach ($oldInstaller in $oldInstallers) {
    try {
        Remove-Item -LiteralPath $oldInstaller.FullName -Force -ErrorAction Stop
    } catch {
        Write-Warning ("Could not remove old installer {0}: {1}" -f $oldInstaller.Name, $_.Exception.Message)
    }
}

Write-Host ""
Write-Host "[setup] Done:"
Write-Host "  $setup"
Write-Host ("  ({0:N1} MB)" -f ((Get-Item $setup).Length / 1MB))
