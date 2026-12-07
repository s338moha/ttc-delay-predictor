@echo off
REM Starts everything (database, data collector, API, website) in separate windows. Double-click to run.
REM To turn it all off, double-click stop.bat
set ROOT=%~dp0
if not exist "%ROOT%backend\.venv" (
  echo Run setup.bat first.
  pause
  exit /b 1
)

echo Starting database...
start "TTC database" cmd /k "cd /d "%ROOT%backend" && .venv\Scripts\python scripts\dev_db.py"

cd /d "%ROOT%backend"
.venv\Scripts\python scripts\wait_db.py || (pause & exit /b 1)

echo Preparing database tables and TTC schedule (first run downloads ~65 MB, takes a minute)...
.venv\Scripts\python -m app.cli migrate || (pause & exit /b 1)
.venv\Scripts\python -m app.cli load-gtfs || (pause & exit /b 1)

echo Starting data collector, API and website...
start "TTC collector" cmd /k "cd /d "%ROOT%backend" && .venv\Scripts\python -m app.cli worker"
start "TTC API" cmd /k "cd /d "%ROOT%backend" && .venv\Scripts\python -m uvicorn app.api.main:app --port 8000"
start "TTC website" cmd /k "cd /d "%ROOT%frontend" && npm run dev"

timeout /t 8 /nobreak >nul
start "" http://localhost:5173
echo.
echo Running. Website: http://localhost:5173   API docs: http://localhost:8000/docs
echo Leave the four TTC windows open. To stop everything, double-click stop.bat
pause
