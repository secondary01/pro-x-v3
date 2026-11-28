@echo off
cd /d %~dp0
if not exist .venv python -m venv .venv
call .venv\Scripts\activate
python -m pip install -r requirements.txt
if not exist .env copy .env.example .env
echo Set DASHBOARD_TOKEN in .env (project root) before using protected dashboard features.
echo Restart the backend after changing Telegram environment settings.
if not defined HOST set HOST=127.0.0.1
if not defined PORT set PORT=8000
python -m uvicorn app:app --host %HOST% --port %PORT% --workers 1
pause
