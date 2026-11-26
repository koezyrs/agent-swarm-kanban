param(
    [string]$TaskName = "AgentHQ-Server",
    [switch]$Unregister
)

$ErrorActionPreference = "Stop"

if ($Unregister) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Unregistered scheduled task '$TaskName'."
    exit 0
}

$appDir = Split-Path -Parent $PSScriptRoot
$scriptPath = Join-Path $PSScriptRoot "start-server.ps1"
$pwsh = (Get-Command pwsh -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source)
if (-not $pwsh) {
    $pwsh = (Get-Command powershell).Source
}

$action = New-ScheduledTaskAction -Execute $pwsh -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$scriptPath`"" -WorkingDirectory $appDir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Days 365)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Description "Agent Swarm Loop Engineering Control Center" -Force | Out-Null
Write-Host "Registered Windows Scheduled Task '$TaskName' (runs at logon for $env:USERNAME)."
