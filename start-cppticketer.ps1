[CmdletBinding()]
param(
    [ValidateRange(1, 65535)][int]$Port = 5000,
    [switch]$NoBrowser,
    [switch]$NoPause
)

$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$stateFile = Join-Path $projectRoot 'webui\.cppticketer.state.json'
$logsDir = Join-Path $projectRoot 'webui\logs'
$outLog = Join-Path $logsDir 'server.out.log'
$errLog = Join-Path $logsDir 'server.err.log'
$baseUrl = "http://127.0.0.1:$Port"

function Get-CPPticketerHealth {
    param([string]$Url)
    try {
        $status = Invoke-RestMethod -Uri "$Url/api/status" -TimeoutSec 2 -MaximumRedirection 0
        if ($status.service -eq 'CPPTicketer' -and $status.status -eq 'ok') { return $status }
    } catch { return $null }
}

function Complete-CPPticketerLaunch {
    param([string]$Url)
    Write-Host "CPPticketer: $Url"
    if (-not $NoBrowser) {
        try { Start-Process -FilePath $Url | Out-Null }
        catch { Write-Host "Open this address in your browser: $Url" }
    }
    if (-not $NoPause) {
        Write-Host 'The server will keep running in the background. Use stop-cppticketer.cmd to stop it.'
        [void](Read-Host 'Press Enter to exit the launcher')
    }
}

if (-not (Test-Path -LiteralPath $python)) {
    throw "Virtual environment not found. Follow DEPLOYMENT.md first."
}
if (Test-Path -LiteralPath $stateFile) {
    $state = Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json
    $existingUrl = "http://127.0.0.1:$([int]$state.port)"
    $existing = Get-Process -Id ([int]$state.pid) -ErrorAction SilentlyContinue
    if ($existing) {
        $health = Get-CPPticketerHealth -Url $existingUrl
        if ($health -and $state.instance_id -and $health.instance_id -eq $state.instance_id) {
            Complete-CPPticketerLaunch -Url $existingUrl
            exit 0
        }
        throw "A previous launch is still active or cannot be verified. Check its console before restarting."
    }
}
if (Get-CPPticketerHealth -Url $baseUrl) {
    throw "Port $Port is already used by another CPPTicketer instance."
}
New-Item -ItemType Directory -Force -Path $logsDir | Out-Null
$key = [Guid]::NewGuid().ToString('N') + [Guid]::NewGuid().ToString('N')
$instance = [Guid]::NewGuid().ToString('N')
$env:CPP_LAUNCHER_ID = $instance
$env:CPP_LAUNCHER_KEY = $key
try {
    $process = Start-Process -FilePath $python -ArgumentList @('webui_server.py', '--host', '127.0.0.1', '--port', "$Port") -WorkingDirectory $projectRoot -RedirectStandardOutput $outLog -RedirectStandardError $errLog -WindowStyle Hidden -PassThru
} finally {
    Remove-Item -LiteralPath Env:\CPP_LAUNCHER_ID, Env:\CPP_LAUNCHER_KEY -ErrorAction SilentlyContinue
}
$started = $process.StartTime.ToUniversalTime().Ticks.ToString()
for ($attempt = 0; $attempt -lt 45; $attempt++) {
    Start-Sleep -Milliseconds 350
    if ($process.HasExited) { break }
    $health = Get-CPPticketerHealth -Url $baseUrl
    if ($health -and $health.instance_id -eq $instance -and (-not $process.HasExited)) {
        $state = [ordered]@{
            pid = $process.Id
            started_ticks = $started
            port = $Port
            server_pid = $health.pid
            instance_id = $health.instance_id
            shutdown_key = $key
        }
        $pending = "$stateFile.$instance.tmp"
        $state | ConvertTo-Json | Set-Content -LiteralPath $pending -Encoding UTF8
        Move-Item -LiteralPath $pending -Destination $stateFile -Force
        Complete-CPPticketerLaunch -Url $baseUrl
        exit 0
    }
}
if (-not $process.HasExited) {
    Write-Warning "Startup timed out. Check PID $($process.Id) and $errLog before attempting another launch."
}
if (Test-Path -LiteralPath $errLog) { Get-Content -LiteralPath $errLog -Tail 20 }
throw "Unable to verify startup. Log: $errLog"
