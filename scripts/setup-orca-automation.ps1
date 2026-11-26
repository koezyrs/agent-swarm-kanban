param(
    [string]$Name = "Agent-HQ Loop Tick",
    [string]$Schedule = "*/5 * * * *",
    [string]$Provider = "claude",
    [Parameter(Mandatory = $true)][string]$ProjectRepo,
    [switch]$Enable
)

$ErrorActionPreference = "Stop"
$orca = $env:ORCA_CLI_COMMAND
if (-not $orca) {
    $orca = (Get-Command orca -ErrorAction Stop).Source
}

$precheckCmd = "python -m engine.precheck"
$prompt = "Run ``python -m engine.cli tick`` in $(Split-Path -Parent $PSScriptRoot) and report a 1-line summary of dispatched/collected/polled/blocked tasks."

$argsList = @(
    "automations", "create",
    "--name", $Name,
    "--trigger", $Schedule,
    "--precheck", $precheckCmd,
    "--prompt", $prompt,
    "--provider", $Provider,
    "--repo", $ProjectRepo,
    "--json"
)
if (-not $Enable) {
    $argsList += "--disabled"
}

& $orca @argsList
