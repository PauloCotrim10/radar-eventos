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
| Core (Signal, DuckDB, bus, scoring, universo, scheduler) | ✅ 70 testes (incl. módulo J, ranking 13F e Dia 2) |
| Universo + preços | ✅ 20 025 tickers (11 261 ativos), 14,0 M barras diárias desde 2021-11-29, 3 314 com market cap |
| Módulos B (insiders), C (contratos), I (Congresso) via Quiver | ✅ 1.ª ingestão: 929 / 5 / 850 sinais |
| Telegram | ✅ teste + 1.º resumo enviado (@Radar_paulo_bot) |
| Scheduler 24/7 (tarefa agendada `RadarEventos`) | ✅ a correr desde 2026-11-26 22:24 |
| Módulo J (money flow) | ✅ 2026-11-26 — 1.ª corrida: 13F 1 072, off-exchange 73, acumulação 26, short interest 127, ETFs 8 sinais. 13D/13G ligado em 2026-11-27 (164 sinais na 1.ª corrida). |
| Ranking de fundos 13F por alpha | ✅ código + testes (2026-11-27); histórico a descarregar em segundo plano (~10 h), 1.º ranking útil às 02:30 depois de acabar |
| **Dia 2** (2026-11-27) | ✅ B em tempo quase real (Form 4 + 8-K pela SEC, a cada 2 min), C com anúncios do DoD (30 min), G Kalshi/Polymarket (15 min). ⏳ E (PEAD) pronto mas parado até haver `FINNHUB_API_KEY`. 1.ª corrida: 9 compras de insiders, 9 sinais 8-K, 16 contratos DoD mapeados |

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

### Dia 2 — tempo quase real

| Módulo | Fonte e frequência | Como funciona |
|---|---|---|
| **B. Insiders** (`sec_realtime.py`) | Feed "getcurrent" da SEC, Form 4, a cada 2 min | Só emissores do universo; 2 pedidos por entrega (índice + XML). As compras "P" são convertidas para o formato Quiver e juntam-se às da Quiver (~15 min de atraso) no mesmo módulo: a mesma compra conta uma vez (ticker + nome + data + ações + preço), fica a hora de entrega mais cedo. Compras em planos 10b5-1 (`aff10b5One`) são ignoradas. Entregas lidas em `raw_events` (`sec/form4`). |
| **B. 8-K** (estratégia `sec_8k`) | Feed SEC 8-K, a cada 2 min (os Items vêm no feed, sem pedidos extra) | Items com leitura direcional: 1.01 contrato material (+), 1.02 fim de contrato (−), 1.03 falência (−−), 1.05 ciberataque (−), 2.01 aquisição concluída (+), 2.05 reestruturação (−), 2.06 imparidade (−), 3.01 aviso de delisting (−), 4.01 troca de auditor (−), 4.02 reexpressão de contas (−−), 5.01 mudança de controlo (+). +15 em small/mid caps; emendas valem metade. Só empresas com market cap no universo. |
| **C. Contratos DoD** (`dod.py`) | RSS de contratos do war.gov (ex-defense.gov), a cada 30 min; publicado ~22:00 Lisboa | Cada parágrafo é um contrato ≥ $7,5M. Empresa → ticker por `dod_aliases.yaml` (subsidiárias: Electric Boat → GD, Sikorsky → LMT, …) e depois pelo nome exato normalizado. Contratos com vários adjudicatários ("will compete") são ignorados. Entram no módulo C com `sub_type = "dod"`. **USAspending não é usada:** os contratos do DoD só lá aparecem com 90 dias de atraso. |
| **E. Resultados / PEAD** (`earnings.py`) | Finnhub (calendário com EPS/receita reais vs estimados), 23:45 seg–sex | Surpresa de EPS ≥ 10% (ou receita ≥ 3%) **e** confirmação no dia de reação: retorno vs SPY ≥ 3% no mesmo sentido com volume ≥ 1,5×. "amc" → reação na sessão seguinte. Horizonte 60 dias. Com a chave, a Finnhub dá também a receita anual para a materialidade dos contratos (em vez do market cap). **Parado até haver `FINNHUB_API_KEY`.** |
| **G. Prediction markets** (`prediction.py`) | Kalshi + Polymarket (APIs públicas), a cada 15 min | Mercados e tickers expostos em `prediction_markets.yaml` (lista inicial provisória). Sinal quando a probabilidade muda ≥ 10 pontos em 24h (as APIs dão o preço de há 24h) e o ticker ainda não reagiu no último fecho (< 1% no sentido esperado). |

