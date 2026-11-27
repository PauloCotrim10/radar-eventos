# Radar de Eventos

Sistema 24/7 que recolhe sinais de fontes públicas e licenciadas, dá a cada sinal um score por ticker,
envia alertas no Telegram, gera resumos diários (Europe/Lisbon, em português), faz backtest por
estratégia e regista tudo em paper trading. **Nenhuma ordem real.**

Especificação completa: [radar-de-eventos-prompt-v2.md](radar-de-eventos-prompt-v2.md).

## Estado

| Passo | Estado |
|---|---|
| Projeto, `.gitignore`, `.env.example`, `config.yaml` | ✅ |
| Python 3.12 + venv (`%USERPROFILE%\.venvs\radar-eventos`, fora do OneDrive) | ✅ |
| Chaves Quiver + Massive no `.env` | ✅ |
| Smoke test (`scripts/smoke_test.py`) | ✅ 2026-11-26 — Massive: 5 anos diário, sem trades/quotes; Quiver: insiders, congresso, contratos, lobbying, 13F changes, off-exchange, patentes |
| Core (Signal, DuckDB, bus, scoring, universo, scheduler) | ✅ 44 testes (incl. módulo J) |
| Universo + preços | ✅ 20 025 tickers (11 261 ativos), 14,0 M barras diárias desde 2021-11-29, 3 314 com market cap |
| Módulos B (insiders), C (contratos), I (Congresso) via Quiver | ✅ 1.ª ingestão: 929 / 5 / 850 sinais |
| Telegram | ✅ teste + 1.º resumo enviado (@Radar_paulo_bot) |
| Scheduler 24/7 (tarefa agendada `RadarEventos`) | ✅ a correr desde 2026-11-26 22:24 |
| Módulo J (money flow) | ✅ 2026-11-26 — 1.ª corrida: 13F 1 072, off-exchange 73, acumulação 26, short interest 127, ETFs 8 sinais. **13D/13G parado até haver `SEC_USER_AGENT` no `.env`.** |

