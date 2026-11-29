# Dashboard do Radar em segundo plano (sem janela) em http://localhost:8501
#   .\scripts\dashboard.ps1            → arranca se não estiver a correr e abre o browser
#   .\scripts\dashboard.ps1 -NoBrowser → só garante que está a correr (usado pela tarefa "RadarDashboard" no login)
param([switch]$NoBrowser)

$ErrorActionPreference = "SilentlyContinue"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $env:USERPROFILE ".venvs\radar-eventos\Scripts\python.exe"
$url = "http://localhost:8501"

function Test-Dashboard {
    try { return (Invoke-WebRequest "$url/_stcore/health" -UseBasicParsing -TimeoutSec 3).StatusCode -eq 200 } catch { return $false }
}

if (-not (Test-Dashboard)) {
    if (-not (Test-Path $py)) { Write-Host "Python do radar não encontrado em $py (ver SETUP_NOVO_PC.md)"; exit 1 }
    $logDir = "C:\RadarData\logs"
    if (-not (Test-Path $logDir)) { $logDir = Join-Path $root "logs"; New-Item -ItemType Directory -Force $logDir | Out-Null }
    Start-Process -FilePath $py -WorkingDirectory $root -WindowStyle Hidden `
        -ArgumentList "-m", "streamlit", "run", "dashboard\app.py", "--server.headless", "true", "--server.port", "8501",
                      "--server.address", "localhost", "--browser.gatherUsageStats", "false" `
        -RedirectStandardOutput (Join-Path $logDir "dashboard.out.log") -RedirectStandardError (Join-Path $logDir "dashboard.err.log")
    for ($i = 0; $i -lt 40 -and -not (Test-Dashboard); $i++) { Start-Sleep -Milliseconds 750 }
}

if (-not $NoBrowser) {
    if (Test-Dashboard) { Start-Process $url } else { Write-Host "O dashboard não arrancou: ver C:\RadarData\logs\dashboard.err.log"; Start-Sleep 8 }
}
