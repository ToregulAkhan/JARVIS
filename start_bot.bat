@echo off
cd /d "%~dp0"
if not exist "logs" mkdir "logs"
rem Use the installed environment; the system py launcher may not have dependencies.
if not exist ".venv\Scripts\python.exe" (
  echo Missing .venv\Scripts\python.exe>>"logs\startup.log"
  exit /b 1
)
rem Back up and upgrade a legacy local database before starting both applications.
".venv\Scripts\python.exe" -m app.prepare_startup >>"logs\startup.log" 2>&1
if errorlevel 1 exit /b 1
rem Restore Telegram startup inside app.main, with the existing singleton guard.
set "JARVIS_EMBED_WORKER=1"
start "" /B ".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 >>"logs\main-startup.log" 2>&1
timeout /t 3 /nobreak >nul
".venv\Scripts\python.exe" -m uvicorn app.web_server:app --host 127.0.0.1 --port 8010 >>"logs\web-startup.log" 2>&1
