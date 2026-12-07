@echo off
REM One-time setup: installs the Python and JavaScript dependencies. Double-click to run.
echo === Setting up the backend (Python) ===
cd /d "%~dp0backend"
if not exist .venv python -m venv .venv
.venv\Scripts\python -m pip install --upgrade pip >nul
.venv\Scripts\python -m pip install -r requirements-dev.txt || goto :fail

echo.
echo === Setting up the frontend (JavaScript) ===
cd /d "%~dp0frontend"
call npm install --no-fund --no-audit || goto :fail

echo.
echo Setup complete. Now double-click start.bat
pause
exit /b 0

:fail
echo.
echo Setup FAILED - see the error above.
pause
exit /b 1
