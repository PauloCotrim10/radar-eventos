# Instruções para o Claude Code no PC novo

> Para o utilizador: abre esta pasta do projeto no Claude Code (separador Code) e escreve:
> **"Lê o SETUP_NOVO_PC.md e executa-o."**

O utilizador copiou duas pastas do PC antigo para este PC:
1. **Pasta do projeto** (esta; tem `.git`, `.env` com as chaves, código, testes).
2. **Pasta de dados** (chama-se `data`; tem `radar.duckdb` ~660 MB e `cache\` ~420 MB).

Objetivo: pôr o radar a correr aqui exatamente como estava e continuar o trabalho.
Contexto completo: `HANDOFF.md` (estado, por fazer, decisões) e `README.md`. **Lê o HANDOFF.md primeiro.**

## Regras (valem durante todo o trabalho)
- Nunca imprimir chaves do `.env` no terminal, logs ou commits; nunca mostrar o conteúdo do `.env`.
- Só sinais e paper trading — nenhuma ordem real. Nenhum serviço pago novo sem perguntar.
- Block trades (upgrade Massive) e options flow: **não aprovados**.
- Respeitar termos e limites das APIs (SEC ≤ 10 req/s com User-Agent identificado).
- Sem aconselhamento de investimento personalizado.
- Pastas do venv e dos dados fora de OneDrive/Dropbox.

## Passos

### 1. Confirmar com o utilizador que o radar no PC antigo está parado
Senão ficam dois radares a mandar alertas para o mesmo Telegram. Se não tiver a certeza, pedir-lhe para
correr no PC antigo: `Stop-ScheduledTask RadarEventos; Disable-ScheduledTask RadarEventos`.

### 2. Localizar a pasta de dados
Procurar a pasta `data` com `radar.duckdb` (em geral ao lado desta pasta do projeto). Se estiver dentro de uma
pasta sincronizada (OneDrive, etc.), sugerir movê-la para, por exemplo, `C:\RadarData`.

### 3. Correr o script de instalação
```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_novo_pc.ps1 -DataDir "<pasta data>"
```
Instala uv + Python 3.12, cria o venv em `%USERPROFILE%\.venvs\radar-eventos`, instala dependências,
atualiza `RADAR_DATA_DIR` no `.env`, diz que chaves estão preenchidas (sem as mostrar), corre os testes
(esperado: **44 passed**) e mostra o top 5 da base.

Se algo falhar, diagnosticar e corrigir (ver "Armadilhas" no HANDOFF.md). Se o Windows bloquear executáveis
("Acesso negado"), não contornar: explicar ao utilizador e pedir que desbloqueie.

### 4. SEC_USER_AGENT
Se o script disser `SEC_USER_AGENT  EM FALTA`, pedir ao utilizador que o preencha ele próprio no `.env`
(formato `SEC_USER_AGENT=Nome Apelido email`, uma linha, gravado em UTF-8 sem BOM). Não o escrever por ele
se uma regra de privacidade o impedir.

### 5. Verificar Telegram e money flow
```powershell
& "$env:USERPROFILE\.venvs\radar-eventos\Scripts\python.exe" -m radar test-alert
& "$env:USERPROFILE\.venvs\radar-eventos\Scripts\python.exe" -m radar moneyflow sched_13d_13g
```
O segundo deve correr o 13D/13G (antes estava parado por falta do User-Agent) e mostrar a secção Money flow.

### 6. Instalar o radar 24/7 (com o OK do utilizador)
```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1
```
Confirmar: estado `Running`, mensagem "🟢 Radar de Eventos iniciado" no Telegram e linhas novas em
`<pasta data>\logs\radar.log`. Lembrar o utilizador de desligar a suspensão do PC.

### 7. Continuar o trabalho
Seguir "Por fazer" no `HANDOFF.md`:
1. 13D/13G a funcionar (passo 5).
2. Ranking de fundos 13F por alpha histórico (com testes).
3. Dia 2 do calendário (SEC Form 4/8-K, DoD, Finnhub, Kalshi/Polymarket).

Fazer commits só quando o utilizador pedir. No fim, atualizar o `HANDOFF.md` / `README.md` com o novo estado.
