@echo off
cd /d "%~dp0"
echo Starting the shorts editor... it opens in your browser at http://localhost:8501
echo Close this window to stop it.
python app.py
pause
