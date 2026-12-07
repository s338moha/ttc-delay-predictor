@echo off
REM Stops everything started by start.bat. Collected data is kept.
set ROOT=%~dp0
echo Stopping collector, API and website...
taskkill /FI "WINDOWTITLE eq TTC collector*" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq TTC API*" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq TTC website*" /T /F >nul 2>&1

echo Shutting down the database cleanly...
"%ROOT%backend\.venv\Lib\site-packages\pgserver\pginstall\bin\pg_ctl.exe" stop -D "%ROOT%backend\.pgdata" -m fast
taskkill /FI "WINDOWTITLE eq TTC database*" /T /F >nul 2>&1

echo All stopped. Your collected data is saved.
pause
