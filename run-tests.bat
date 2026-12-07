@echo off
REM Runs the automated test suite (uses its own temporary database; your data is not touched).
cd /d "%~dp0backend"
.venv\Scripts\python -m pytest -v
pause
