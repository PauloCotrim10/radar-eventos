@echo off
rem Abre o dashboard do Radar (arranca-o em segundo plano se ainda nao estiver a correr)
powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0..\scripts\dashboard.ps1"
