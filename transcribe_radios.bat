@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
rem Whisper (faster-whisper) has no build for Python 3.15 yet: it gets its own Python 3.12 environment,
rem created once with uv in .venv-whisper (the FastF1 environment is not touched).
set "BASE=..\PitWall Strategy\.venv\Scripts\python.exe"
set "WPY=.venv-whisper\Scripts\python.exe"
if not exist "%WPY%" (
  echo Premiere fois : creation d'un environnement Python 3.12 dedie a Whisper ^(quelques minutes^)...
  "%BASE%" -m pip install -q uv
  "%BASE%" -m uv venv --python 3.12 .venv-whisper
  if errorlevel 1 exit /b 1
  "%BASE%" -m uv pip install --python "%WPY%" faster-whisper requests
  if errorlevel 1 exit /b 1
)
echo Lancement de la transcription...
"%WPY%" -u src\transcribe_radios.py %*
