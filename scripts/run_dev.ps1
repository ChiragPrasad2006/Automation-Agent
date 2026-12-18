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

function Get-DotEnvValue([string]$Key) {
    $DotEnv = Join-Path $RepoRoot '.env'
    if (-not (Test-Path $DotEnv)) { return $null }
    foreach ($Raw in Get-Content $DotEnv -ErrorAction SilentlyContinue) {
        $Line = $Raw.Trim()
        if (-not $Line -or $Line.StartsWith('#')) { continue }
        $Idx = $Line.IndexOf('=')
        if ($Idx -lt 1) { continue }
        if ($Line.Substring(0, $Idx).Trim() -ne $Key) { continue }
        $Val = $Line.Substring($Idx + 1).Trim().Trim('"').Trim("'")
        if ($Val) { return $Val }
    }
    return $null
}

$EnvPython = if ($env:LOCAL_AGENT_PYTHON) { $env:LOCAL_AGENT_PYTHON } else { Get-DotEnvValue 'LOCAL_AGENT_PYTHON' }
$VenvRoot = if ($env:VIRTUAL_ENV) { $env:VIRTUAL_ENV } else { Get-DotEnvValue 'VIRTUAL_ENV' }

$PythonCandidates = @(
    $EnvPython,
    (Join-Path $RepoRoot '.venv\Scripts\python.exe'),
    (Join-Path $RepoRoot 'venv\Scripts\python.exe'),
    $(if ($VenvRoot) { Join-Path $VenvRoot 'Scripts\python.exe' })
) | Where-Object { $_ -and (Test-Path $_) }

$Python = $PythonCandidates | Select-Object -First 1
if (-not $Python) {
    $WherePy = @(where.exe python 2>$null; where.exe python3 2>$null) |
        Where-Object { $_ -and ($_ -notmatch '\\Microsoft\\WindowsApps\\') } |
        Select-Object -Unique
    foreach ($Candidate in $WherePy) {
        & $Candidate -c "import fastapi, uvicorn, aiosqlite" 2>$null
        if ($LASTEXITCODE -eq 0) {
            $Python = $Candidate
            break
        }
    }
}
if (-not $Python) {
    throw "No Python interpreter with fastapi/uvicorn/aiosqlite found. Create .venv (`python -m venv .venv && .venv\Scripts\python -m pip install -r requirements.txt`) or set LOCAL_AGENT_PYTHON in .env."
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
