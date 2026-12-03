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
| **Dias 8–34** | ⏳ Automático: recalibração ao vivo e estado go / no-go aos domingos, decisão final a 2026-12-29. Bloqueado no utilizador: chaves Demo do eToro (paper), FINNHUB_API_KEY (PEAD com estimativas). Social só com fontes gratuitas (firehose do Bluesky, Mastodon ×3, Wikipedia, HN, GDELT, Google News); X/TikTok pagos ficam para a 2.ª fase |
| **Dias 6–7** (2026-11-27) | ✅ Backtest social com a Wikipedia (não confirma no teste), calibração dos pesos por estratégia:direção (5 sorteios), sinais 13F validados ao vivo. 122 testes |
| **Dia 5** (2026-11-27) | ✅ Robustez (heartbeat, backup diário, logs rotativos, limpeza de cache, avisos de jobs; vigilante externo opcional) e módulos D (App Store, patentes), F (recompras, spin-offs) e H (notas manuais, watchlist). 113 testes |
| **Dia 4** (2026-11-27) | ✅ Resumos pré-abertura/pós-fecho/semanal no Telegram, desempenho ao vivo dos sinais, dashboard Streamlit (8 separadores), paper trading do short de gaps (eToro demo, à espera das chaves). 103 testes |
| **Dia 3** (2026-11-27) | ✅ Backtest a correr (`radar/backtest/`, 80 testes no total): 356 mil sinais históricos, 218 mil trades. **Nenhuma estratégia aprovada** — ver [reports/backtest_2026-11-27.md](reports/backtest_2026-11-27.md). PEAD e f13f ainda fora |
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
| 10 | A. Social alpha | YouTube, Bluesky, Mastodon, HN; X/TikTok pagos com teto mensal |

### Dia 2 — tempo quase real

| Módulo | Fonte e frequência | Como funciona |
|---|---|---|
| **B. Insiders** (`sec_realtime.py`) | Feed "getcurrent" da SEC, Form 4, a cada 2 min | Só emissores do universo; 2 pedidos por entrega (índice + XML). As compras "P" são convertidas para o formato Quiver e juntam-se às da Quiver (~15 min de atraso) no mesmo módulo: a mesma compra conta uma vez (ticker + nome + data + ações + preço), fica a hora de entrega mais cedo. Compras em planos 10b5-1 (`aff10b5One`) são ignoradas. Entregas lidas em `raw_events` (`sec/form4`). |
| **B. 8-K** (estratégia `sec_8k`) | Feed SEC 8-K, a cada 2 min (os Items vêm no feed, sem pedidos extra) | Items com leitura direcional: 1.01 contrato material (+), 1.02 fim de contrato (−), 1.03 falência (−−), 1.05 ciberataque (−), 2.01 aquisição concluída (+), 2.05 reestruturação (−), 2.06 imparidade (−), 3.01 aviso de delisting (−), 4.01 troca de auditor (−), 4.02 reexpressão de contas (−−), 5.01 mudança de controlo (+). +15 em small/mid caps; emendas valem metade. Só empresas com market cap no universo. |
| **C. Contratos DoD** (`dod.py`) | RSS de contratos do war.gov (ex-defense.gov), a cada 30 min; publicado ~22:00 Lisboa | Cada parágrafo é um contrato ≥ $7,5M. Empresa → ticker por `dod_aliases.yaml` (subsidiárias: Electric Boat → GD, Sikorsky → LMT, …) e depois pelo nome exato normalizado. Contratos com vários adjudicatários ("will compete") são ignorados. Entram no módulo C com `sub_type = "dod"`. **USAspending não é usada:** os contratos do DoD só lá aparecem com 90 dias de atraso. |
| **E. Resultados / PEAD** (`earnings.py`) | Finnhub (calendário com EPS/receita reais vs estimados), 23:45 seg–sex | Surpresa de EPS ≥ 10% (ou receita ≥ 3%) **e** confirmação no dia de reação: retorno vs SPY ≥ 3% no mesmo sentido com volume ≥ 1,5×. "amc" → reação na sessão seguinte. Horizonte 60 dias. Com a chave, a Finnhub dá também a receita anual para a materialidade dos contratos (em vez do market cap). **Parado até haver `FINNHUB_API_KEY`.** |
| **G. Prediction markets** (`prediction.py`) | Kalshi + Polymarket (APIs públicas), a cada 15 min | Mercados e tickers expostos em `prediction_markets.yaml` (lista inicial provisória). Sinal quando a probabilidade muda ≥ 10 pontos em 24h (as APIs dão o preço de há 24h) e o ticker ainda não reagiu no último fecho (< 1% no sentido esperado). |

### Dia 3 — backtest (`radar/backtest/`)

