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
title Radar de Eventos - Dashboard
echo A abrir o dashboard em http://localhost:8501 ...
echo (fecha esta janela para desligar o dashboard; o radar continua a correr)
start "" /min powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep 6; Start-Process http://localhost:8501"
"%PY%" -m streamlit run dashboard\app.py --server.headless true --server.port 8501 --browser.gatherUsageStats false
pause
