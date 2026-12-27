@echo off
REM One-click start for Windows
cd /d "%~dp0"
if not exist .venv python -m venv .venv
if errorlevel 1 goto failed
.venv\Scripts\python -m pip install -q -r requirements.txt
if errorlevel 1 goto failed
.venv\Scripts\python run.py
goto end
:failed
echo Setup failed. Check that Python is installed and you are online.
:end
pause
