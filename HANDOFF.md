# Handoff — retomar o Radar de Eventos noutro PC (2026-11-27)

Lê isto primeiro numa sessão nova do Claude Code. **PC novo acabado de copiar? Segue `SETUP_NOVO_PC.md`**
(instalação automática: `scripts/setup_novo_pc.ps1`). Especificação completa: `radar-de-eventos-prompt-v2.md`.
Estado detalhado: `README.md`.

## Onde estamos
- Dia 1 completo + módulo J (money flow) ligado; commits em `main` (último: módulo J).
- Radar 24/7 via tarefa agendada `RadarEventos` (`scripts/install_task.ps1`), alertas Telegram a funcionar.
- 70 testes a passar (`python -m pytest -q`).
- Dados (fora do git): `radar.duckdb` (~660 MB: universo 20k tickers, 14 M barras diárias desde 2021-11-29,
  sinais, scores, alertas) + `cache/` (~420 MB de respostas HTTP). Copiá-los evita refazer o bootstrap.

## Por fazer, por ordem
1. **SEC_USER_AGENT** no `.env` (formato `Nome email`) — o utilizador preenche-o; depois correr
   `python -m radar moneyflow sched_13d_13g` e verificar sinais 13D/13G.
2. ~~**Ranking de fundos 13F por alpha histórico**~~ — feito em 2026-11-27 (`radar/strategies/fund_alpha.py`,
   8 testes; ver README "Ranking de fundos 13F"). Fonte: Quiver `?date=` (histórico desde nov/2021), sem SEC.
   **A verificar:** o backfill corre em segundo plano (~10 h, job `money_flow:f13f_history`); depois do ranking
   das 02:30 correr `python -m radar funds --n 20` (com a tarefa parada) e ver se o top faz sentido
   (nº de compras, alpha, pesos). Afinar `min_buys`, `prior_buys`, `alpha_scale` no backtest do Dia 3.
3. ~~**Dia 2**~~ — feito em 2026-11-27 (ver README "Dia 2 — tempo quase real"): Form 4 + 8-K pela SEC (2 min),
   contratos do DoD (30 min), Kalshi/Polymarket (15 min), PEAD com Finnhub. **Falta:** o utilizador criar a
   `FINNHUB_API_KEY` (finnhub.io, grátis) e pô-la no `.env`; depois reiniciar a tarefa → o módulo E e a receita
   para a materialidade dos contratos ligam sozinhos. Rever `prediction_markets.yaml` (exposições provisórias).
4. **Dia 3:** backtest (insiders, contratos, Congresso, PEAD, 8-K, cada sub-sinal J); Dia 4 resumos/dashboard/paper (Alpaca).

## Decisões em vigor (não mudar sem perguntar)
- Só sinais e paper trading; nenhuma ordem real. Nenhum serviço pago novo sem aprovação.
- **Block trades:** Massive Starter não tem trades individuais → só agregados; upgrade NÃO aprovado.
- **Options flow:** desligado (pago, NÃO aprovado).
- Chaves só no `.env`; nunca imprimir chaves em terminal, logs ou commits.
- Só dados públicos/licenciados; respeitar rate limits (SEC ≤ 10 req/s com User-Agent identificado).
- Sem aconselhamento de investimento personalizado.
- Telegram: limpeza de chats ficou em pausa (manter só BotFather, Signals Channel MCO, ardizor alpha, RadarEventos).

## Armadilhas conhecidas
- DuckDB 2.x: consumir sempre os resultados (`fetchall`, `to_arrow_table`); `.pl()` não existe.
- A base fica bloqueada enquanto a tarefa corre: parar a tarefa antes de usar a CLI à mão.
- PowerShell 5.1: `.ps1` com acentos precisam de UTF-8 com BOM; o `.env` tem de ficar SEM BOM.
- Na consola Windows, `PYTHONIOENCODING=utf-8` para imprimir acentos/emoji.
- Venv fora de pastas sincronizadas (OneDrive bloqueava executáveis no PC antigo).
- `RADAR_DATA_DIR` no `.env` tem de apontar para a pasta de dados do PC novo.
- Claude Desktop (MSIX) virtualiza `AppData\Roaming`: Python instalado pelo uv a partir da app fica invisível
  para a tarefa agendada ("No Python at ..."). Python do uv em `%USERPROFILE%\.uv\python`
  (`UV_PYTHON_INSTALL_DIR`; o `setup_novo_pc.ps1` já trata disto).

## PC novo (2026-11-27)
- Instalado e a correr: dados em `C:\RadarData` (cópia; o original continua em
  `OneDrive\...\RadarEventos\data` e pode ser apagado), venv em `%USERPROFILE%\.venvs\radar-eventos`,
  tarefa `RadarEventos` em `Running`. 44 testes OK; Telegram OK.
- 13D/13G a funcionar (SEC_USER_AGENT preenchido): 164 sinais na 1.ª corrida → item 1 de "Por fazer" feito.
- Ranking de fundos 13F implementado (item 2); commit 2c4878a.
- Dia 2 implementado e a correr (70 testes). Git instalado neste PC (C:\Program Files\Git).