```powershell
Stop-ScheduledTask RadarEventos; & $py -m radar.backtest snapshot; Start-ScheduledTask RadarEventos   # ~1 min parado
& $py -m radar.backtest run [--refresh] [--only insiders contracts ...]                               # radar continua a correr
```

- **Snapshot:** `prices_daily` e `tickers` exportados para parquet (`<dados>\backtest\snapshot`), para o backtest não
  precisar da base bloqueada pela tarefa 24/7.
- **Histórico de sinais** (guardado em `<dados>\backtest\history`, só se descarrega uma vez): Quiver insiders e
  contratos por páginas, Congresso pelo bulk, 8-K pela API submissions da SEC, 13D/13G pelos índices diários da SEC,
  acumulação por volume calculada dia a dia a partir dos preços. Os sinais saem dos **mesmos módulos** do radar.
- **Event study** (`engine.py`): entrada no fecho da 1.ª sessão de NY em que o sinal já era público (depois das
  15:30 de NY ou só com data → sessão seguinte); universo point-in-time (volume médio 20d ≥ $2M, preço ≥ $2);
  saídas a 1/5/20/60 sessões; deslistadas saem no último preço; custos de ida e volta por market cap
  (10/20/40/80 pb, 50 se desconhecido); retorno anormal vs SPY e IWM; bear = vendido.
- **Comparações:** sinais aleatórios (mesmo dia e direção, universo líquido), walk-forward anual do limiar de
  strength (escolhido só com trades já fechados), confluência com outra estratégia nos 30 dias anteriores,
  por tipo de evento, market cap e setor.
- **Aprovação** (20 sessões): n ≥ 30; média > 0 vs SPY e vs IWM; t ≥ 2; média > 0 fora da amostra; melhor que
  aleatório; max drawdown da carteira mensal < 15%. Resultado em `<dados>\backtest\reports\backtest_<data>.md`
  e `<dados>\backtest\approved.json` (lido pelo paper trading no Dia 4).
- **Aleatório comparável:** ação comum líquida da mesma classe de market cap, mesmo dia, mesma direção (sem ETFs:
  os alavancados/inversos decaem e enviesavam a base). É a medida que isola o efeito do sinal da deriva do universo.

**Afinamento (2026-11-27, `python -m radar.backtest tune`, [reports/tuning_2026-11-27.md](reports/tuning_2026-11-27.md)):**
20 hipóteses pré-registadas + 3 744 variantes (detenção 1–60 sessões), seleção só em 2022–2024, teste 2025–2026.
Nenhuma confirma; o objetivo "≥ 2× o SPY fora da amostra" não foi atingido. As variantes que parecem 2–3,6× o SPY
no treino caem para −1,4× a 1,2× no teste (sobreajuste). Correções feitas pelo caminho: filtro de preço com o preço
REAL do dia (splits da Massive; antes passavam ações de cêntimos), vendas a descoberto só ≥ $5 e com custo de
empréstimo (1/3/10% ao ano), aleatório comparável por liquidez point-in-time.

**Sinais novos (2026-11-27):**
- **PEAD por reação** (`signals.earnings_reaction`, sem Finnhub): 8-K com Item 2.02 + reação no 1.º dia ≥ ±4% vs
  SPY com volume ≥ 2×; entrada na sessão SEGUINTE à reação (só a deriva). 19 367 sinais. `pead_up` é o 1.º sinal
  com conteúdo consistente: vs aleatório comparável +0,80% (t 3,1) no treino e +0,57% (t 1,7) no teste, mas o
  retorno coberto no teste é −0,02% → não confirma e fica longe de 2× SPY. `pead_down` não funciona.
- **13F** (`signals.f13f_signals`): `f13f_top` (compra com convicção de fundo com peso ≥ 1,5 num ranking refeito
  no início de cada trimestre só com horizontes já terminados) e `f13f_consensus` (3+ fundos no mesmo ticker e
  trimestre). O snapshot passa a incluir `f13f_buys` (4,2 M compras, nov/2021 → nov/2026). Resultado: os fundos
  escolhem ações melhores que o aleatório da mesma liquidez nos dois períodos (`f13f_consensus` +0,39% t 3,5 no
  treino / +0,34% t 2,2 no teste; `f13f_top` +0,38% t 4,4 / −0,10%), mas o retorno coberto vs índice é negativo
  (−0,09% a −0,45%) → não confirma. Procura alargada (5 040 variantes) continua a escolher shorts de PEAD em
  large caps que falham no teste (carteira −24% a −32% vs SPY +23%). **Nada aprovado; objetivo 2× SPY não atingido.**

