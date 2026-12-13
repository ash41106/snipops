@echo off
rem SnipOps local launcher (no Docker, Postgres or Redis needed).
rem   run.bat          set up anything missing, then start API + web
rem   run.bat setup    install dependencies and build the HCL patcher only
rem   run.bat check    report what is installed, change nothing
rem   run.bat test     run Python and Go tests, the web type check and (if the app is running) web smoke tests
setlocal EnableExtensions
cd /d "%~dp0"

set "PY=%~dp0.venv\Scripts\python.exe"
set "GO=%~dp0.tools\go\bin\go.exe"
if not exist "%GO%" set "GO=go"
set "MODE=%~1"
if "%MODE%"=="" set "MODE=start"

if /i "%MODE%"=="check" goto :check
if /i "%MODE%"=="setup" goto :setup_only
if /i "%MODE%"=="test" goto :test
if /i "%MODE%"=="start" goto :start
echo Unknown option "%MODE%". Use: run.bat [start^|setup^|check^|test]
exit /b 1

:check
if exist "%PY%" (echo [ok]      Python venv) else (echo [missing] Python venv .venv)
where node >nul 2>&1 && (echo [ok]      Node.js) || (echo [missing] Node.js 20 or newer)
if exist "apps\web\node_modules" (echo [ok]      Web dependencies) else (echo [missing] Web dependencies)
if exist "packages\hcl-patcher\bin\hcl-patcher.exe" (echo [ok]      hcl-patcher) else (echo [missing] hcl-patcher binary)
if exist ".tools\terraform\terraform.exe" (echo [ok]      Terraform) else (echo [info]    Terraform not in .tools, validation falls back to PATH or native)
exit /b 0

:setup
where node >nul 2>&1 || (echo Node.js 20 or newer is required: https://nodejs.org & exit /b 1)
if not exist "%PY%" (
  echo Creating Python environment...
  py -3.12 -m venv .venv || (echo Python 3.12 is required: https://www.python.org/downloads/ & exit /b 1)
)
"%PY%" -c "import app, worker, uvicorn" >nul 2>&1
if errorlevel 1 (
  echo Installing Python packages...
  "%PY%" -m pip install -e "apps/worker[test]" -e "apps/api[test]" || exit /b 1
)
if not exist "apps\web\node_modules" (
  echo Installing web packages...
  pushd apps\web
  call npm ci || (popd & exit /b 1)
  popd
)
rem Rebuild whenever Go is available (cached, so fast): a stale binary hides patcher fixes.
"%GO%" version >nul 2>&1
if errorlevel 1 (
  if not exist "packages\hcl-patcher\bin\hcl-patcher.exe" echo Warning: Go not found, HCL patching is unavailable.
) else (
  pushd packages\hcl-patcher
  "%GO%" build -o bin\hcl-patcher.exe . || echo Warning: hcl-patcher build failed.
  popd
)
exit /b 0

:setup_only
call :setup || exit /b 1
echo Setup complete.
exit /b 0

:start
call :setup || exit /b 1
if not defined SNIPOPS_TASK_MODE set "SNIPOPS_TASK_MODE=inline"
rem 3100 by default: 3000 is often taken. Override with: set WEB_PORT=nnnn
if not defined WEB_PORT set "WEB_PORT=3100"
if not defined SNIPOPS_CORS_ORIGINS set "SNIPOPS_CORS_ORIGINS=http://localhost:%WEB_PORT%"
if not defined SNIPOPS_PUBLIC_WEB_URL set "SNIPOPS_PUBLIC_WEB_URL=http://localhost:%WEB_PORT%"
echo Starting API on http://127.0.0.1:8000 and web on http://localhost:%WEB_PORT%
start "SnipOps API" cmd /k ""%PY%" -m uvicorn app.main:app --host 127.0.0.1 --port 8000"
start "SnipOps Web" /d "%~dp0apps\web" cmd /k "npm run dev -- -p %WEB_PORT%"
timeout /t 8 /nobreak >nul
start "" http://localhost:%WEB_PORT%
echo Close the "SnipOps API" and "SnipOps Web" windows to stop.
exit /b 0

:test
call :setup || exit /b 1
set "FAILED=0"
"%PY%" -m pytest apps/worker/tests apps/api/tests -q || set "FAILED=1"
pushd packages\hcl-patcher
"%GO%" test ./... || set "FAILED=1"
popd
pushd apps\web
call npx tsc --noEmit || set "FAILED=1"
if not defined WEB_PORT set "WEB_PORT=3100"
curl -s -o nul --max-time 5 http://localhost:%WEB_PORT%/ && (
  set "E2E_BASE_URL=http://localhost:%WEB_PORT%"
  call npx playwright test || set "FAILED=1"
) || echo Web smoke tests skipped: nothing answers on port %WEB_PORT%. Start the app first.
popd
if "%FAILED%"=="1" (echo Some checks FAILED. & exit /b 1)
echo All checks passed.
exit /b 0
