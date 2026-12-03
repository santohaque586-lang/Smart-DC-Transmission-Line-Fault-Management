@echo off
setlocal
set "ROOT=%~dp0"
cd /d "%ROOT%"
title Smart Fault Industry - SERVER

echo ============================================
echo   SMART FAULT INDUSTRY - SERVER
echo ============================================
echo.

where py >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python launcher 'py' was not found.
    echo Install Python 3.10+ and enable the Python launcher/PATH.
    pause
    exit /b 1
)

if not exist "config.env" (
    echo [ERROR] config.env is missing.
    pause
    exit /b 1
)

for /f "usebackq eol=# tokens=1,* delims==" %%A in ("config.env") do (
    if not "%%A"=="" set "%%A=%%B"
)

if "%SECRET_KEY%"=="CHANGE_ME_BEFORE_ONLINE" (
    echo [ERROR] Change SECRET_KEY in config.env before starting.
    pause
    exit /b 1
)

if "%EDGE_DEVICE_TOKEN%"=="CHANGE_ME_EDGE_TOKEN" (
    echo [ERROR] Change EDGE_DEVICE_TOKEN in config.env before starting.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating isolated Python environment...
    py -3 -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Could not create .venv.
        pause
        exit /b 1
    )
)

set "PYTHON=%ROOT%.venv\Scripts\python.exe"

echo Python environment:
"%PYTHON%" --version

echo.
echo Checking/installing pinned requirements...
"%PYTHON%" -m pip install --disable-pip-version-check -r "requirements.txt"
if errorlevel 1 (
    echo [ERROR] Requirement installation failed.
    pause
    exit /b 1
)

echo.
echo Checking server syntax...
"%PYTHON%" -m py_compile "server\app.py"
if errorlevel 1 (
    echo [ERROR] server\app.py has a syntax error.
    pause
    exit /b 1
)

echo.
echo ============================================
echo SERVER STARTING
echo ============================================
echo Dashboard: http://127.0.0.1:%PORT%
echo Keep this window OPEN.
echo ============================================
echo.

"%PYTHON%" "server\app.py"

endlocal
echo.
echo ============================================
echo SERVER STOPPED
echo ============================================
pause
