@echo off
chcp 65001 >nul
setlocal
set "SCRIPT_DIR=%~dp0"
set "PYTHON=%SCRIPT_DIR%.venv\Scripts\python.exe"

if "%~1"=="" (
    echo.
    echo  Drag and drop any 3D file ^(.dwg, .dxf, .glb, .obj, .stl, .ifc^) onto convert.bat
    echo  Or run: convert.bat "path\to\model.dwg"
    echo.
    pause
    exit /b 1
)

if not exist "%PYTHON%" (
    echo Error: Python virtual environment not found at "%PYTHON%"
    pause
    exit /b 1
)

"%PYTHON%" "%SCRIPT_DIR%build_3d_html.py" "%~1" -o "%SCRIPT_DIR%output\%~n1.html" %2 %3 %4 %5
echo.
if %errorlevel%==0 (
    echo Success! Output saved to: "%SCRIPT_DIR%output\%~n1.html"
) else (
    echo Conversion failed with error code %errorlevel%.
)
pause