**1.º resultado (2026-11-27, nov/2021 → nov/2026):** nenhuma estratégia aprovada. A deriva do universo domina: SPY
+54% vs IWM +21%; uma small cap líquida ao acaso perdeu ~1,2% para o SPY por 20 sessões (líquido de custos), por
isso quase todos os sinais "bull" perdem para o SPY e os "bear" ganham. Contra o aleatório comparável, o melhor é
13D/13G bull (+0,22%, t 2,5) e insiders bull (+0,26%, t 1,4); os 8-K "bull" (sobretudo Item 1.01) são **piores**
que o aleatório (−0,46%, t −2,7). Contratos: só 57 trades (limiar de 1% do market cap muito raro).

### A. Social arbitrage (`radar/sources/social.py`, `radar/strategies/social.py`)

Deteta **crescimento exponencial** do volume de menções de marcas/produtos ligados a tickers
(`social_keywords.yaml`, 25 marcas iniciais: Hoka/UGG → DECK, Celsius → CELH, Duolingo → DUOL, …).

| Fonte | Estado | Notas |
|---|---|---|
| Wikipedia (visualizações) | ✅ ligado | histórico de 60 dias logo no início; a Wikimedia pede contacto no User-Agent (`sources.social.wikipedia.contact`), sem ele responde 429 |
| Hacker News (Algolia) | ✅ ligado | contagens por dia, com histórico |
| Mastodon (hashtags) | ✅ ligado | 3 instâncias (mastodon.social, mastodon.online, mas.to), repetidos federados removidos por `uri`; de hora a hora; autores únicos |
| **Bluesky — firehose (Jetstream)** | ✅ ligado | **todos** os posts públicos em tempo real, grátis e sem conta (~14 posts/s em inglês); contagem por hora e autores únicos; retoma pelo cursor depois de reinícios (`jetstream_cursor.json`); frases por marca em `match` (social_keywords.yaml) |
| Google News (RSS) | ✅ ligado | grátis; artigos por dia (últimos 7 dias); máx. ~100 por consulta → satura em marcas muito faladas |
| GDELT (notícias) | ✅ ligado | 1 pedido / 30 s; o GDELT limita por IP e pode responder 429 |
| Bluesky (pesquisa) | ➖ substituído | pela firehose (cobertura total, sem login); só usada se a firehose for desligada |
| YouTube | ⏳ precisa de `YOUTUBE_API_KEY` | grátis, 10 000 unidades/dia (100 por pesquisa) |
| Instagram | ⏳ precisa de `IG_ACCESS_TOKEN` + `IG_USER_ID` | Graph API com conta Business; máx. 30 hashtags / 7 dias |
| X | ⏸ 2.ª fase | **pago** ($0,005 por pedido a `/2/tweets/counts/recent`); código pronto com teto mensal; ligar só depois de retorno positivo no paper trading |
| TikTok | ⏸ 2.ª fase | **pago** via Apify; código pronto com teto mensal; ligar só depois de retorno positivo no paper trading |
| Facebook | ❌ | sem API pública de pesquisa de posts desde o fim do CrowdTangle (2024) |

**Detetor** (função pura `exponential_growth`): janela de 7 dias vs base de 28 dias; declive de ln(contagem),
R² ≥ 0,6, duplicação ≤ 7 dias, últimos 3 dias ≥ 3× a mediana da base, z ≥ 3 e volume mínimo por fonte.
Confirmação entre fontes (+10 de força e +0,1 de confiança por fonte extra). Autores únicos / publicações < 0,3 →
`social_bot_activity` (neutro); cashtags em micro/small caps → `social_pump_risk` (neutro). Jobs: incrementais de
hora a hora, diários às 06:10 (Lisboa). Ainda **não tem backtest** (a Wikipedia dá histórico desde 2015: próximo passo).

### Dias 8–34 — automático: afinar com dados reais e decisão go / no-go

Estes dias são sobretudo **tempo real**: sinais ao vivo e paper trading a acumular. O radar faz sozinho:

| Quando (Lisboa) | O quê |
|---|---|
| domingo 17:45 | **Recalibração ao vivo** (`calibration_live.yaml`): ajuste = 1 + 0,05 × t do retorno ao vivo vs IWM a 20 sessões (±4 → ×0,8–1,2), só com ≥ 30 sinais fechados; multiplica o `calibration.yaml` do backtest e recarrega o score |
| domingo 18:10 | **Estado go / no-go** (`radar/gonogo.py`) no Telegram e em `reports/gonogo_<data>.md` |
| 2026-12-29 19:00 (dia ~34) | **Decisão final go / no-go** (`reports/gonogo_final_2026-12-29.md`) |

