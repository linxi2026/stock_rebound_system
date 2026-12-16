@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    echo Please run the installation script first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" app.py --open
if errorlevel 1 (
    pause
    exit /b 1
)
