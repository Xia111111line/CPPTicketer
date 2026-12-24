[CmdletBinding()]
param(
    [ValidateRange(1, 65535)]
    [int]$Port = 5000,
    [switch]$NoBrowser
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$stateFile = Join-Path $projectRoot 'webui\.cppticketer.state.json'
$logsDir = Join-Path $projectRoot 'webui\logs'
$outLog = Join-Path $logsDir 'server.out.log'
$errLog = Join-Path $logsDir 'server.err.log'
$baseUrl = "http://127.0.0.1:$Port"

function Test-CPPticketerHealth {
    param([string]$Url)
    try {
        $status = Invoke-RestMethod -Uri "$Url/api/status" -TimeoutSec 2
        return $status.status -eq 'ok'
    }
    catch {
        return $false
    }
}

function Open-CPPticketerBrowser {
    param([string]$Url)
    if ($NoBrowser) {
        return
    }
    try {
        Start-Process -FilePath $Url | Out-Null
        Write-Host "Browser opened: $Url"
    }
    catch {
        Write-Host "Open this address in your browser: $Url"
    }
}

if (-not (Test-Path -LiteralPath $python)) {
    [Console]::Error.WriteLine("Virtual environment not found: $python")
    [Console]::Error.WriteLine('Follow the install steps in DEPLOYMENT.md first.')
    exit 1
}

if (Test-Path -LiteralPath $stateFile) {
    try {
        $state = Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json
        $existing = Get-Process -Id ([int]$state.pid) -ErrorAction SilentlyContinue
        $existingUrl = [string]$state.url
        if ($existing -and (Test-CPPticketerHealth -Url $existingUrl)) {
            Write-Host "CPPticketer is already running: $existingUrl (PID $($state.pid))"
            Open-CPPticketerBrowser -Url $existingUrl
            exit 0
        }
    }
    catch {
        # A stale or damaged state file is safe to replace.
    }
    Remove-Item -LiteralPath $stateFile -Force -ErrorAction SilentlyContinue
}

if (Test-CPPticketerHealth -Url $baseUrl) {
    Write-Host "A service is already responding at $baseUrl; not starting another instance."
    Open-CPPticketerBrowser -Url $baseUrl
    exit 0
}

New-Item -ItemType Directory -Force -Path $logsDir | Out-Null
$process = Start-Process -FilePath $python -ArgumentList @('webui_server.py', '--host', '127.0.0.1', '--port', "$Port") -WorkingDirectory $projectRoot -RedirectStandardOutput $outLog -RedirectStandardError $errLog -WindowStyle Hidden -PassThru

$state = [ordered]@{
    pid = $process.Id
    port = $Port
    url = $baseUrl
    started_at = (Get-Date).ToString('s')
}
$state | ConvertTo-Json | Set-Content -LiteralPath $stateFile -Encoding UTF8

for ($attempt = 0; $attempt -lt 30; $attempt++) {
    Start-Sleep -Milliseconds 500
    if (Test-CPPticketerHealth -Url $baseUrl) {
        Write-Host "CPPticketer started: $baseUrl"
        Write-Host "Server PID: $($process.Id)"
        Write-Host "Output log: $outLog"
        Write-Host "Error log: $errLog"
        Open-CPPticketerBrowser -Url $baseUrl
        exit 0
    }
    if ($process.HasExited) {
        break
    }
}

if (-not $process.HasExited) {
    Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
}
Remove-Item -LiteralPath $stateFile -Force -ErrorAction SilentlyContinue

[Console]::Error.WriteLine("CPPticketer failed to start. Error log: $errLog")
if (Test-Path -LiteralPath $errLog) {
    Get-Content -LiteralPath $errLog -Tail 30 | ForEach-Object { [Console]::Error.WriteLine($_) }
}
exit 1
