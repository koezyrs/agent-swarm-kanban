# Start the Agent Swarm desktop app (window + tray icon) from a source checkout.
# Needs: pip install -e .[desktop]
param(
    [switch]$Minimized
)

$appDir = Split-Path -Parent $PSScriptRoot
$env:PYTHONPATH = $appDir
$python = (Get-Command python -ErrorAction Stop).Source
$pythonw = Join-Path (Split-Path -Parent $python) "pythonw.exe"
$runner = if (Test-Path $pythonw) { $pythonw } else { $python }

$argsList = @("-m", "engine.desktop")
if ($Minimized) {
    $argsList += "--minimized"
}
Start-Process -FilePath $runner -ArgumentList $argsList -WorkingDirectory $appDir
