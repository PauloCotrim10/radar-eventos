# Regista o radar como tarefa agendada do Windows (utilizador atual, sem admin).
# - Arranca ao iniciar sessão e reinicia sozinho se falhar (a cada 5 min, até 999 vezes)
# - Corre sem janela (python.exe lançado por PowerShell oculto); logs em %RADAR_DATA_DIR%\logs\radar.log
# - Uma só instância de cada vez
#
# Uso:      powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1
# Remover:  Unregister-ScheduledTask -TaskName RadarEventos -Confirm:$false

$ErrorActionPreference = "Stop"
$TaskName = "RadarEventos"
$Project  = Split-Path -Parent $PSScriptRoot
$Python   = Join-Path $env:USERPROFILE ".venvs\radar-eventos\Scripts\python.exe"

if (-not (Test-Path $Python)) { throw "Não encontrei $Python — cria primeiro a venv (ver README)." }

# pythonw.exe é bloqueado neste PC ("Acesso negado"); usamos python.exe com a janela escondida pelo PowerShell
$cmd      = "Set-Location -LiteralPath '$Project'; & '$Python' -m radar run"
$action   = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -Command `"$cmd`"" -WorkingDirectory $Project
$trigger  = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -RestartInterval (New-TimeSpan -Minutes 5) -RestartCount 999 `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description "Radar de Eventos: sinais, alertas Telegram (só paper trading)" -Force | Out-Null

Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 3
Get-ScheduledTask -TaskName $TaskName | Select-Object TaskName, State
