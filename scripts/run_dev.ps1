<#
.SYNOPSIS
    Launch both the FastAPI backend (127.0.0.1:8000) and Vite frontend (127.0.0.1:5173).
#>
param(
    [switch]$OpenBrowser
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
$env:PYTHONPATH = $null

$PythonCandidates = @(
    $env:LOCAL_AGENT_PYTHON,
    (Join-Path $RepoRoot '.venv\Scripts\python.exe'),
    (Join-Path $RepoRoot 'venv\Scripts\python.exe'),
    $(if ($env:VIRTUAL_ENV) { Join-Path $env:VIRTUAL_ENV 'Scripts\python.exe' })
) | Where-Object { $_ -and (Test-Path $_) }

$Python = $PythonCandidates | Select-Object -First 1
if (-not $Python) {
    $Python = 'python'
}

Write-Host "Starting backend with $Python on http://127.0.0.1:8000 ..." -ForegroundColor Cyan
$BackendProc = Start-Process -FilePath $Python `
    -ArgumentList '-m', 'uvicorn', 'backend.main:app', '--host', '127.0.0.1', '--port', '8000' `
    -WorkingDirectory $RepoRoot `
    -NoNewWindow `
    -PassThru

if ($OpenBrowser) {
    Start-Process 'http://127.0.0.1:5173' | Out-Null
}

try {
    Write-Host 'Starting frontend on http://127.0.0.1:5173 (Ctrl+C to stop both) ...' -ForegroundColor Cyan
    Push-Location (Join-Path $RepoRoot 'frontend')
    & npm run dev -- --host 127.0.0.1 --port 5173
}
finally {
    Pop-Location -ErrorAction SilentlyContinue
    if ($BackendProc -and -not $BackendProc.HasExited) {
        Write-Host 'Stopping backend...' -ForegroundColor Yellow
        Stop-Process -Id $BackendProc.Id -Force -ErrorAction SilentlyContinue
    }
}
