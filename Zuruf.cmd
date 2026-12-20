@echo off
setlocal
cd /d "%~dp0"
if not exist "build\Zuruf.exe" (
  echo Zuruf.exe fehlt. Bitte build.ps1 ausfuehren.
  pause
  exit /b 1
)
set PYTHONUTF8=1
if exist ".venv\Scripts\pythonw.exe" (
  start "" ".venv\Scripts\pythonw.exe" -B "%~dp0live\panel.py"
  exit /b
)
start "" pythonw.exe -B "%~dp0live\panel.py"
