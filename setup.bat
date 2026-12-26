@echo off
chcp 65001 >nul
setlocal
set "SCRIPT_DIR=%~dp0"
cd /d "%SCRIPT_DIR%"

echo ========================================================
echo   Construct3D Studio - First-Time Setup
echo ========================================================
echo.

:: Find a working Python 3.10 - 3.13 executable (prefer py -3.12, then python)
set "PY_CMD="
py -3.12 --version >nul 2>&1 && set "PY_CMD=py -3.12"
if "%PY_CMD%"=="" (
    py -3.11 --version >nul 2>&1 && set "PY_CMD=py -3.11"
)
if "%PY_CMD%"=="" (
    py -3.13 --version >nul 2>&1 && set "PY_CMD=py -3.13"
)
if "%PY_CMD%"=="" (
    python --version >nul 2>&1 && set "PY_CMD=python"
)

if "%PY_CMD%"=="" (
    echo [ERROR] Python is not installed or not in PATH!
    echo Please install Python 3.12 from https://www.python.org/downloads/
    echo IMPORTANT: Check "Add python.exe to PATH" during installation.
    echo.
    pause
    exit /b 1
)

echo [1/4] Using Python: %PY_CMD%
%PY_CMD% --version

if not exist "%SCRIPT_DIR%.venv\Scripts\python.exe" (
    echo [2/4] Creating virtual environment ^(.venv^)...
    %PY_CMD% -m venv "%SCRIPT_DIR%.venv"
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment.
        pause
        exit /b 1
    )
) else (
    echo [2/4] Virtual environment ^(.venv^) already exists.
)

echo [3/4] Installing Python packages ^(ezdxf, numpy, trimesh^)...
"%SCRIPT_DIR%.venv\Scripts\pip.exe" install --upgrade pip
"%SCRIPT_DIR%.venv\Scripts\pip.exe" install -r "%SCRIPT_DIR%requirements.txt"
if errorlevel 1 (
    echo [ERROR] Package installation failed. Check internet connection and try again.
    pause
    exit /b 1
)

if not exist "%SCRIPT_DIR%config.json" (
    if exist "%SCRIPT_DIR%config.example.json" (
        copy /y "%SCRIPT_DIR%config.example.json" "%SCRIPT_DIR%config.json" >nul
        echo [OK] Created default config.json from config.example.json.
    )
)

if not exist "%SCRIPT_DIR%tools\libredwg\dwg2dxf.exe" (
    echo [4/4] Downloading LibreDWG ^(dwg2dxf.exe^) for .DWG support...
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
      "$ErrorActionPreference='Stop';" ^
      "$rel = Invoke-RestMethod 'https://api.github.com/repos/LibreDWG/libredwg/releases/latest';" ^
      "$asset = $rel.assets | Where-Object { $_.name -like '*win64.zip' } | Select-Object -First 1;" ^
      "New-Item -ItemType Directory -Force -Path 'tools' | Out-Null;" ^
      "$zip = 'tools\libredwg.zip';" ^
      "Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $zip;" ^
      "Expand-Archive -Path $zip -DestinationPath 'tools\libredwg' -Force;" ^
      "Remove-Item $zip -Force;" ^
      "Write-Host ('[OK] Downloaded ' + $asset.name)"
    if errorlevel 1 (
        echo [WARNING] Could not auto-download LibreDWG.
        echo You can manually download win64.zip from https://github.com/LibreDWG/libredwg/releases
        echo and extract it into tools\libredwg\.
        echo ^(DXF, GLB, OBJ, STL files will still work without it.^)
    )
) else (
    echo [4/4] LibreDWG ^(dwg2dxf.exe^) found and ready.
)

echo.
echo ========================================================
echo   Setup complete! Double-click "run_ui.bat" to start.
echo ========================================================
echo.
pause
