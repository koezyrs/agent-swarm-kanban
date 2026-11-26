param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$CliArgs
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONPATH = $PSScriptRoot

Push-Location $PSScriptRoot
try {
    & python -m engine.cli @CliArgs
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
