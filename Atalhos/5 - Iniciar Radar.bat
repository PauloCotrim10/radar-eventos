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
title Radar de Eventos - Iniciar
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-ScheduledTask -TaskName RadarEventos; Start-Sleep 5; 'Estado da tarefa: ' + (Get-ScheduledTask -TaskName RadarEventos).State"
pause