Critérios (especificação, secção 7) por estratégia: ≥ 30 trades (backtest recente 12 meses + ao vivo/paper); retorno a
20 sessões acima do IWM depois de custos no backtest recente **com t ≥ 2** (proteção acrescentada: sem ela, +0,02% do
Congresso passava) e ao vivo (≥ 10 trades); drawdown < 15%; ao vivo coerente com o backtest (mesmo sinal ou < 2 erros-
padrão). Estado em 2026-11-27: **nenhuma GO** — o backtest dos últimos 12 meses não bate o IWM em nenhuma estratégia
de sinais e o paper ainda não começou. GO nunca é ordem: a decisão de dinheiro real é do utilizador.

### Dias 6–7 — social com dados reais e calibração dos pesos

- **Backtest social** (`python -m radar.backtest.social_bt`, [reports/social_wiki_2026-11-27.md](reports/social_wiki_2026-11-27.md)):
  dicionário automático empresa → artigo da Wikipedia (2 382 de 3 314 empresas + 25 marcas), visualizações diárias
  desde 2015, o mesmo detetor exponencial do radar (verificado por teste), 1 827 eventos. Treino 2022–2024: +2,41% a 20
  sessões vs ação ao acaso (t 2,4); teste 2025–26: +0,81% (t 0,9) → **não confirma**; o módulo social fica com peso
  0,3 e é medido ao vivo. Precisa de `WIKIMEDIA_CONTACT` no `.env` (política da Wikimedia).
- **Calibração dos pesos** (`python -m radar.backtest.calibrate --draws 5` → `calibration.yaml`, lido pelo score):
  multiplicador por estratégia:direção = 1 + 0,1 × t (±5; metade se treino/teste discordam; 1 se n < 100), com a
  base aleatória = média de 5 sorteios (com 1 só sorteio efeitos abaixo de t ≈ 2 trocavam de sinal). Destaques:
  consenso de fundos 13F ×1,5 (t 6,0), PEAD de subida ×1,39 (t 3,9), fundos 13F top ×1,17, acumulação bull ×0,63.
- **13F validado ao vivo**: sub-sinal `money_flow:f13f_conviction` gera `f13f_consensus` (3.º fundo com convicção no
  mesmo ticker/trimestre) e `f13f_top` (fundo com peso ≥ 1,5), com a mesma lógica do backtest; o histórico de 13F
  lê também os dias recentes ainda abertos (sinais a minutos da Quiver).

### Dia 5 — robustez e módulos D, F, H

**Robustez** (`radar/core/maintenance.py`):

| O quê | Quando | Notas |
|---|---|---|
| Heartbeat `<dados>\heartbeat.json` | 5 min | lido pelo vigilante externo |
| Backup da base (EXPORT DATABASE parquet) | 03:30 Lisboa | `<dados>\backups\AAAAMMDD`, guarda 3 (~4 s) |
| Limpeza da cache HTTP | domingo 04:00 | apaga respostas com > 180 dias |
| Jobs que rebentam | sempre | `job:<id>` em source_health + aviso no Telegram (máx. 1 por job a cada 6 h; limpa quando volta a correr) |
| Logs | — | `radar.log` rotativo (10 MB × 5) |
| Vigilante externo (`scripts/watchdog.py`) | 15 min | **opcional, tarefa agendada à parte** (`scripts\install_watchdog.ps1`): se não houver heartbeat há > 20 min, tenta arrancar a tarefa e avisa no Telegram |

**F. Eventos estruturais** (`radar/strategies/structural.py`, de hora a hora): pesquisa de texto completo da SEC nos
8-K e anexos — **novos programas de recompra** (≈ 24 anúncios em 14 dias) e **spin-offs** anunciados pela
empresa-mãe. Só data de entrega (sem hora) → entrada na sessão seguinte. Mudanças em índices: sem fonte gratuita.

**D. Dados alternativos** (`radar/strategies/altdata.py`, 07:05 Lisboa): ranking diário top 100 grátis/pagas da App
Store dos EUA (`appstore_ranks`); sinal quando uma app de uma editora cotada (`app_publishers.yaml`, ~60 editoras)
entra no top 10 ou sobe ≥ 30 lugares (só com ≥ 3 dias de histórico). Patentes (Quiver) acumuladas; sinal de pico
(≥ 3× a média mensal) só com ≥ 90 dias de histórico. Wikipedia/GDELT: no módulo social. Google Trends: sem API oficial.

**H. Watchlist e notas manuais** (`radar/strategies/watchlist.py`): `notes.yaml` (relido a cada 15 min) → sinais
`manual_note` com peso próprio; ⚠️ só informação pública. A watchlist do setor (`config.yaml` → `watchlist`) aparece no
resumo pré-abertura.

### Dia 4 — resumos, dashboard e desempenho ao vivo (`radar/reports.py`, `dashboard/app.py`)

