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
4. ~~**Dia 3**~~ — backtest feito em 2026-11-27 (`radar/backtest/`, relatório em `reports/backtest_2026-11-27.md`):
   **nenhuma estratégia aprovada**; contra ações aleatórias da mesma dimensão só 13D/13G bull (+0,22%, t 2,5) e
   insiders bull (+0,26%, t 1,4) mostram algo; 8-K bull é pior que o aleatório.
   **Afinamento feito** (`python -m radar.backtest tune`, `reports/tuning_2026-11-27.md`): 20 hipóteses
   pré-registadas + 3 744 variantes, treino 2022–2024 / teste 2025–2026 → nada confirma; objetivo do utilizador
   (≥ 2× SPY fora da amostra) não atingido. Melhor candidato (não aprovado): insiders com 3+ compradores,
   detenção 60 sessões → teste +28% vs SPY +23%, DD 6%. Uma variante "2,6× SPY" (short de small caps em
   distribuição) era falsa: lucro de colapsos de ações de cêntimos, impossível de shortar → levou às correções do
   preço real e do custo de empréstimo.
   **Sinais novos:** PEAD por reação (8-K Item 2.02, sem Finnhub) testado → `pead_up` tem conteúdo (vs aleatório
   +0,80% t 3,1 treino / +0,57% t 1,7 teste) mas coberto −0,02% no teste: não confirma. 13F (`f13f_top`,
   `f13f_consensus`) testado com o histórico completo (backfill terminou 2026-11-27, 4,2 M compras): melhor que o
   aleatório nos dois períodos (consensus +0,39% t 3,5 / +0,34% t 2,2) mas coberto vs índice negativo → não confirma.
   Nada aprovado; 2× SPY não atingido. PEAD com surpresa vs estimativas continua à espera da FINNHUB_API_KEY.
5. ~~**Dia 4**~~ — feito em 2026-11-27 (README "Dia 4"): resumos 13:30/21:30/domingo, desempenho ao vivo
   (`radar/reports.py`, motor do backtest), export para `<dados>\dashboard` a cada 15 min, dashboard Streamlit
   (`dashboard/app.py`; `streamlit` no extra `dashboard`), paper trading (item 9).
6b. ~~**Dia 5**~~ — feito em 2026-11-27 (README "Dia 5"): maintenance.py (heartbeat, backup 03:30, cache, avisos de
   jobs, logs rotativos), módulos D/F/H. Vigilante externo instalado (tarefa RadarEventosWatchdog, 15 min).
6c. ~~**Dias 6–7**~~ — feito em 2026-11-27:
   - Backtest social com a Wikipedia (`python -m radar.backtest.social_bt`, `reports/social_wiki_2026-11-27.md`):
     2 382/3 314 empresas mapeadas, 1 827 eventos; treino +2,41% a 20d vs aleatório (t 2,4), teste +0,81% (t 0,9)
     → não confirma; peso social fica 0,3 sem multiplicador. Contacto da Wikimedia em `.env` (WIKIMEDIA_CONTACT).
   - Calibração (`python -m radar.backtest.calibrate --draws 5` → `calibration.yaml`): consenso 13F ×1,5 (t 6,0),
     PEAD subida ×1,39 (t 3,9), 13F top ×1,17, acumulação bull ×0,63 (t −3,7); com 1 só sorteio os efeitos < t 2
     trocavam de sinal (ruído) — usar sempre --draws.
   - Sinais 13F validados ao vivo: sub-sinal money_flow `f13f_conviction` (f13f_consensus + f13f_top, mesma lógica
     do backtest); backfill de 13F lê também os dias recentes ainda abertos.
6d. **Dias 8–34 — em modo automático** (README "Dias 8–34"): recalibração ao vivo aos domingos 17:45
   (`calibration_live.yaml`), estado go / no-go aos domingos 18:10 (`radar/gonogo.py`, com proteção t ≥ 2 no backtest
   recente), decisão final agendada para 2026-12-29 19:00. Estado inicial: nenhuma GO. **Bloqueios do utilizador:**
   chaves Demo do eToro (sem elas o paper do short de gaps não arranca e o go/no-go dele fica com 0 trades),
   FINNHUB_API_KEY. **X/TikTok (dias 11–15): o utilizador decidiu (28/11) ficar só com fontes gratuitas; pagos = 2.ª fase, depois de
   retorno positivo no paper trading.** Desligados em config; código pronto
   (`radar/core/budget.py` SpendGuard + tabela `api_spend`; `XSource` 4×/dia; `ApifyTikTokSource` 1×/dia, actor
   clockworks~tiktok-scraper, `maxTotalChargeUsd` por corrida + uso mensal lido do Apify). Avisos no Telegram a 80% e
   100%; a 100% param até ao mês seguinte. Gratuitas novas: firehose do Bluesky (Jetstream, `radar/sources/jetstream.py`,
   thread contínua iniciada em `radar run`), Mastodon em 3 instâncias, Google News RSS. Reddit/Lemmy/Trends testados e
   rejeitados (README "Fontes gratuitas exploradas").
