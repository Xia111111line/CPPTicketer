[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$stateFile = Join-Path $projectRoot 'webui\.cppticketer.state.json'
$venvPrefix = [IO.Path]::GetFullPath((Join-Path $projectRoot '.venv')) + [IO.Path]::DirectorySeparatorChar

function Test-ProjectPython {
    param($Process)
    try {
        $path = [IO.Path]::GetFullPath([string]$Process.Path)
        return $path.StartsWith($venvPrefix, [StringComparison]::OrdinalIgnoreCase)
    }
    catch {
        return $false
    }
}

if (-not (Test-Path -LiteralPath $stateFile)) {
    Write-Host 'State file not found. CPPticketer is not running or was not started by the launcher.'
    exit 0
}

$state = Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json
$serverPid = [int]$state.pid
$url = [string]$state.url
$server = Get-Process -Id $serverPid -ErrorAction SilentlyContinue

if (-not $server) {
    Remove-Item -LiteralPath $stateFile -Force -ErrorAction SilentlyContinue
    Write-Host 'CPPticketer is not running. Removed the stale state file.'
    exit 0
}

if (-not (Test-ProjectPython -Process $server)) {
    [Console]::Error.WriteLine("PID $serverPid is not this project's virtual environment Python; refusing to stop it.")
    exit 1
}

# Stop managed purchase workers through the API before stopping the server.
try {
    $list = Invoke-RestMethod -Uri "$url/api/process/list" -TimeoutSec 3
    foreach ($item in @($list.data)) {
        if ($item.status -eq 'running' -or $item.status -eq 'starting') {
            $body = @{ process_id = $item.id } | ConvertTo-Json -Compress
            Invoke-RestMethod -Method Post -Uri "$url/api/process/stop" -ContentType 'application/json' -Body $body -TimeoutSec 8 | Out-Null
        }
    }
}
catch {
    Write-Host "Could not stop managed workers through the API: $($_.Exception.Message)"
}

# The venv python.exe can be a small launcher with a child interpreter; stop the tree.
$previousErrorAction = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
try {
    & taskkill.exe /PID $serverPid /T /F 2>$null | Out-Null
    $killExit = $LASTEXITCODE
}
catch {
    $killExit = 1
}
finally {
    $ErrorActionPreference = $previousErrorAction
}
if ($killExit -ne 0) {
    try {
        Stop-Process -Id $serverPid -Force -ErrorAction SilentlyContinue
    }
    catch {
        # The final process check below decides whether stopping succeeded.
    }
}

for ($attempt = 0; $attempt -lt 20; $attempt++) {
    if (-not (Get-Process -Id $serverPid -ErrorAction SilentlyContinue)) {
        break
    }
    Start-Sleep -Milliseconds 250
}

if (Get-Process -Id $serverPid -ErrorAction SilentlyContinue) {
    [Console]::Error.WriteLine("Failed to stop server PID $serverPid. Keeping the state file; close any CPPticketer worker first or terminate the process manually.")
    exit 1
}

Remove-Item -LiteralPath $stateFile -Force -ErrorAction SilentlyContinue
Write-Host "CPPticketer stopped: $url"
