@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto deps
py -3 -m venv .venv
if errorlevel 1 python -m venv .venv
if not exist ".venv\Scripts\python.exe" goto missing
:deps
".venv\Scripts\python.exe" -c "import flask, requests, qrcode, dotenv, apscheduler, tzdata" >nul 2>&1
if not errorlevel 1 goto run
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed
:run
echo Local preview: http://127.0.0.1:5050/reservation
".venv\Scripts\python.exe" preview.py
if errorlevel 1 goto failed
exit /b 0
:missing
echo Install Python 3.12 from https://www.python.org/downloads/ and enable Add Python to PATH.
:failed
pause
exit /b 1