| Quando (Lisboa) | O quê |
|---|---|
| 13:30 seg–sex | **Pré-abertura** (Telegram): melhores sinais das últimas 24h, top 10 tickers, eventos (8-K, DoD, prediction markets, social), money flow, paper trading e lista de vigilância do short de gaps |
| 21:30 seg–sex | **Pós-fecho**: como se mexeram hoje os tickers com sinais (48h) e com alertas (24h), por estratégia, no sentido do sinal, vs SPY (fechos da Massive com 15 min de atraso); posições paper |
| domingo 18:00 | **Semanal**: sinais da semana, **desempenho ao vivo** por estratégia (retorno anormal vs SPY a 1/5/20 sessões, com custos, mesma regra de entrada do backtest), alertas, paper, fontes com falhas |
| a cada 15 min | Export de parquets para `<dados>\dashboard` (o dashboard nunca abre a base, que está bloqueada pelo radar) |

```powershell
& $py -m radar report pre            # pré-visualizar um resumo (pre | post | weekly); --send envia para o Telegram
& $py -m streamlit run dashboard\app.py   # dashboard em http://localhost:8501 (pode correr com o radar ligado)
```

Dashboard (Streamlit; `uv pip install ... --extra dashboard`): visão geral, ranking (top 50), sinais (filtros e
links de evidência), ticker (preço com marcas dos sinais), desempenho ao vivo por estratégia, paper trading (P&L
acumulado, posições, lista), social (menções por fonte) e saúde das fontes.

### Paper trading — short de gaps após pico de volume (`radar/paper/short_fade.py`)

Candidato do backtest ([reports/short_fade_2026-11-27.md](reports/short_fade_2026-11-27.md)), **não validado fora da
amostra**: o paper trading serve para o medir ao vivo. **Só simulação**, numa de duas corretoras
(`paper_trading.short_fade.broker` no `config.yaml`; interface comum em `radar/paper/brokers.py`):

- **eToro DEMO** (por defeito) — `radar/sources/etoro.py` (Public API); o cliente recusa qualquer caminho de
  negociação sem `/demo/`. Short = CFD (`sellShort`, alavancagem 1, stop-loss no próprio pedido); só ações com
  `leverageConfigs` de direção "short". Sem relógio de mercado na API: horário da NYSE com feriados. Saída = fecho a
  mercado às 15:45 NY; preço de saída de um stop fica ≈ nível do stop (o eToro não o devolve diretamente).
  Chaves: `ETORO_API_KEY` + `ETORO_USER_KEY` de ambiente **Demo**.
- **Alpaca PAPER** — `radar/sources/alpaca.py`; recusa qualquer endpoint que não seja `paper-api.alpaca.markets`;
  short só em ações easy-to-borrow; saída por ordem ao fecho (MOC). Chaves: `ALPACA_API_KEY` + `ALPACA_SECRET`.

| Hora (NY) | Job | O quê |
|---|---|---|
| 19:30 (véspera) | `paper:watchlist` | volume ≥ 3× a média de 20 sessões, fecho ≥ $5, liquidez ≥ $2M/dia |
| 9:31 | `paper:enter` | gap (preço IEX / fecho anterior) ≥ +10%, ação shortable e easy-to-borrow → venda a descoberto de 5% do capital (máx. 5 por dia, maiores gaps) + stop de compra GTC a +30% |
| 15:45 | `paper:exit` | 5.ª sessão: cancela o stop e recompra ao fecho (ordem MOC) |
| 16:15 | `paper:reconcile` | preços de execução, stops disparados, P&L (`paper_trades`) + resumo no Telegram |

Parâmetros em `config.yaml` → `paper_trading.short_fade`. **Arranca só com as chaves da corretora escolhida no `.env`**
(depois reiniciar a tarefa). Também reconcilia de hora a hora durante a sessão (apanha stops cedo).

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

## Trading da fase 0b — bússola SPY (eToro DEMO, aprovado 2026-12-03)

Backtest walk-forward 2021–26 (`Fase0b_Bussola_SPY.xlsx`): com a bússola SPY só o lado long ganha. Em produção, só paper:
- **Divergência RSI 1h** — `radar/trading/divergence.py` (config `divergence_rsi`): long com o SPY em ALTA (R1), 20 ETFs,
  risco 1%/trade, exposição ≤ 5×, stop no fundo, alvo 3R, 30 sessões. Backtest: 33%/ano, queda máx. −9,5%.
- **Momentum ações top 20** — `radar/trading/momentum.py` (config `momentum_stocks`): R2 (MM50/MM200) em ALTA abre,
  LATERAL mantém, BAIXA fecha; 50% do capital a 1×. Backtest: ~50%/ano, queda máx. −46%.
