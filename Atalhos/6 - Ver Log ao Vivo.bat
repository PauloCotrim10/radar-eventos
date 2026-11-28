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
title Radar de Eventos - Log ao vivo (Ctrl+C para sair)
for /f "usebackq delims=" %%D in (`"%PY%" -c "from radar.core.config import settings; print(settings().log_dir)"`) do set "LOGDIR=%%D"
powershell -NoProfile -Command "Get-Content -LiteralPath '%LOGDIR%\radar.log' -Tail 40 -Wait -Encoding UTF8"