### J. Money flow / smart money

`Signal.strategy = "money_flow"`, com `sub_type`:

| Prioridade | sub_type | Fonte | Papel |
|---|---|---|---|
| 1 | `sched_13d` / `sched_13g` | SEC EDGAR (grátis) | **Gatilho** quase em tempo real; alerta Telegram para 13D novo em small/mid cap. 13G pesa menos. |
| 2 | `f13f` | Quiver (hedge funds, top shareholders); SEC como backup | **Confirmação**: compradores − vendedores ≥ 3 no mesmo dia de entregas, **ponderados pelo ranking de fundos** (ver abaixo). Atraso de até 45 dias: backtest pela data de entrega. Próximo marco: 13F do Q4 2026, até meados de fev/2027. |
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

#### Ranking de fundos 13F por alpha histórico (`radar/strategies/fund_alpha.py`)

- **Histórico:** Quiver `/live/sec13fchanges?date=AAAAMMDD` (desde ~nov/2021, tickers já mapeados, páginas de
  10 000 linhas; ~50 páginas nos dias de prazo dos 13F). O job `money_flow:f13f_history` descarrega 120 páginas
  a cada 15 min (partilha o limite de 30 pedidos/min do Quiver) e guarda só as **compras com convicção**
  (posição nova ou reforço ≥ 50%, ≥ 100 mil USD, só ações) em `f13f_buys`; `f13f_days` regista os dias feitos.
- **Alpha:** retorno a 60 e 90 dias de calendário desde o 1.º fecho **depois** da entrega, menos o SPY. Emendas
  contam uma vez; o 1.º trimestre de cada fundo no histórico é ignorado (o Quiver marca tudo como "novo").
- **Ranking** (`fund_alpha`, job `money_flow:fund_ranking` às 02:30): alpha médio a 90 dias, só com horizontes
  já terminados, encolhido para 0 (`× n/(n+20)`). Peso = 1 + alpha encolhido / 5%, entre 0,5 e 2.
  Fundos com < 10 compras ou < 3 trimestres têm peso neutro 1.
- **Sinal:** `net_weighted` = Σ pesos dos compradores − Σ pesos dos vendedores, com o limiar `min_net_funds`;
  `meta.top_funds` = fundos com peso ≥ 1,5. Sem ranking, todos valem 1 (comportamento anterior).
- `python -m radar funds [--backfill N] [--rank]` mostra o estado do histórico e o top do ranking (com a tarefa parada).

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
  sources/     base (rate limit + retries + cache em disco), massive, quiver, sec_edgar, finra,
               dod, finnhub, prediction (Kalshi, Polymarket)
  strategies/  base (StrategyModule), insiders (B), sec_realtime (Form 4 + 8-K), contracts (C, + DoD),
               congress (I), earnings (E), prediction (G), money_flow (J), fund_alpha (ranking 13F)
prediction_markets.yaml   mercados de previsão → tickers expostos (módulo G)
dod_aliases.yaml          empresas/subsidiárias nos anúncios do DoD → ticker (módulo C)
  alerts/      telegram (modo outbox sem token), formatting (PT, Europe/Lisbon)
  app.py       orquestração: módulos → bus → DuckDB + scoring + alertas
  cli.py       python -m radar {ingest,top,moneyflow,funds,rescore,test-alert,health,run}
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
& $py -m radar funds --n 20                # ranking de fundos 13F por alpha (--backfill N, --rank)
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
