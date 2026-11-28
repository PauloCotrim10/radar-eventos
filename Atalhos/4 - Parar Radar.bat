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
title Radar de Eventos - Parar
echo ATENCAO: com o radar parado nao ha alertas nem paper trading.
set /p OK=Escreve S e Enter para parar:
if /i not "%OK%"=="S" exit /b 0
powershell -NoProfile -ExecutionPolicy Bypass -Command "Stop-ScheduledTask -TaskName RadarEventos -ErrorAction SilentlyContinue; Start-Sleep 3; Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object CommandLine -like '*radar run*' | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }; 'Radar parado. O vigilante volta a liga-lo no proximo ciclo; para o manter desligado desativa a tarefa RadarEventosWatchdog.'"
pause
