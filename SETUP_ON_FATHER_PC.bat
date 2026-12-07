@echo off
title Ayurvedic Hospital App - Setup for Windows 7 / 10 / 11
set "APP_DIR=%~dp0"
cd /d "%APP_DIR%"

echo ============================================================
echo   Ayurvedic Hospital ^& Panchakarma Management Setup
echo ============================================================
echo.

rem Remove Windows internet block (Zone.Identifier) on extracted files if PowerShell supports it
powershell -NoProfile -Command "Get-ChildItem -LiteralPath $env:APP_DIR -Recurse -ErrorAction SilentlyContinue | Unblock-File -ErrorAction SilentlyContinue" >nul 2>nul

set "PY_EXE="
set "PYW_EXE="

rem 1. Locate bundled Portable Python 3.8.10 across common extracted layouts
if exist "%APP_DIR%runtime\python.exe" goto :found_bundled_runtime
if exist "%APP_DIR%Ayurvedic_Hospital_App\runtime\python.exe" goto :found_nested_runtime
if exist "%APP_DIR%python.exe" goto :found_flat_runtime
goto :check_app_files

:found_bundled_runtime
set "PY_EXE=%APP_DIR%runtime\python.exe"
set "PYW_EXE=%APP_DIR%runtime\pythonw.exe"
echo Using bundled Portable Python 3.8.10 ^(Windows 7+ compatible^).
goto :check_app_files

:found_nested_runtime
set "APP_DIR=%APP_DIR%Ayurvedic_Hospital_App\"
cd /d "%APP_DIR%"
set "PY_EXE=%APP_DIR%runtime\python.exe"
set "PYW_EXE=%APP_DIR%runtime\pythonw.exe"
echo Using bundled Portable Python 3.8.10 ^(Windows 7+ compatible^).
goto :check_app_files

:found_flat_runtime
set "PY_EXE=%APP_DIR%python.exe"
set "PYW_EXE=%APP_DIR%pythonw.exe"
echo Using local Portable Python 3.8.10.
goto :check_app_files

:check_app_files
if exist "%APP_DIR%app.py" goto :check_python_ready

echo ERROR: Core application files ^(app.py^) were not found in:
echo   "%APP_DIR%"
echo.
echo This happens if SETUP_ON_FATHER_PC.bat was moved out by itself,
echo or opened inside the ZIP preview before clicking "Extract All...".
echo.
echo HOW TO FIX:
echo   1. Right-click "Ayurvedic_Hospital_For_Dad.zip" -^> Click "Extract All..."
echo   2. Open the extracted "Ayurvedic_Hospital_App" folder.
echo   3. Double-click "SETUP_ON_FATHER_PC.bat" there.
echo.
pause
exit /b 1

:check_python_ready
if defined PY_EXE goto :run_setup

rem Fallback: look for real installed Python (skipping WindowsApps Microsoft Store stub)
for /f "delims=" %%i in ('where python 2^>nul') do call :try_system_python "%%i"
if defined PY_EXE goto :run_setup

echo ERROR: Bundled runtime\python.exe is missing from:
echo   "%APP_DIR%"
echo.
echo Note: app.py WAS found, so this folder was extracted, BUT the
echo "runtime\python.exe" file is missing ^(or blocked by Antivirus / old ZIP^).
echo.
echo HOW TO FIX:
echo   1. Check that the NEW "Ayurvedic_Hospital_For_Dad.zip" ^(7+ MB^) is used
echo      and confirm the "runtime" folder has python.exe inside it.
echo   2. If Windows Security / Antivirus removed python.exe while extracting,
echo      allow/restore it or temporarily allow extraction into Documents.
echo   3. Or install Python 3.8.10 ^(Win 7^) / Python 3.11+ ^(Win 10/11^) from python.org.
echo.
pause
exit /b 1

:try_system_python
if defined PY_EXE goto :eof
echo "%~1" | findstr /i "WindowsApps" >nul
if not errorlevel 1 goto :eof
"%~1" -c "import sys" >nul 2>nul
if errorlevel 1 goto :eof
set "PY_EXE=%~1"
set "PYW_EXE=%~dp1pythonw.exe"
echo Using system Python: %PY_EXE%
goto :eof

:run_setup
if not exist "%PYW_EXE%" set "PYW_EXE=%PY_EXE%"
echo [1/3] Checking Python runtime and initializing Ayurvedic database...
"%PY_EXE%" -c "import db; db.init_db(); print('Database initialized successfully!')"
set "INIT_ERR=%errorlevel%"
if "%INIT_ERR%"=="0" goto :step_icon

echo.
echo ERROR: Python failed to start on this PC ^(Error %INIT_ERR%^).
echo Attempted Python: "%PY_EXE%"
echo On very old un-updated Windows 7 PCs, install Microsoft Visual C++ 2015-2019 Redistributable ^(x86^)
echo or Windows Update KB2999226, then double-click SETUP_ON_FATHER_PC.bat again.
pause
exit /b 1

:step_icon
if exist "%APP_DIR%hospital.ico" goto :step_shortcut
"%PY_EXE%" "%APP_DIR%make_icon.py"

:step_shortcut
echo [2/3] Creating "Hospital Management" Desktop shortcut...
set "VBS=%TEMP%\hms_shortcut_%RANDOM%.vbs"
> "%VBS%" echo Set WshShell = CreateObject("WScript.Shell")
>> "%VBS%" echo DesktopPath = WshShell.SpecialFolders("Desktop")
>> "%VBS%" echo Set Link = WshShell.CreateShortcut(DesktopPath ^& "\Hospital Management.lnk")
>> "%VBS%" echo Link.TargetPath = "%PYW_EXE%"
>> "%VBS%" echo Link.Arguments = """%APP_DIR%desktop_app.pyw"""
>> "%VBS%" echo Link.WorkingDirectory = "%APP_DIR%"
>> "%VBS%" echo Link.IconLocation = "%APP_DIR%hospital.ico,0"
>> "%VBS%" echo Link.Description = "Ayurvedic Hospital & Panchakarma Management"
>> "%VBS%" echo Link.Save
cscript //nologo "%VBS%"
del "%VBS%" >nul 2>nul

echo [3/3] Launching Ayurvedic Hospital Management Desktop App...
start "" "%PYW_EXE%" "%APP_DIR%desktop_app.pyw"
echo.
echo Setup Complete! A "Hospital Management" icon is now on your Desktop.
ping -n 4 127.0.0.1 >nul
