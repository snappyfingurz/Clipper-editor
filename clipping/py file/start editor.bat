@echo off
cd /d "%~dp0"
echo Starting Shorts studio... it opens in your browser at http://localhost:8501
echo Keep this window open. Closing it stops the app and the clip watcher.
python app.py
pause
