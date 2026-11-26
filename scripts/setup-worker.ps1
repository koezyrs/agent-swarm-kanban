<#
.SYNOPSIS
  Check that this PC can work as an Agent Swarm worker machine, then print how to pair it.

.DESCRIPTION
  Run on the worker PC (not on the main machine). It only checks and prints; it changes
  nothing. A worker needs:
    - Orca, running as a server (`orca serve`) and paired with the main machine
    - git and Git LFS, with read/write access to the GitLab server
    - the Unity editor versions the projects use (Hub default install path)
    - the agent CLIs listed for it in config/machines.yaml, logged in
    - free disk (about 8 GB per Unity task worktree) and 32 GB RAM for 3 Unity tasks

  Orca puts task worktrees under %USERPROFILE%\orca\workspaces by default; move that
  folder to a large drive in Orca's settings when C: is small.

.PARAMETER GitLabUrl
  Optional. A repository URL to test git access with, e.g. https://git.example.com/team/game.git

.PARAMETER UnityVersions
  Unity editor versions the projects use.

.PARAMETER MainUrl
  Optional. The main machine's agent API (agent_api.url in config/machines.yaml), e.g. http://192.168.1.10:8788
#>
param(
    [string]$GitLabUrl = "",
    [string[]]$UnityVersions = @("6000.2.7f2"),
    [string]$MainUrl = ""
)

$ErrorActionPreference = "Continue"
$problems = 0

function Report([string]$name, [bool]$ok, [string]$detail) {
    $mark = if ($ok) { "OK  " } else { "FAIL" }
    if (-not $ok) { $script:problems++ }
    Write-Output ("[{0}] {1,-22} {2}" -f $mark, $name, $detail)
}

function Find-Command([string[]]$names) {
    foreach ($n in $names) {
        $c = Get-Command $n -ErrorAction SilentlyContinue
        if ($c) { return $c.Source }
    }
    return $null
}

# Orca
$orca = Find-Command @("orca")
if (-not $orca) {
    $candidate = Join-Path $env:LOCALAPPDATA "Programs\orca\resources\bin\orca.exe"
    if (Test-Path $candidate) { $orca = $candidate }
}
Report "Orca CLI" ([bool]$orca) ($(if ($orca) { $orca } else { "install Orca from https://onorca.dev" }))

# git + LFS
$git = Find-Command @("git")
Report "git" ([bool]$git) ($(if ($git) { (git --version) } else { "install Git for Windows" }))
$lfs = if ($git) { git lfs version 2>$null } else { $null }
Report "Git LFS" ([bool]$lfs) ($(if ($lfs) { $lfs } else { "git lfs install" }))
if ($git -and $GitLabUrl) {
    $null = git ls-remote $GitLabUrl HEAD 2>&1
    Report "GitLab access" ($LASTEXITCODE -eq 0) ($(if ($LASTEXITCODE -eq 0) { $GitLabUrl } else { "log in: git ls-remote $GitLabUrl (same GitLab account as the main machine)" }))
}

# Unity
foreach ($v in $UnityVersions) {
    $exe = "C:\Program Files\Unity\Hub\Editor\$v\Editor\Unity.exe"
    Report "Unity $v" (Test-Path $exe) ($(if (Test-Path $exe) { $exe } else { "install with Unity Hub (with Android module)" }))
}

# Agent CLIs
foreach ($agent in @(@("claude", "claude"), @("codex", "codex"), @("antigravity", "agy"))) {
    $path = Find-Command @($agent[1])
    $detail = if ($path) { $path } else { "not installed (fine if machines.yaml does not list $($agent[0]))" }
    Write-Output ("[{0}] {1,-22} {2}" -f $(if ($path) { "OK  " } else { "--  " }), "agent $($agent[0])", $detail)
}

# Resources
$ramGb = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB)
Report "RAM" ($ramGb -ge 16) "$ramGb GB (about 8 GB per Unity task)"
Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Free -gt 0 } | ForEach-Object {
    Write-Output ("[info] drive {0}: {1,6:N0} GB free" -f $_.Name, ($_.Free / 1GB))
}

# Main machine's agent API
if ($MainUrl) {
try {
    $uri = [Uri]$MainUrl
    $tcp = Test-NetConnection $uri.Host -Port $uri.Port -WarningAction SilentlyContinue
    Report "Agent Swarm agent API" ([bool]$tcp.TcpTestSucceeded) ($(if ($tcp.TcpTestSucceeded) { $MainUrl } else { "cannot reach $MainUrl - start Agent Swarm and allow the port in the main machine's firewall" }))
} catch {
    Report "Agent Swarm agent API" $false "$MainUrl : $_"
}
}

Write-Output ""
if ($problems -gt 0) {
    Write-Output "$problems problem(s) above. Fix them, then run this script again."
} else {
    Write-Output "This PC is ready."
}
Write-Output @"

Next steps:
  1. Keep Orca running as a server:  orca serve   (or start Orca and leave it open)
  2. Print a pairing link:            orca pair
  3. On the main machine:             orca environment add --name <machine-name> --pairing-code "<link>"
  4. Add the machine on the main machine's Machines page (or in config\machines.yaml) (environment, agents, max_running)
  5. Clone every project onto it:     .\hq.ps1 machines clone <machine-name> --destination D:/Work/Project
"@
