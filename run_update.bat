@echo off
rem Scheduled update: ingest-update + transform + classify.
rem Output is appended to data\logs\update.log (exit code 2 = database in use).
cd /d "%~dp0"
if not exist data\logs mkdir data\logs
".venv\Scripts\python.exe" -X utf8 pipeline.py update >> data\logs\update.log 2>&1
exit /b %ERRORLEVEL%
