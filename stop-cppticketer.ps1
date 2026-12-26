[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$stateFile = Join-Path $PSScriptRoot 'webui\.cppticketer.state.json'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $stateFile)) {
    Write-Host 'No managed instance. For a foreground server press Ctrl+C in its terminal.'
    exit 0
}
$state = Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json
$server = Get-Process -Id ([int]$state.pid) -ErrorAction SilentlyContinue
if (-not $server) {
    Remove-Item -LiteralPath $stateFile
    Write-Host 'Removed stale state file.'
    exit 0
}
if ($server.Path -ne $python -or -not $state.shutdown_key -or
    $server.StartTime.ToUniversalTime().Ticks.ToString() -ne $state.started_ticks) {
    throw 'PID, start time or launcher identity did not match. No process was stopped.'
}
$url = "http://127.0.0.1:$([int]$state.port)"
$health = Invoke-RestMethod -Uri "$url/api/status" -TimeoutSec 3 -MaximumRedirection 0
if ($health.service -ne 'CPPTicketer' -or $health.instance_id -ne $state.instance_id -or $health.pid -ne $state.server_pid) {
    throw 'Service identity did not match. No process was stopped.'
}
$headers = @{ 'X-Launcher-Key' = [string]$state.shutdown_key }
$reply = Invoke-RestMethod -Method Post -Uri "$url/api/shutdown" -Headers $headers -TimeoutSec 5 -MaximumRedirection 0
if (-not $reply.success -or -not $server.WaitForExit(30000)) {
    throw 'Could not confirm shutdown. The state file was kept. Inspect worker status before restarting.'
}
Remove-Item -LiteralPath $stateFile
Write-Host "CPPticketer stopped: $url"
