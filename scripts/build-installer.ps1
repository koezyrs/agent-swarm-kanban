<#
.SYNOPSIS
  Build the Agent Swarm Windows installer: build\installer\out\AgentSwarm-Setup-<version>.exe

.DESCRIPTION
  1. Builds the web app (pnpm build) unless -SkipWeb.
  2. Unpacks the official Python embeddable package into the stage folder and installs
     PyYAML, Pillow, pywebview and pystray into it (needs the same Python minor version here).
  3. Copies the app (engine, prompts, built-in config, web/dist, scripts, assets).
  4. Compiles installer\AgentSwarm.iss with Inno Setup. When Inno Setup is not installed,
     a copy is downloaded into .tools\inno (nothing is installed system-wide).
#>
param(
    [string]$Version = "",
    [string]$PythonVersion = "3.14.8",
    [string]$InnoVersion = "6.7.4",
    [switch]$SkipWeb
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$root = Split-Path -Parent $PSScriptRoot
$build = Join-Path $root "build\installer"
$cache = Join-Path $build "cache"
$stage = Join-Path $build "stage"
$out = Join-Path $build "out"
$app = Join-Path $stage "app"
$py = Join-Path $stage "python"

function Step([string]$text) { Write-Host "==> $text" -ForegroundColor Cyan }

if (-not $Version) {
    $init = Get-Content (Join-Path $root "engine\__init__.py") -Raw
    if ($init -match '__version__\s*=\s*"([^"]+)"') { $Version = $Matches[1] } else { throw "No __version__ in engine/__init__.py" }
}
$Version = $Version.TrimStart("v")
Step "Agent Swarm $Version (Python $PythonVersion)"

$pyMinor = ($PythonVersion -split "\.")[0..1] -join "."
$hostMinor = (& python -c "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')").Trim()
if ($hostMinor -ne $pyMinor) {
    throw "This machine runs Python $hostMinor but the installer bundles $pyMinor. Install Python $pyMinor or pass -PythonVersion."
}

New-Item -ItemType Directory -Force $cache, $out | Out-Null
if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
New-Item -ItemType Directory -Force $app, $py | Out-Null

# 1. Web app
if (-not $SkipWeb) {
    Step "Building the web app"
    Push-Location (Join-Path $root "web")
    try {
        & pnpm install --frozen-lockfile
        if ($LASTEXITCODE -ne 0) { throw "pnpm install failed" }
        & pnpm build
        if ($LASTEXITCODE -ne 0) { throw "pnpm build failed" }
    } finally { Pop-Location }
}
if (-not (Test-Path (Join-Path $root "web\dist\index.html"))) { throw "web\dist is missing: run without -SkipWeb" }

# 2. Python (packages are installed with this machine's Python, checked above to be the same minor version)
$zipName = "python-$PythonVersion-embed-amd64.zip"
$zip = Join-Path $cache $zipName
if (-not (Test-Path $zip)) {
    Step "Downloading $zipName"
    Invoke-WebRequest "https://www.python.org/ftp/python/$PythonVersion/$zipName" -OutFile $zip
}
Step "Unpacking Python"
Expand-Archive $zip -DestinationPath $py -Force
$pth = Get-ChildItem $py -Filter "python*._pth" | Select-Object -First 1
if (-not $pth) { throw "No ._pth file in the embeddable package" }
$zipStd = (Get-ChildItem $py -Filter "python*.zip" | Select-Object -First 1).Name
# Standard library, the package folder, the app folder, and site (for .pth files of packages).
Set-Content -Path $pth.FullName -Encoding ascii -Value @($zipStd, ".", "Lib\site-packages", "..\app", "import site")

Step "Installing Python packages"
$site = Join-Path $py "Lib\site-packages"
& python -m pip install --disable-pip-version-check --no-warn-script-location --no-compile `
    --target $site --prefer-binary `
    "PyYAML>=6.0" "Pillow>=10.0" "pywebview>=6.0" "pystray>=0.19"
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
Get-ChildItem $site -Directory -Filter "bin" | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

# 3. App files
Step "Copying the app"
foreach ($dir in @("engine", "prompts", "assets", "scripts")) {
    Copy-Item -Recurse (Join-Path $root $dir) (Join-Path $app $dir)
}
New-Item -ItemType Directory -Force (Join-Path $app "config"), (Join-Path $app "web") | Out-Null
Copy-Item -Recurse (Join-Path $root "config\defaults") (Join-Path $app "config\defaults")
Copy-Item (Join-Path $root "config\studio.example.yaml") (Join-Path $app "config")
Copy-Item -Recurse (Join-Path $root "web\dist") (Join-Path $app "web\dist")
Copy-Item (Join-Path $root "LICENSE"), (Join-Path $root "README.md") $app
Get-ChildItem $app -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force
# The installed app reports this version when it checks GitHub for updates.
$initFile = Join-Path $app "engine\__init__.py"
(Get-Content $initFile -Raw) -replace '__version__\s*=\s*"[^"]+"', "__version__ = `"$Version`"" | Set-Content $initFile -NoNewline -Encoding utf8
Set-Content -Path (Join-Path $stage "hq.cmd") -Encoding ascii -Value @(
    "@echo off",
    "rem Agent Swarm command line (hq doctor, hq status, hq import-data <old folder>, ...)",
    "set PYTHONUTF8=1",
    "`"%~dp0python\python.exe`" -m engine.cli %*"
)

Step "Checking the bundled Python"
& (Join-Path $py "python.exe") -c "import engine.desktop, engine.server, yaml, PIL, webview, pystray; print('imports ok')"
if ($LASTEXITCODE -ne 0) { throw "The bundled Python cannot import the app" }

# 4. Inno Setup
$iscc = @(
    (Join-Path $root ".tools\inno\ISCC.exe"),
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) {
    Step "Downloading Inno Setup $InnoVersion into .tools\inno"
    $isExe = Join-Path $cache "innosetup.exe"
    $innoTag = "is-" + $InnoVersion.Replace(".", "_")
    Invoke-WebRequest "https://github.com/jrsoftware/issrc/releases/download/$innoTag/innosetup-$InnoVersion.exe" -OutFile $isExe
    $innoDir = Join-Path $root ".tools\inno"
    Start-Process $isExe -ArgumentList @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER", "/PORTABLE=1", "/NOICONS", "/DIR=`"$innoDir`"") -Wait
    $iscc = Join-Path $innoDir "ISCC.exe"
    if (-not (Test-Path $iscc)) { throw "Inno Setup could not be set up in $innoDir" }
}

Step "Compiling the installer"
& $iscc /Q "/DAppVersion=$Version" "/DStageDir=$stage" "/DOutputDir=$out" (Join-Path $root "installer\AgentSwarm.iss")
if ($LASTEXITCODE -ne 0) { throw "ISCC failed" }

$setup = Join-Path $out "AgentSwarm-Setup-$Version.exe"
$mb = [math]::Round((Get-Item $setup).Length / 1MB, 1)
Step "Done: $setup ($mb MB)"
