@echo off
title Hospital Management System (Clinic LAN Mode)
cd /d "%~dp0"
set "PY_EXE=python"
if exist "%~dp0runtime\python.exe" set "PY_EXE=%~dp0runtime\python.exe"
echo Starting Hospital Management System on ALL network interfaces (Port 8080)...
echo Other computers/phones on the same Wi-Fi/LAN can open the LAN URL shown below.
start "" http://127.0.0.1:8080
"%PY_EXE%" app.py --host 0.0.0.0 --port 8080
pause
