@echo off
cd /d "%~dp0"
echo [1/3] Creating Python environment...
py -3 -m venv .venv
if errorlevel 1 (echo Python 3 was not found. Install Python 3.11+ and enable Add Python to PATH.& pause & exit /b 1)
call .venv\Scripts\activate
echo [2/3] Installing dependencies...
python -m pip install --upgrade pip
pip install -r requirements.txt
if errorlevel 1 (echo Dependency installation failed.& pause & exit /b 1)
if not exist .env copy .env.example .env
echo.
echo Setup complete. No login, account or password is required.
echo Start WATOTO WA KANJIBAI PREDICT with run_windows.bat
pause
