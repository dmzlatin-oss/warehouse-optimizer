@echo off
setlocal
REM ============================================================
REM  Warehouse Optimizer - dev server launcher
REM  Double-click to start the server on http://127.0.0.1:8006
REM ============================================================

set "PROJECT_DIR=%~dp0"

REM Drop PYTHONPATH (system numpy is incompatible with venv)
set "PYTHONPATH="

REM Temp folders for Django/static
set "TMP=C:\tmp"
set "TEMP=C:\tmp"
if not exist "C:\tmp" mkdir "C:\tmp"

cd /d "%PROJECT_DIR%"

if not exist "venv\Scripts\python.exe" (
    echo [ERROR] venv not found. Run: python -m venv venv
    pause >nul
    exit /b 1
)

echo Starting server on http://127.0.0.1:8006 ...
echo Do NOT close this window while you need the server.
echo Press Ctrl+C to stop.
echo.
"venv\Scripts\python.exe" manage.py runserver 127.0.0.1:8006 --settings=config.settings.development

echo.
echo Server stopped. Press any key to close this window.
pause >nul
endlocal