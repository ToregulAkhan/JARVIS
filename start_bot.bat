@echo off

cd /d "C:\Users\Zenbook\Desktop\jarvis"

start "" /B py -m uvicorn app.main:app --host 127.0.0.1 --port 8000

timeout /t 3 /nobreak >nul

py -m uvicorn app.web_server:app --host 127.0.0.1 --port 8010
