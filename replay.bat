@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY=..\PitWall Strategy\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
echo Race Engineer : http://localhost:8765/app/   (ferme cette fenetre pour arreter)
start "" "http://localhost:8765/app/"
"%PY%" -m http.server 8765 --bind 127.0.0.1
