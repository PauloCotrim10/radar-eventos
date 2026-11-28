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
title Radar de Eventos - Reiniciar
echo A reiniciar o radar...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Stop-ScheduledTask -TaskName RadarEventos -ErrorAction SilentlyContinue; Start-Sleep 3; Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object CommandLine -like '*radar run*' | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }; Start-ScheduledTask -TaskName RadarEventos; Start-Sleep 5; 'Estado da tarefa: ' + (Get-ScheduledTask -TaskName RadarEventos).State"
pause
