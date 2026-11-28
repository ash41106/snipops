<#
.SYNOPSIS
  Start SnipOps in zero-dependency local mode on Windows (SQLite + inline tasks, no Docker/Redis).

.DESCRIPTION
  Starts the FastAPI backend (uvicorn --reload) and the Next.js dev server. The demo workspace
  works out of the box; Ctrl+C stops both processes.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\dev.ps1
  powershell -ExecutionPolicy Bypass -File scripts\dev.ps1 -ApiOnly -ApiPort 8001
#>
[CmdletBinding()]
param(
  [int]$ApiPort = 8000,
  [int]$WebPort = 3000,
  [switch]$ApiOnly,
  [switch]$WebOnly,
  [switch]$NoReload
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv\Scripts\python.exe'

function Write-Step([string]$Message) { Write-Host "==> $Message" -ForegroundColor Cyan }

function Initialize-Patcher {
  $bin = Join-Path $Root 'packages\hcl-patcher\bin\hcl-patcher.exe'
  if (Test-Path $bin) { return }
  $go = Join-Path $Root '.tools\go\bin\go.exe'
  if (-not (Test-Path $go)) {
    $cmd = Get-Command go -ErrorAction SilentlyContinue
    if ($null -eq $cmd) { Write-Warning 'Go not found; hcl-patcher not built (PR patching will report it as missing).'; return }
    $go = $cmd.Source
  }
  Write-Step 'Building hcl-patcher'
  Push-Location (Join-Path $Root 'packages\hcl-patcher')
  try { & $go build -o $bin . ; if ($LASTEXITCODE -ne 0) { throw 'hcl-patcher build failed' } }
  finally { Pop-Location }
}

$env:SNIPOPS_TASK_MODE = 'inline'
$env:SNIPOPS_PUBLIC_WEB_URL = "http://localhost:$WebPort"
$env:SNIPOPS_CORS_ORIGINS = "http://localhost:$WebPort"
$env:SNIPOPS_API_ORIGIN = "http://127.0.0.1:$ApiPort"
$env:PYTHONUTF8 = '1'
New-Item -ItemType Directory -Force (Join-Path $Root '.snipops') | Out-Null

$api = $null
try {
  if (-not $WebOnly) {
    if (-not (Test-Path $Python)) { throw "Python venv not found at $Python (create it and install apps/worker + apps/api)." }
    Initialize-Patcher
    Write-Step "Starting API on http://127.0.0.1:$ApiPort (SQLite, inline tasks)"
    $apiArgs = @('-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', "$ApiPort")
    if (-not $NoReload) { $apiArgs += @('--reload', '--reload-dir', (Join-Path $Root 'apps\api\app'), '--reload-dir', (Join-Path $Root 'apps\worker\worker')) }
    $api = Start-Process -FilePath $Python -ArgumentList $apiArgs -WorkingDirectory $Root -NoNewWindow -PassThru
  }

  if ($ApiOnly) {
    Write-Step 'API running; press Ctrl+C to stop'
    Wait-Process -Id $api.Id
    return
  }

  $web = Join-Path $Root 'apps\web'
  if (-not (Test-Path (Join-Path $web 'node_modules'))) {
    Write-Step 'Installing web dependencies'
    Push-Location $web
    try { npm ci --no-audit --no-fund; if ($LASTEXITCODE -ne 0) { throw 'npm ci failed' } } finally { Pop-Location }
  }
  Write-Step "Starting web on http://localhost:$WebPort"
  Push-Location $web
  try { npx next dev --turbopack --port $WebPort } finally { Pop-Location }
}
finally {
  if ($null -ne $api -and -not $api.HasExited) {
    Write-Step 'Stopping API'
    & taskkill.exe /PID $api.Id /T /F | Out-Null
  }
}
