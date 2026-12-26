@echo off
chcp 65001 >nul
setlocal
set "SCRIPT_DIR=%~dp0"
cd /d "%SCRIPT_DIR%"

echo Building standalone Construct3D_Studio.exe ...
"%SCRIPT_DIR%.venv\Scripts\pyinstaller.exe" --clean --noconfirm "%SCRIPT_DIR%Construct3D_Studio.spec"
if errorlevel 1 (
    echo Build failed!
    pause
    exit /b 1
)

echo.
echo Build succeeded: "%SCRIPT_DIR%dist\Construct3D_Studio.exe"
pause