6. **Módulo A (social)** — feito em 2026-11-27 (README "A. Social arbitrage"): Wikipedia, HN, Mastodon, GDELT
   ligados; Bluesky/YouTube/Instagram à espera de credenciais; firehose do Bluesky + Google News ligados; X/TikTok pagos na 2.ª fase;
   Facebook sem API. Contacto da Wikimedia resolvido (WIKIMEDIA_CONTACT no .env); backtest feito (item 6c).
7. **Subidas explosivas** (`python -m radar.backtest.explosive`, `reports/explosive_2026-11-27.md`): 0,1% dos dias;
   ~58% têm 8-K antes da abertura (2.02 resultados, 7.01, 8.01, 1.01); insiders/Congresso/13D antes NÃO antecipam
   (lift ≈ 1). Comprar na abertura com gap perde (−1,5% a −5% por trade); "8-K + gap" passa no treino e falha no
   teste. Observação a verificar (não pré-registada): gaps ≥ 10% após pico de volume caem −7% a −12% em 5 sessões
   em treino E teste → candidato a short, mas com os problemas de empréstimo/locate em small caps.
   O utilizador pediu "3% ao dia de média": explicado que não é atingível de forma sustentada.
8. **Short de gaps após pico de volume — verificado** (`python -m radar.backtest.short_fade`,
   `reports/short_fade_2026-11-27.md`): gap ≥ +10% na abertura + volume da véspera ≥ 3× → short na abertura.
   Preço real ≥ $5, empréstimo 50%/ano: +5% (1 sessão) a +8% (5 sessões) por trade, t 6–9, positivo em todos os anos
   e liquidez L/M/S; concentração moderada (top 10 tickers = 17%). O open diário = abertura das 9:30 (verificado com
   barras de 1 min em 40 eventos: diferença 0,0%). Riscos: cauda enorme (pior 1% perde > 100%, pior trade −500% sem
   stop); com stop +30% a média cai para ~+3,8% (5 sessões); carteira 5%/trade, stop +30%: CAGR ~+36–53%, DD 15–20%.
   **Não validado fora da amostra** (regra descoberta com todo o histórico); locate/custo real de empréstimo
   desconhecidos (Alpaca só faz short em easy-to-borrow).
9. **Paper trading do short de gaps — construído** (`radar/paper/short_fade.py`, `radar/sources/alpaca.py`, 4 jobs no
   horário de NY, tabela `paper_trades`; README "Paper trading"). O utilizador tem conta eToro → corretora por defeito
   = **eToro DEMO** (`radar/sources/etoro.py`, `radar/paper/brokers.py`; só caminhos `/demo/`; short por CFD).
   Alpaca PAPER continua como alternativa. **Parado até o utilizador pôr `ETORO_API_KEY` + `ETORO_USER_KEY` (chave
   criada com Environment = Demo) no `.env` e reiniciar a tarefa.** Primeira entrada possível: 9:31 NY da sessão
   seguinte à 1.ª lista (19:30 NY). A API do eToro foi implementada pela documentação e testada só com simulação:
   na 1.ª execução real (demo) confirmar nomes de campos (ex.: `unrealizedPnL`, formato de `date` nas cotações).

## Fase 0b — bússola SPY (aprovada pelo utilizador em 2026-12-03, só paper)
- **Divergência RSI 1h** (`radar/trading/divergence.py`, config `divergence_rsi`): só long, só com o SPY em ALTA (R1:
  > MM20 a subir e > MM50, no fecho anterior); 20 ETFs; risco 1%/trade, exposição ≤ 5×; stop no fundo −0,5%, alvo 3R,
  saída às 30 sessões. Tabela `div_trades`. Verificações 9:35 e HH:17 (10–15 h NY); gestão às :02/:32.
- **Momentum ações top 20** (`radar/trading/momentum.py`, config `momentum_stocks`): abre/rebalanceia de 21 em 21 sessões
  só com R2 em ALTA (SPY > MM200 e MM50 > MM200); LATERAL mantém; BAIXA fecha tudo. 50% do capital, 1×, stop de
  catástrofe −50%. Exclui ações com saltos > 50% num dia (dados errados). Tabelas `mom_trades`, `mom_rebalances`.
  Fora do break-even/trailing/aperto de stop (`positions_review.exempt`).
- **Shorts desligados**: `market_regime.allow_shorts: false` (Consolidação+ORB) e `paper_trading.short_fade.enabled: false`.
- Cripto retirada de `assets_247`. Base: `Fase0b_Bussola_SPY.xlsx` e o relatório da fase 0 (secção "Fase 0b").
- `tests/test_f13f_live.py::test_money_flow_sub_uses_store` já falhava antes (depende da data).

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
