@echo off
setlocal
cd /d "%~dp0"
title Smart Fault Industry - FULL DIAGNOSTIC

echo ============================================
echo   SMART FAULT INDUSTRY FULL DIAGNOSTIC
echo ============================================
echo.

if not exist ".venv\Scripts\python.exe" (
    echo [INFO] .venv does not exist yet. Start run_server.bat or run_edge_gateway.bat first.
    echo.
) else (
    set "PYTHON=%~dp0.venv\Scripts\python.exe"
)

if not defined PYTHON set "PYTHON=python"

echo [1] Python
"%PYTHON%" --version
if errorlevel 1 echo PYTHON CHECK FAILED
echo.

echo [2] Server syntax
"%PYTHON%" -m py_compile "server\app.py"
if errorlevel 1 echo SERVER SYNTAX FAILED
echo.

echo [3] Edge syntax
"%PYTHON%" -m py_compile "edge_gateway\edge_gateway.py"
if errorlevel 1 echo EDGE SYNTAX FAILED
echo.

echo [4] PySerial
"%PYTHON%" -m pip show pyserial
if errorlevel 1 echo PYSERIAL NOT INSTALLED
echo.

echo [5] Requests
"%PYTHON%" -m pip show requests
if errorlevel 1 echo REQUESTS NOT INSTALLED
echo.

echo [6] Flask
"%PYTHON%" -m pip show Flask
if errorlevel 1 echo FLASK NOT INSTALLED
echo.

echo [7] Configuration placeholders
findstr /C:"CHANGE_ME_BEFORE_ONLINE" config.env >nul
if not errorlevel 1 echo WARNING: SECRET_KEY is still the default placeholder.
findstr /C:"CHANGE_ME_EDGE_TOKEN" config.env >nul
if not errorlevel 1 echo WARNING: EDGE_DEVICE_TOKEN is still the default placeholder.
echo.

echo [8] Arduino file
if exist "arduino\smart_fault_industry_FINAL.ino" (echo Arduino sketch present.) else (echo ARDUINO SKETCH MISSING.)
echo.

echo ============================================
echo Diagnostic finished.
echo ============================================
pause
endlocal
