@echo off
title Crochet PDF Studio (online version, running on this PC)
cd /d "%~dp0"
set "CROCHET_DATA=%~dp0data"

rem The free translation engine (Argos / ctranslate2) is NOT used on this PC:
rem Windows Smart App Control blocks its ctranslate2.dll ("Bad Image" popup).
rem Only the editor and AI translation are set up here.

if exist ".venv\Scripts\python.exe" goto venv_ready
echo First start: getting things ready. This takes a few minutes, only once...
py -3.12 -m venv .venv 2>nul
if not exist ".venv\Scripts\python.exe" if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" -m venv .venv
if not exist ".venv\Scripts\python.exe" py -3 -m venv .venv 2>nul
if not exist ".venv\Scripts\python.exe" python -m venv .venv 2>nul
:venv_ready
if not exist ".venv\Scripts\python.exe" (
  echo Python is not installed. Get it from https://www.python.org/downloads/
  echo Tick "Add python.exe to PATH" while installing, then double-click Start.bat again.
  pause
  exit /b
)
".venv\Scripts\python.exe" -c "import pymupdf, flask, PIL, fontTools, waitress, anthropic" 2>nul || ".venv\Scripts\python.exe" -m pip install pymupdf flask pillow fonttools waitress "anthropic>=2.0"
".venv\Scripts\python.exe" server.py has-password || ".venv\Scripts\python.exe" server.py set-password
start "" http://127.0.0.1:8080
echo.
echo   Keep this window open while you work. Close it to stop.
".venv\Scripts\python.exe" server.py run --host 127.0.0.1 --port 8080
pause
