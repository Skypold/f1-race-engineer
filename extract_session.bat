@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set "PY=..\PitWall Strategy\.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Environnement FastF1 introuvable : lance d'abord PitWall Strategy\1_installer.bat
  exit /b 1
)
"%PY%" -m pip install -q numpy pandas fastf1 >nul
"%PY%" src\extract_session.py %*
