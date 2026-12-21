@echo off
REM Start the clip watcher on Windows. Ctrl-C stops everything.
cd /d "%~dp0"
python watch.py %*
pause
