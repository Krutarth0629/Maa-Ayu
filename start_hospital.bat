@echo off
title Hospital Management System (Local Workstation)
cd /d "%~dp0"
set "PY_EXE=python"
if exist "%~dp0runtime\python.exe" set "PY_EXE=%~dp0runtime\python.exe"
echo Starting Hospital Management System on http://127.0.0.1:8080 ...
start "" http://127.0.0.1:8080
"%PY_EXE%" app.py --host 127.0.0.1 --port 8080
pause