- **Disjuntores e kill switch** — `radar/trading/risk_guard.py` (config `risk_guard`; `python -m radar killswitch …`).
- **Relatório demo vs backtest** — `radar/trading/demo_report.py`, domingo 18:20; portão: 4–8 semanas e 30 trades.
- Shorts desligados, Tendência em ações pausada, cripto fora. Operação: ver `RUNBOOK.md`.

## Calendário

- **Dia 1:** setup, smoke test, core (universo, `Signal`, scoring, DuckDB, scheduler), ingestão Quiver e preços Massive, primeiro alerta de teste.
- **Dia 2:** B e C em tempo quase real (SEC EDGAR + DoD), E (Finnhub), G (Kalshi/Polymarket). Alertas reais.
- **Dia 2–3:** **J. Money flow**: primeiro 13D/13G, acumulação por volume e 13F (Quiver); depois off-exchange, FINRA (short volume e short interest) e ETFs.
- **Dia 3:** backtest de insiders, contratos, Congresso, PEAD e **cada sub-sinal de money flow e combinações**.
- **Dia 4:** resumos diários, dashboard, arranque do paper trading.
- **Dia 5:** robustez, módulos D, F e H.
- **Dias 6–15:** social só com fontes gratuitas; X/TikTok pagos (código pronto, teto mensal) na 2.ª fase, depois de retorno positivo no paper trading.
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

`python -m radar killswitch on|off|status [--close-all]` · `python -m radar demo-report [--send]` (ver `RUNBOOK.md`)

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

### Fontes pagas e teto de gastos (2.ª fase — desligadas)

`radar/core/budget.py` regista cada pedido pago na tabela `api_spend` (custo estimado; no Apify usa também o uso
mensal que o próprio Apify reporta). Antes de cada pedido verifica o teto do mês civil (UTC) definido em
`config.yaml` (`sources.social.x.monthly_cap_usd`, `sources.social.tiktok.monthly_cap_usd`). Avisa no Telegram a 80%
e a 100%; a 100% a fonte pára até dia 1. O TikTok reparte o que resta do mês pelos dias que faltam, por isso nunca
gasta o mês todo de uma vez. Pôr o **mesmo teto nas consolas** (X: Spending limit; Apify: Monthly usage limit) — é a
primeira barreira; a do radar é a segunda.

### Fontes gratuitas exploradas (28/11/2026)

| Fonte | Resultado |
|---|---|
| Bluesky Jetstream | ✅ ligada — firehose completa, sem conta |
| Mastodon (várias instâncias) | ✅ mastodon.social, mastodon.online, mas.to; mstdn.social recusa (422) |
| Google News RSS | ✅ ligada |
| Reddit | ❌ `search.json` 403 e `search.rss` 404 sem OAuth; a API exige app aprovada |
| Lemmy | ❌ a pesquisa devolve resultados sem relação com a palavra (inútil) |
| Bluesky pesquisa pública | ❌ 403 sem login (substituída pela firehose) |
| Google Trends | ❌ sem API oficial aberta; as bibliotecas não oficiais são bloqueadas com frequência |
| YouTube | ⏳ grátis mas precisa de `YOUTUBE_API_KEY` (Google Cloud) |
| Instagram | ⏳ grátis mas precisa de conta Business + `IG_ACCESS_TOKEN` |

Robustez: as tarefas falhadas com o PC a dormir/desligado correm ao acordar (tolerância de 6 h; as ordens de paper
continuam com 5 min), e as recolhas sociais diárias correm sempre 3 min depois de cada arranque.

### Atalhos (duplo clique) — pasta `Atalhos/`

| Ficheiro | Faz |
|---|---|
| `1 - Abrir Dashboard.bat` | painel Streamlit em http://localhost:8501, em segundo plano e só neste PC (`scripts/dashboard.ps1`: se já estiver a correr só abre o browser; senão arranca-o sem janela) |
| `2 - Estado do Radar.bat` | resumo na consola (`scripts/estado.py`): radar vivo?, paper trading, go/no-go, ranking, alertas, social, fontes com erro |
| `3 - Reiniciar Radar.bat` | pára e arranca a tarefa RadarEventos (depois de mudar `.env`/config) |
| `4 - Parar Radar.bat` / `5 - Iniciar Radar.bat` | parar (com confirmação; o vigilante volta a ligá-lo) / arrancar |
| `6 - Ver Log ao Vivo.bat` | registo em tempo real |
| `7 - Relatorios e Pasta de Dados.bat` | abre `reports/` e a pasta de dados |

