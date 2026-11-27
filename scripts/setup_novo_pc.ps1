# Prepara o Radar de Eventos num PC novo (Windows, utilizador atual, sem admin).
#
# Uso (na pasta do projeto):
#   powershell -ExecutionPolicy Bypass -File scripts\setup_novo_pc.ps1                     # deteta a pasta de dados
#   powershell -ExecutionPolicy Bypass -File scripts\setup_novo_pc.ps1 -DataDir D:\RadarData
#   ... -InstallTask    # no fim instala tambem a tarefa agendada 24/7 (so depois de parar o radar no PC antigo!)
#
# O que faz: uv + Python 3.12 + venv em %USERPROFILE%\.venvs\radar-eventos, dependencias,
# RADAR_DATA_DIR no .env (sem imprimir segredos), testes e verificacao da base de dados.

param(
    [string]$DataDir = "",
    [switch]$InstallTask
)

$ErrorActionPreference = "Stop"
$Project = Split-Path -Parent $PSScriptRoot
$Venv    = Join-Path $env:USERPROFILE ".venvs\radar-eventos"
$Py      = Join-Path $Venv "Scripts\python.exe"
$EnvFile = Join-Path $Project ".env"
$env:PYTHONIOENCODING = "utf-8"
function Step($m) { Write-Host "`n==> $m" -ForegroundColor Cyan }

# 1. pasta de dados (a que tem radar.duckdb)
Step "Pasta de dados"
if (-not $DataDir) {
    $candidates = @(
        (Join-Path (Split-Path -Parent $Project) "data"),
        (Join-Path $Project "data"),
        "C:\RadarData", "C:\RadarEventos\data", "D:\RadarData",
        (Join-Path $env:USERPROFILE "RadarEventos\data")
    )
    $DataDir = $candidates | Where-Object { Test-Path (Join-Path $_ "radar.duckdb") } | Select-Object -First 1
}
if (-not $DataDir -or -not (Test-Path (Join-Path $DataDir "radar.duckdb"))) {
    throw "Nao encontrei radar.duckdb. Corre de novo com -DataDir <pasta que tem radar.duckdb e cache\>."
}
$DataDir = (Resolve-Path $DataDir).Path
Write-Host "Dados: $DataDir"
if ($DataDir -match "OneDrive|Dropbox|Google Drive") { Write-Warning "A pasta de dados esta numa pasta sincronizada; melhor mover para fora (a DuckDB nao gosta de sincronizacao)." }

# 2. uv
Step "uv"
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "A instalar o uv (astral.sh)..."
    powershell -ExecutionPolicy Bypass -NoProfile -Command "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = (Join-Path $env:USERPROFILE ".local\bin") + ";" + $env:Path
}
uv --version

# 3. Python 3.12 + venv (fora de pastas sincronizadas)
Step "Python 3.12 e venv"
# Python fora do AppData: apps empacotadas (ex.: Claude Desktop/MSIX) virtualizam AppData\Roaming e a tarefa
# agendada nao veria o Python ("No Python at ..."). %USERPROFILE%\.uv\python e visivel para todos.
$env:UV_PYTHON_INSTALL_DIR = Join-Path $env:USERPROFILE ".uv\python"
uv python install 3.12
$PyHome = Get-ChildItem $env:UV_PYTHON_INSTALL_DIR -Directory -Filter "cpython-3.12.*" | Sort-Object Name -Descending | Select-Object -First 1
if ((Test-Path $Py) -and -not (Select-String -Path (Join-Path $Venv "pyvenv.cfg") -SimpleMatch ".uv\python" -Quiet)) {
    Write-Host "Venv aponta para um Python dentro do AppData; a recriar."
    uv venv $Venv --python (Join-Path $PyHome.FullName "python.exe") --clear
}
if (-not (Test-Path $Py)) { uv venv $Venv --python (Join-Path $PyHome.FullName "python.exe") }
& $Py --version

# 4. dependencias (sem instalar o projeto como pacote; corre-se com python -m radar a partir da pasta)
Step "Dependencias"
Push-Location $Project
try { uv pip install --python $Py -r pyproject.toml --extra dev } finally { Pop-Location }

# 5. .env: RADAR_DATA_DIR (UTF-8 sem BOM); nunca imprime valores
Step ".env"
if (-not (Test-Path $EnvFile)) { throw "Falta o ficheiro .env na pasta do projeto (copiar do PC antigo; tem as chaves)." }
$text = [IO.File]::ReadAllText($EnvFile)
$line = "RADAR_DATA_DIR=" + ($DataDir -replace "\\", "/")
if ($text -match "(?m)^RADAR_DATA_DIR=") { $text = $text -replace "(?m)^RADAR_DATA_DIR=[^\r\n]*", $line }
else { $text = $text.TrimEnd() + "`r`n" + $line + "`r`n" }
[IO.File]::WriteAllText($EnvFile, $text, (New-Object Text.UTF8Encoding $false))
Write-Host "RADAR_DATA_DIR atualizado."
foreach ($k in "QUIVER_API_KEY", "MASSIVE_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "SEC_USER_AGENT", "FINNHUB_API_KEY") {
    $m = [regex]::Match($text, "(?m)^$k=([^\r\n]*)")
    $ok = $m.Success -and $m.Groups[1].Value.Trim().Length -gt 0
    if ($k -eq "SEC_USER_AGENT" -and $ok -and $m.Groups[1].Value -notmatch "@") { $ok = $false }
    Write-Host ("  {0,-20} {1}" -f $k, $(if ($ok) { "preenchido" } else { "EM FALTA" }))
}

# 6. testes + base de dados
Step "Testes"
Push-Location $Project
try {
    & $Py -m pytest -q
    if ($LASTEXITCODE -ne 0) { throw "Testes falharam." }
    Step "Base de dados (top 5)"
    & $Py -m radar top --n 5
} finally { Pop-Location }

# 7. tarefa agendada (opcional)
if ($InstallTask) {
    Step "Tarefa agendada RadarEventos"
    powershell -ExecutionPolicy Bypass -NoProfile -File (Join-Path $PSScriptRoot "install_task.ps1")
} else {
    Write-Host "`nPronto. Para o radar 24/7 (depois de parar/remover a tarefa no PC antigo):"
    Write-Host "  powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1"
}
