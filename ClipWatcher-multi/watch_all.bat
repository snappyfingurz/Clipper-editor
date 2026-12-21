@echo off
REM Clip all channels at once: lacy + every folder in channels\. Ctrl-C stops everything.
cd /d "%~dp0"
python watch_all.py %*
pause
