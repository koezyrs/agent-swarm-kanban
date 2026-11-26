<#
.SYNOPSIS
  Point every Unity Editor of the current Windows user at a Unity Accelerator.

.DESCRIPTION
  Sets the global Editor preference "Preferences > Asset Pipeline > Unity Accelerator"
  (EditorPrefs CacheServer2Mode / CacheServer2IPAddress) in the registry. Projects whose
  EditorSettings use m_CacheServerMode: 0 ("Use global settings") then import through the
  Accelerator, including batchmode runs started by agents in Orca worktrees. Each worktree
  keeps its own Library folder; only import results are shared through the cache, so
  parallel editors stay safe.

  Close running Unity Editors first: an open Editor may write its own prefs back on exit.

.PARAMETER Endpoint
  Accelerator address as host:port. Default 127.0.0.1:10443, the port the Windows
  installer opens. Plain (non-TLS) clients work there while ProtobufTLSRequired is false
  in unity-accelerator.cfg.

.PARAMETER Disable
  Turn the global Accelerator preference off again.
#>
param(
    [string]$Endpoint = "127.0.0.1:10443",
    [switch]$Disable
)

$ErrorActionPreference = "Stop"

# EditorPrefs are stored as "<key>_h<djb2-xor hash of key>".
function Get-EditorPrefName([string]$Key) {
    # Note: the literal 0xFFFFFFFF is Int32 -1 in PowerShell, so spell out the mask.
    [uint64]$mask = 4294967295
    [uint64]$h = 5381
    foreach ($b in [Text.Encoding]::UTF8.GetBytes($Key)) {
        $h = (($h * [uint64]33) -bxor [uint64]$b) -band $mask
    }
    return "{0}_h{1}" -f $Key, $h
}

$regPath = "HKCU:\Software\Unity Technologies\Unity Editor 5.x"
$modeName = Get-EditorPrefName "CacheServer2Mode"     # CacheServer2Mode_h2556075229
$ipName = Get-EditorPrefName "CacheServer2IPAddress"  # CacheServer2IPAddress_h2809335089

# Unity enum CacheServer2Mode: Enabled = 0, Disabled = 1.
$mode = if ($Disable) { 1 } else { 0 }

if (-not $Disable) {
    $hostPart, $portPart = $Endpoint.Split(":", 2)
    if (-not $portPart) { $portPart = "10080" }
    $reachable = Test-NetConnection -ComputerName $hostPart -Port ([int]$portPart) -InformationLevel Quiet -WarningAction SilentlyContinue
    if (-not $reachable) {
        throw "Unity Accelerator is not reachable at $Endpoint. Install/start it first."
    }
}

if (-not (Test-Path $regPath)) { New-Item -Path $regPath -Force | Out-Null }
New-ItemProperty -Path $regPath -Name $modeName -PropertyType DWord -Value $mode -Force | Out-Null
if (-not $Disable) {
    # Unity stores EditorPrefs strings as null-terminated UTF-8 bytes.
    $bytes = [Text.Encoding]::UTF8.GetBytes($Endpoint) + [byte]0
    New-ItemProperty -Path $regPath -Name $ipName -PropertyType Binary -Value $bytes -Force | Out-Null
}

$state = if ($Disable) { "disabled" } else { "enabled -> $Endpoint" }
Write-Output "Unity Accelerator global preference $state"
Write-Output "  $modeName = $mode"
if (-not $Disable) { Write-Output "  $ipName = $Endpoint" }