No Ambiente de Trabalho: "Radar - Dashboard", "Radar - Estado" e "Radar - Todos os atalhos". Nenhum atalho abre a base
DuckDB (está sempre em uso pelo radar): leem os ficheiros exportados a cada 15 min. O Streamlit corre em modo
headless (`.streamlit/config.toml`) para não ficar parado na pergunta de email da 1.ª vez.

### Camada técnica, eventos e modo shadow (29/11/2026)

- Investigação: `python -m radar.technical.run`, `python -m radar.technical.run_events`,
  `python -m radar.technical.run_events_broad` → `reports/technical_*.md`, `events_*.md`, `events_broad_*.md`.
  Plano e resultados: `docs/TECHNICAL_RADAR_RECONNAISSANCE.md`. Política de risco: `config/trading_policy.yaml`.
- Antes de qualquer estratégia, o estado do ticker por escala (consolidação / alta / baixa; 20 / 60 / 200 sessões):
  `radar/technical/state.py`.
- **Shadow** (`technical.shadow` em config.yaml): a política oficial com filtro de estado corre todos os dias úteis às
  19:45 NY, sem enviar ordens; resultados no Telegram e no separador "Shadow (técnico)" do dashboard.
  DEMO / VIRTUAL — NÃO É DINHEIRO REAL. Ordens Demo só com OK explícito (`execution.demo_order_writes`).

### RSI semanal < 24 → long em 2 pernas na eToro DEMO (29/11/2026, decisões do utilizador)

Objetivo: muitas posições pequenas que apanhem movimentos muito grandes (semanas, meses, anos).
- **Armar** (sexta 23:50, sábado 10:00 e a cada arranque do radar): ações ordinárias com preço ≥ $5 e volume ≥ $10M/dia
  com RSI(14) semanal < 24 numa semana completa ficam armadas 8 semanas (`rsi_armed`). Suspeitas de cisão (queda de um
  dia ≤ −35% em 26 semanas — a Massive não ajusta cisões) não são armadas. Alerta no Telegram.
- **Entrar** (perna 1): o fecho de uma barra de **4h** cruza para cima da **MM11**. **Dobrar** (perna 2, igual): o fecho
  de uma barra de **8h** cruza para cima da **MM20**. Barras de 1 h da Massive com pré/pós-mercado, ancoradas às 4:00 de
  NY (4h: 4–8–12–16–20; 8h: 4–12–20); só barras completas. Verificações: 9:35, 12:05 e 15:30 de NY.
- Cada perna: long CFD **2x**, stop **−10%**, risco **0,5%** do capital (margem 2,5%). **Sem limite de posições** — só a
  caixa disponível (deixa 2%). Sem saída por tempo: correm até ao stop.
- **Break-even**: quando o preço sobe **+10%** desde a entrada da perna (+20% sobre a margem), o stop passa para o
  preço de entrada (`PATCH /api/v2/trading/demo/positions/{id}`), verificado de hora a hora.
- Código: `radar/trading/rsi_long.py`; desligar as ordens: `rsi_weekly_long.enabled: false` em config.yaml.

### Consolidação contraída → direção pelo ORB → stop móvel 10% (29/11/2026, decisão do utilizador)

- **Armar** (dias úteis 19:50 NY e a cada arranque): ações ordinárias com preço ≥ $5 e volume ≥ $5M/dia com faixa de
  20 sessões ≤ 5%, faixa de 60 ≤ 15% e a contrair (ou presa < 6%). Alerta no Telegram com a lista.
- **Direção**: na sessão seguinte, das 9:40 às 11:00 NY (a cada 5 min), o 1.º rompimento da faixa da 1.ª barra de 5 min
  (ORB) decide: acima → LONG, abaixo → SHORT.
- **Posição**: CFD 2x na eToro DEMO, **stop móvel (trailing) de 10%**, risco 0,5% do capital (margem 2,5%), sem limite
  de posições (só a caixa), uma por ticker; sai só pelo stop móvel. Código: `radar/trading/consol_orb.py`.
- ⚠️ Ações "presas" (faixa de 60 sessões < 6%) — e sobretudo as que ficaram presas depois de um salto — são quase
  sempre **OPAs anunciadas** (preço colado ao valor da oferta): pouco espaço para subir e risco de queda com gap se o
  negócio falhar. **Incluídas** com aviso (decisão do utilizador, 29/11); `consol_orb.skip_pinned: true` exclui-as.

### Regras comuns da eToro DEMO, tendência e stops móveis (29/11/2026, decisões do utilizador)

