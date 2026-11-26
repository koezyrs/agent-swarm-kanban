param(
    [int]$LocalPort = 8787
)

$ErrorActionPreference = "Stop"
$tailscale = (Get-Command tailscale -ErrorAction Stop).Source

Write-Host "Current Tailscale Serve status BEFORE adding Agent Swarm:"
& $tailscale serve status

$statusJson = & $tailscale status --json | ConvertFrom-Json
$dnsName = ([string]$statusJson.Self.DNSName).TrimEnd(".")

Write-Host ""
Write-Host "Exposing http://127.0.0.1:$LocalPort over Tailscale HTTPS (port 443) without touching existing services..."
$httpsOutput = & $tailscale serve --bg --https=443 "http://127.0.0.1:$LocalPort" 2>&1
$httpsRc = $LASTEXITCODE

if ($httpsRc -eq 0) {
    Write-Host "SUCCESS: Agent Swarm PWA is now reachable on your tailnet at:"
    Write-Host "  https://$dnsName"
}
else {
    Write-Warning "HTTPS serve failed ($httpsRc): $httpsOutput"
    Write-Host "Falling back to tailnet-only HTTP on port $LocalPort (enable MagicDNS + HTTPS Certificates in Tailscale Admin DNS for PWA Add to Home Screen)..."
    & $tailscale serve --bg --http=$LocalPort "http://127.0.0.1:$LocalPort"
    Write-Host "Reachable on your tailnet at: http://$($dnsName):$LocalPort"
}

Write-Host ""
Write-Host "Current Tailscale Serve status AFTER:"
& $tailscale serve status
