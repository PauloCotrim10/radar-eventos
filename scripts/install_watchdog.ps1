# Instala o vigilante externo do radar (tarefa agendada RadarEventosWatchdog, utilizador atual, sem admin).
# Corre scripts\watchdog.py de 15 em 15 minutos: se o radar não der sinal de vida há > 20 min, tenta arrancá-lo
# e avisa no Telegram.
# Remover: Unregister-ScheduledTask -TaskName RadarEventosWatchdog -Confirm:$false

$ErrorActionPreference = "Stop"
$TaskName = "RadarEventosWatchdog"
$Project  = Split-Path -Parent $PSScriptRoot
$Python   = Join-Path $env:USERPROFILE ".venvs\radar-eventos\Scripts\python.exe"
if (-not (Test-Path $Python)) { throw "Nao encontrei $Python" }

$cmd      = "Set-Location -LiteralPath '$Project'; & '$Python' scripts\watchdog.py"
$action   = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -Command `"$cmd`"" -WorkingDirectory $Project
$trigger  = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Minutes 15)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description "Vigilante do Radar de Eventos (heartbeat + Telegram)" -Force | Out-Null
Get-ScheduledTask -TaskName $TaskName | Select-Object TaskName, State
