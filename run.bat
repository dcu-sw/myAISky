@echo off
setlocal
cd /d "%~dp0"

set "PY=.venv\Scripts\python.exe"

if not exist "%PY%" (
    echo [myAISky] Creating virtual environment...
    python -m venv .venv || goto :error
)

"%PY%" -c "import fastapi, uvicorn, requests, pydantic" >nul 2>&1
if errorlevel 1 (
    echo [myAISky] Installing packages...
    "%PY%" -m pip install -r requirements.txt || goto :error
)

rem Load settings such as KMA_SERVICE_KEY=... from .env if it exists
if exist ".env" (
    for /f "usebackq eol=# tokens=1,* delims==" %%A in (".env") do set "%%A=%%B"
)

echo [myAISky] http://127.0.0.1:8000   (Ctrl+C to stop)
"%PY%" -m uvicorn backend.main:app --reload --reload-dir backend --host 127.0.0.1 --port 8000
if errorlevel 1 goto :error
exit /b 0

:error
echo.
echo [myAISky] Failed to start. See the message above.
pause
exit /b 1