- **Filtro de mercado (SPY), 02/12/2026** — `radar/trading/market_regime.py`, `config.yaml → market_regime`:
  SPY ≥ +0,5% no dia (e em tendência diária de ALTA) → só longs; SPY ≤ −0,5% (e em BAIXA) → só shorts; entre −0,5% e
  +0,5% → nenhum trade (lateral). Só durante o horário do mercado dos EUA; fora dele a regra não se aplica.
  Aplica-se à Tendência (ações e 24/7) e à Consolidação + ORB; **isentos** o Short de gaps e o RSI semanal (no backtest
  de 5 anos o filtro cortava-lhes 89% e 70% do lucro; na Tendência reduzia a perda de −$237k para −$50k).
  Scripts: `scripts/backtest_spy/`.
- **Break-even a +4% (era +5%), 02/12/2026** — `positions_review.breakeven_at: 0.04`, a pedido do utilizador, para
  proteger capital mais cedo; o trailing de lucro continua ativo depois. Backtest (`scripts/backtest_spy/bt_be.py`): no modelo
  atual +$10k em 5 anos face aos 5% (−$40k vs −$50k), mas −$14k na amostra sem filtro — diferença dentro do ruído; o stop
  móvel simples de 10% continua a ser a melhor saída (−$14k).
- **Risco e concentração, 02/12/2026** — Tendência com risco 0,5% por trade (era 1%) e sem usar os últimos 30% do
  capital (`trend_follow.risk_pct`, `cash_reserve`: reserva para o RSI semanal e o Short de gaps). Máximo de 3 posições
  abertas por grupo correlacionado, em todas as estratégias (`exposure.max_per_group`; cripto, metais, energia, índices;
  ações por setor) — `radar/trading/exposure.py`. Só trava entradas novas.
- **Preços diários, correção de 02/12/2026** — o job das 23:15 Lisboa ia só até ontem e nunca trazia a sessão que
  acabara de fechar (preços sempre 1 dia atrasados → lista do Short de gaps velha e 0 trades). Agora vai até à última
  sessão fechada em NY, com 2.ª tentativa às 19:20 NY e recuperação no arranque; a saúde `prices:daily` avisa se ficar atrás.
- **Tendência diária da ação, 02/12/2026** (`trend_follow.require_stock_trend`): as candidatas da Tendência têm de
  estar acima da MM20 diária a subir e da MM50 (IPOs sem histórico não são bloqueados).
- **Trailing de lucro, 02/12/2026** (`positions_review.profit_trail`): depois do break-even o stop sobe de 5 em 5 min
  para o mais apertado de: trancar 50% do maior ganho, ou 1× a variação diária média (1,5–3%) abaixo do máximo.
- **"Move on"**: tickers que não existem na eToro (a pesquisa de instrumentos não os encontra — ex.: BOW, IQMX, OXLC) não
  são armados nem tentados; passa-se ao seguinte (`radar/trading/etoro_util.py`).
- **Alavancagem**: 2x quando a eToro permite nesse sentido; senão 1x (CFD ou, no long, ação real). O risco por posição
  fica igual: a margem ajusta-se (`margin_for`).
- **Tendência (swing)**: `radar/technical/trend.py` — ALTA / BAIXA / LATERAL pelas escalas média e longa do detetor de
  estado; calculada a cada fecho para as ações líquidas (`trend_state`). A consolidação + ORB só entra a favor da tendência
  (LATERAL aceita os dois sentidos); o rank global soma ±10; o dashboard mostra-a. "Trend is your friend."
- **Stops móveis (trailing) em tudo**: consolidação 10%, pernas do RSI 10% (com break-even aos +10%, continuando móvel),
  short de gaps **15%** (era +30% fixo; no backtest de 27/11 o +15% rendeu cerca de metade do +30%, com perda máx. −18%).

### Seguimento de tendência (1/12/2026, decisão do utilizador) e incidente de 30/11

- **Incidente 30/11**: a eToro rejeitou todas as ordens (`422 RequestIdNotValidGuid`): o `x-request-id` tem de ser um
  GUID. Corrigido em `EtoroDemo._req` (`as_guid`: IDs que não são GUID viram um GUID determinístico — mesma proteção
  contra duplicados). Um erro numa ordem já não pára a verificação das outras ações.
- **Seguimento de tendência** (`radar/trading/trend_follow.py`): as 40 ações em maior impulso (≥ +10% desde o mínimo de
  10 sessões, acima da MM5, preço ≥ $5, volume ≥ $20M/dia, capitalização ≥ $2 mil M, ≥ 5 sessões — IPOs incluídos,
  tendência diária não em baixa) + maiores subidas do dia; entra LONG quando a última barra de 4h fecha acima da MM11
  a subir (e da MM20). **Risco 1%** por posição (o dobro das outras), 2x (ou 1x), stop móvel 10%. Verificações às 9:35,
  10:35, 12:05, 13:35 e 15:05 de NY. No dashboard: separador "Consolidação, RSI e tendência" e camada no rank global.