### Correr 24/7 (Agendador de Tarefas do Windows)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1   # instalar/reinstalar e arrancar
Get-ScheduledTask -TaskName RadarEventos                             # estado
Stop-ScheduledTask -TaskName RadarEventos                            # parar
Start-ScheduledTask -TaskName RadarEventos                           # arrancar
Unregister-ScheduledTask -TaskName RadarEventos -Confirm:$false      # remover
```

- Arranca ao iniciar sessão, reinicia a cada 5 min se falhar, avisa no Telegram quando arranca.
- Só corre com o PC ligado e a sessão iniciada (sem suspensão).
- Enquanto a tarefa corre, a base DuckDB está bloqueada: para usar `python -m radar top/ingest`
  à mão, para primeiro a tarefa (`Stop-ScheduledTask`) e volta a arrancá-la no fim.
- `pythonw.exe` é bloqueado neste PC; a tarefa usa `python.exe` lançado por um PowerShell oculto.

### Notas de calibração (provisórias, a recalibrar no backtest)
- Dentro de uma estratégia conta só o sinal mais forte (os sinais de insiders sobrepõem-se: cada Form 4 traz o cluster todo).
- Alertas só para tickers do universo negociável (líquidos e com market cap); evento prioritário exige strength ≥ 75.
- A strength dos insiders satura cedo em 100 — rever no backtest do Dia 3.
- Contratos: materialidade vs market cap até haver receita (Finnhub, Dia 2).

## Módulos (ordem de implementação)

| Ordem | Módulo | Fontes |
|---|---|---|
| 1 | **B. Insiders** (Form 4 compras "P", 8-K) | Quiver + SEC EDGAR |
| 2 | **C. Contratos públicos** | Quiver + DoD + USAspending |
| 3 | **I. Congresso e lobbying** | Quiver |
| 4 | **J. Money flow / smart money** | SEC EDGAR, Quiver, FINRA, Massive |
| 5 | E. Resultados / PEAD | Finnhub (grátis) + Massive |
| 6 | G. Prediction markets | Kalshi, Polymarket |
| 7 | F. Eventos estruturais | SEC, anúncios S&P/Russell |
| 8 | D. Dados alternativos | Wikipedia, Google Trends, GDELT, App Store RSS, patentes (Quiver) |
| 9 | H. Watchlist do setor + notas manuais | — |
| 10 | A. Social alpha | YouTube, Bluesky, Mastodon, HN; X/TikTok só com aprovação |

### J. Money flow / smart money

`Signal.strategy = "money_flow"`, com `sub_type`:

| Prioridade | sub_type | Fonte | Papel |
|---|---|---|---|
| 1 | `sched_13d` / `sched_13g` | SEC EDGAR (grátis) | **Gatilho** quase em tempo real; alerta Telegram para 13D novo em small/mid cap. 13G pesa menos. |
| 2 | `f13f` | Quiver (hedge funds, top shareholders); SEC como backup | **Confirmação**: compradores − vendedores ≥ 3 no mesmo dia de entregas. Ranking de fundos pelo alpha histórico: por fazer (precisa de histórico de 13F). Atraso de até 45 dias: backtest pela data de entrega. Próximo marco: 13F do Q4 2026, até meados de fev/2027. |
| 3 | `off_exchange` | Quiver off-exchange; FINRA short volume diário | Secundário (dados agregados e ambíguos). z-score face ao próprio ticker. |
| 4 | `volume_accumulation` | Massive (agregados) | Volume > 2× média de 20 dias com preço estável ou a subir, OBV, CMF, VWAP. **Sem block trades:** o Massive Starter não inclui trades individuais (403); exigiria upgrade pago (só com aprovação). |
| 5 | `short_interest` | FINRA (quinzenal, grátis) | Variações fortes de SI e dias para cobrir; combinado com acumulação e insiders → candidatos a short squeeze. |
| 6 | `etf_flows` | Variação de ações em circulação dos ETFs setoriais | Contexto de rotação setorial. |
| 7 | `options_flow` | Pago (ex.: plano de opções da Massive) | **Desligado.** Proposta de custo e valor esperado só depois do backtest de 1–6. |

Confluência: bónus extra quando money flow coincide com insiders (B), contratos (C) ou surpresas de
resultados (E). Combinação prioritária: cluster de insiders + 13D novo + volume anormal.
O resumo pré-abertura das 13:30 tem uma secção **Money flow** (`radar.money_flow_summary()`).

Horários (Lisboa): 13D/13G e 13F a cada 15 min; acumulação 23:40 e ETFs 23:50 (seg–sex, depois dos preços);
off-exchange 00:30 (ter–sáb, ficheiro FINRA do dia); short interest 01:00. Cada sub-sinal tem saúde própria
(`money_flow:<sub_type>` em `source_health`) e falha sozinho sem parar os outros. Variações de ações de ETF > 50%
num mês são tratadas como desdobramentos, não fluxos.

## Calendário

- **Dia 1:** setup, smoke test, core (universo, `Signal`, scoring, DuckDB, scheduler), ingestão Quiver e preços Massive, primeiro alerta de teste.
- **Dia 2:** B e C em tempo quase real (SEC EDGAR + DoD), E (Finnhub), G (Kalshi/Polymarket). Alertas reais.
- **Dia 2–3:** **J. Money flow**: primeiro 13D/13G, acumulação por volume e 13F (Quiver); depois off-exchange, FINRA (short volume e short interest) e ETFs.
- **Dia 3:** backtest de insiders, contratos, Congresso, PEAD e **cada sub-sinal de money flow e combinações**.
- **Dia 4:** resumos diários, dashboard, arranque do paper trading.
- **Dia 5:** robustez, módulos D, F e H.
- **Dias 6–15:** social; X/TikTok só com aprovação.
- **Dias 4–34:** paper trading; go / no-go ao dia ~34.

## Estrutura

```
radar/
  core/        config, logging (com remoção de segredos), signal, store (DuckDB), bus, scoring,
               universe, prices, scheduler
  sources/     base (rate limit + retries + cache em disco), massive, quiver, sec_edgar, finra
  strategies/  base (StrategyModule), insiders (B), contracts (C), congress (I), money_flow (J)
  alerts/      telegram (modo outbox sem token), formatting (PT, Europe/Lisbon)
  app.py       orquestração: módulos → bus → DuckDB + scoring + alertas
  cli.py       python -m radar {ingest,top,moneyflow,rescore,test-alert,health,run}
scripts/       smoke_test.py, bootstrap_data.py, telegram_setup.py, install_task.ps1,
               ticker_check.py, accumulation_ranking.py
tests/         pytest (dados sintéticos no formato real da Quiver/Massive)
```

## Comandos

```powershell
$py = "$env:USERPROFILE\.venvs\radar-eventos\Scripts\python.exe"
& $py scripts\bootstrap_data.py      # universo + 5 anos de preços + liquidez + market cap (retomável)
& $py -m radar ingest                # corre B, C, I uma vez
& $py -m radar top                   # ranking atual
& $py -m radar moneyflow [subs] [--send]   # módulo J + secção Money flow (Telegram com --send)
& $py scriptsccumulation_ranking.py      # ranking de acumulação/distribuição (todo o universo)
& $py scripts	icker_check.py COHR NVDA    # sinais + money flow de uma lista de tickers
& $py -m radar test-alert            # Telegram (ou data/logs/telegram_outbox.txt sem token)
& $py -m radar run                   # 24/7: módulos a cada 15 min, preços às 23:15, saúde de hora a hora
& $py -m pytest -q
```

## Setup

```powershell
$env:UV_PYTHON_INSTALL_DIR = "$env:USERPROFILE\.uv\python"; uv venv "$env:USERPROFILE\.venvs\radar-eventos" --python 3.12
uv pip install --python "$env:USERPROFILE\.venvs\radar-eventos\Scripts\python.exe" -e ".[dev]"
Copy-Item .env.example .env   # e preencher as chaves
& "$env:USERPROFILE\.venvs\radar-eventos\Scripts\python.exe" scripts\smoke_test.py
```

A venv e os dados (`RADAR_DATA_DIR`) ficam fora do OneDrive: executáveis dentro da pasta sincronizada
são bloqueados neste PC e o DuckDB não combina com sincronização.
