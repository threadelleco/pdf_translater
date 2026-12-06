@echo off
title Crochet PDF Translator
cd /d "%~dp0"

rem If an existing venv cannot load ctypes (e.g. blocked by Windows App Control), set it aside and rebuild.
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "import ctypes" >nul 2>nul
  if errorlevel 1 (
    echo The Python environment is blocked or broken - rebuilding it, please wait...
    if exist ".venv_old_blocked" ren ".venv" ".venv_old_blocked_%RANDOM%"
    if exist ".venv" ren ".venv" ".venv_old_blocked"
  )
)

if exist ".venv\Scripts\python.exe" goto venv_ready
echo First start: getting things ready. This takes 1-2 minutes, only once...
set "OFFICIAL_PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
py -3.12 -m venv .venv 2>nul
if not exist ".venv\Scripts\python.exe" if exist "%OFFICIAL_PY%" "%OFFICIAL_PY%" -m venv .venv
if not exist ".venv\Scripts\python.exe" py -3 -m venv .venv 2>nul
if not exist ".venv\Scripts\python.exe" python -m venv .venv 2>nul
:venv_ready

if not exist ".venv\Scripts\python.exe" (
  echo.
  echo Python is not installed. Get it from https://www.python.org/downloads/
  echo Tick "Add python.exe to PATH" while installing, then double-click Start Translator again.
  pause
  exit /b
)
".venv\Scripts\python.exe" -c "import pymupdf, flask, PIL, fontTools, anthropic" 2>nul || ".venv\Scripts\python.exe" -m pip install pymupdf flask pillow fonttools anthropic
".venv\Scripts\python.exe" translate_app.py
pause
