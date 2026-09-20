@echo off
rem Use the installation's locked environment and separate singleton worker.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Create .venv and install requirements.lock first.
  exit /b 1
)
".venv\Scripts\python.exe" -c "from app.models import init_db; init_db()"
if errorlevel 1 exit /b 1
start "" /B ".venv\Scripts\python.exe" -m app.worker
start "" /B ".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
".venv\Scripts\python.exe" -m uvicorn app.web_server:app --host 127.0.0.1 --port 8010
