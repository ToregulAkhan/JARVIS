@echo off
cd /d "C:\Users\Zenbook\Desktop\trading_ai_assistant_3"
call venv\Scripts\activate.bat
py -m uvicorn app.main:app --host 0.0.0.0 --port 8000