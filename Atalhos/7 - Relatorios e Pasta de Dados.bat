@echo off
chcp 65001 >nul
cd /d "%~dp0.."
set "PY=%USERPROFILE%\.venvs\radar-eventos\Scripts\python.exe"
if not exist "%PY%" (
  echo Python do radar nao encontrado em %PY%
  echo Ver SETUP_NOVO_PC.md
  pause
  exit /b 1
)
for /f "usebackq delims=" %%D in (`"%PY%" -c "from radar.core.config import settings; print(settings().data_dir)"`) do set "DATADIR=%%D"
start "" explorer "%CD%\reports"
start "" explorer "%DATADIR%"
