param(
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 8787,
    [switch]$NoPoller
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"
$appDir = Split-Path -Parent $PSScriptRoot
$env:PYTHONPATH = $appDir

$argsList = @("-m", "engine.cli", "serve", "--host", $BindHost, "--port", "$Port")
if ($NoPoller) {
    $argsList += "--no-poller"
}

Push-Location $appDir
try {
    & python @argsList
}
finally {
    Pop-Location
}
