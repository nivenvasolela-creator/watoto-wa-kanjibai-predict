@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (echo Run setup_windows.bat first.& pause & exit /b 1)
call .venv\Scripts\activate
echo Starting WATOTO WA KANJIBAI PREDICT at http://127.0.0.1:8010
echo No login, account or password required.
netstat -ano | findstr /R /C:"TCP.*127.0.0.1:8010.*LISTENING" >nul
if not errorlevel 1 (
  echo App is already running. Opening http://127.0.0.1:8010 in your browser...
  start "" "http://127.0.0.1:8010"
  exit /b 0
)
start "" "http://127.0.0.1:8010"
python -m uvicorn oddsintel.main:app --host 127.0.0.1 --port 8010
pause
