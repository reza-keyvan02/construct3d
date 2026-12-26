@echo off
chcp 65001 >nul
setlocal
set "SCRIPT_DIR=%~dp0"
cd /d "%SCRIPT_DIR%"

if not exist "%SCRIPT_DIR%.venv\Scripts\python.exe" (
    echo First run detected - running setup.bat...
    call "%SCRIPT_DIR%setup.bat"
    if not exist "%SCRIPT_DIR%.venv\Scripts\python.exe" exit /b 1
)

"%SCRIPT_DIR%.venv\Scripts\python.exe" "%SCRIPT_DIR%app.py"
pause
