# Handoff — retomar o Radar de Eventos noutro PC (2026-11-27)

Lê isto primeiro numa sessão nova do Claude Code. **PC novo acabado de copiar? Segue `SETUP_NOVO_PC.md`**
(instalação automática: `scripts/setup_novo_pc.ps1`). Especificação completa: `radar-de-eventos-prompt-v2.md`.
Estado detalhado: `README.md`.

## Onde estamos
- Dia 1 completo + módulo J (money flow) ligado; commits em `main` (último: módulo J).
- Radar 24/7 via tarefa agendada `RadarEventos` (`scripts/install_task.ps1`), alertas Telegram a funcionar.
- 44 testes a passar (`python -m pytest -q`).
- Dados (fora do git): `radar.duckdb` (~660 MB: universo 20k tickers, 14 M barras diárias desde 2021-11-29,
  sinais, scores, alertas) + `cache/` (~420 MB de respostas HTTP). Copiá-los evita refazer o bootstrap.

## Por fazer, por ordem
1. **SEC_USER_AGENT** no `.env` (formato `Nome email`) — o utilizador preenche-o; depois correr
   `python -m radar moneyflow sched_13d_13g` e verificar sinais 13D/13G.
2. **Ranking de fundos 13F por alpha histórico** (sub-sinal `f13f`): histórico de entregas por fundo
   (Quiver se houver endpoint histórico; senão os data sets trimestrais públicos de 13F da SEC);
   retorno das compras a 60/90 dias desde a data pública vs SPY; peso do sinal por fundo. Com testes.
3. **Dia 2:** B e C quase em tempo real (Form 4 / 8-K na SEC, DoD), E (Finnhub — falta `FINNHUB_API_KEY`),
   G (Kalshi/Polymarket). Depois Dia 3 backtest (incl. cada sub-sinal J), Dia 4 resumos/dashboard/paper (Alpaca).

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
