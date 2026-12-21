@echo off
title Shorts studio
cd /d "%~dp0clipping\py file"

where python >nul 2>nul || (
  echo Python 3.11 or newer is needed. Get it from https://www.python.org/downloads/
  echo ^(tick "Add python.exe to PATH" while installing^), then start this again.
  pause & exit /b 1
)
python -c "import sys; sys.exit(sys.version_info < (3, 11))" || (
  echo This Python is too old. Python 3.11 or newer is needed: https://www.python.org/downloads/
  pause & exit /b 1
)
python -c "import starlette, uvicorn, imageio_ffmpeg, requests" 2>nul || (
  echo First start: installing what the app needs. This takes a few minutes, only once.
  python -m pip install -r requirements.txt || ( echo Installing failed: see the messages above. & pause & exit /b 1 )
)

echo.
echo  Shorts studio is running: http://localhost:8501  ^(it opens in your browser^)
echo  Keep this window open while you use it. Closing it stops the app and the clip watcher.
echo.
python app.py %*
pause
