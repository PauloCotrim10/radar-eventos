# Technical Radar — Reconhecimento e plano de integração (Fase 0)

Data: 2026-11-29. Fonte: pacote `Trading_Radar_Claude_Code_Handoff_v2_eToro_Demo.zip` + configuração "Adaptive Trading
Radar" enviada pelo utilizador. Nenhum código foi alterado antes deste relatório.

## 1. O que o pacote assume vs. o que existe de facto

| Pacote assume ("prior context") | Realidade no repositório |
|---|---|
| FastAPI, LangGraph, PostgreSQL/Supabase, Prefect | **Não existem.** Python 3.12 + polars + DuckDB (`radar/core/store.py`), APScheduler (`radar/core/scheduler.py`), Streamlit (`dashboard/app.py`), CLI (`radar/cli.py`) |
| Agentes LLM (CIO, contrarian, valuation…) | **Não existem.** Os módulos são determinísticos (`radar/strategies/*.py`); não há LLM no circuito |
| Tabelas companies, market_prices, investment_signals… | Tabelas reais: `tickers`, `prices_daily`, `signals`, `alerts`, `raw_events`, `paper_trades`, `paper_watchlist`, `social_counts`, `api_spend`, … |
| Universo S&P 500 point-in-time | **Não existe.** O radar cobre todo o mercado dos EUA (~10,6 k ativos, ~20,9 k com delistadas no histórico) |
| Alpaca / FMP | Massive (ex-Polygon) para preços; Alpaca só como corretora paper alternativa |

Regra do pacote: "não forçar uma arquitetura nova". O plano usa o que existe: DuckDB, APScheduler, polars e Streamlit.
Não há LangGraph nem Prefect.

## 2. Dados disponíveis (verificado hoje)

| Dado | Fonte | Cobertura |
|---|---|---|
| Barras diárias OHLCV + VWAP | Massive, `prices_daily` + snapshot `C:/RadarData/backtest/snapshot/prices_daily.parquet` | 2021-11-29 → hoje, 13,99 M linhas, 20 858 tickers (inclui delistadas → sem viés de sobrevivência) |
| Desdobramentos (splits) | Massive, `history/massive_splits.parquet` | desde 2021 (já usado para reconstruir preços crus) |
| Barras de 1 minuto | Massive `/v2/aggs/.../range/1/minute` | **disponível** (testado: AAPL 2026-11-25 e 2022-03-01) |
| Eventos do radar | `signals` (insiders, Congresso, 8-K, contratos, 13D/G, 13F, PEAD, social…) | ao vivo + histórico de backtest |
| Calendário NYSE | `radar/paper/brokers.py` (`nyse_open`, `NYSE_HOLIDAYS` 2026–27) | só 2026–27 → alargar para 2021–2027 |
| Membros históricos do S&P 500 | **falta** | proposta: reconstruir da lista atual + tabela de alterações da Wikipedia (2021–2026) |
| Dividendos | **falta** no histórico | os benchmarks "total return" precisam de SPY/QQQ com dividendos (Massive `/v3/reference/dividends`) |

## 3. Execução já existente (reutilizar)

- `radar/sources/etoro.py` — `EtoroDemo`: chaves `ETORO_API_KEY`/`ETORO_USER_KEY` já no `.env`; **recusa qualquer
  caminho `/trading/` sem `/demo/`**; leitura de saldo, instrumentos, cotações, elegibilidade; ordens `demo/orders`,
  fecho a mercado, `orders:lookup`. Testado ao vivo em modo leitura (crédito demo ≈ $88 470).
- `radar/paper/brokers.py` — interface `EtoroBroker`/`AlpacaBroker` (abrir, fechar, reconciliar).
- `radar/paper/short_fade.py` — estratégia de paper ativa (**short**, 5% por trade, até 5/dia).
- `radar/backtest/engine.py` — estudo de eventos com custos por liquidez (10/20/40 pb), entrada no fecho da 1.ª sessão
  depois do sinal público, baseline aleatória, walk-forward, treino ≤ 2024 / teste 2025+.
- `radar/gonogo.py` — critérios go/no-go (≥ 30 trades, DD ≤ 15%, ≥ 10 ao vivo, t ≥ 2).

## 4. Conflitos entre a política nova e o que está a correr

1. **`short_selling_enabled: false`**, mas o `short_fade` é só de vendas a descoberto. Ele também viola
   `risk_per_trade 0,25%` e `max_gross 50%` (5% × 5 por dia × 5 dias pode chegar a 125%).
2. **Benchmarks** passam a ser S&P 500 TR e Nasdaq-100 TR. O go/no-go atual compara com SPY/IWM, e com preço, não com
   retorno total.
3. **Ordens demo**: hoje o `short_fade` já envia ordens à conta Demo. A política nova pede o percurso
   `read_only → shadow → demo`, com `demo_order_writes_default: false`.

## 5. Plano (aditivo, atrás de `technical.enabled` em config)

**A — Fundação de dados** (`radar/technical/data.py`, `calendar.py`, `universe.py`)
- Calendário NYSE 2021–2027; barras semanais só com semanas completas.
- Universo S&P 500 point-in-time: lista atual + alterações → tabela `universe_membership` (início/fim por ticker).
- Benchmarks SPY/QQQ total return (preço + dividendos reinvestidos).
- Verificação de qualidade (barras em falta, saltos de preço sem split, volume zero).

**B — Motor de features + registo de estratégias** (`radar/technical/features.py`, `registry.py`, `plugins/`)
- Indicadores vetorizados em polars (EMA/SMA, RSI, ATR, ADX, Bollinger/Keltner, Donchian, pivôs causais, RS vs SPY).
- `strategy_registry.json` do pacote copiado para `config/technical/`; cada plugin tem `version`, `params` e
  `status` (SPECIFICATION_DRAFT → … → RESEARCH_VALIDATED).
- Os 10 plugins pedidos: TA001 ORB_5M, TA007 HIGH_20D, TA012 VCP, TA027 EMA21_BOUNCE, TA029 10W_MA_BOUNCE,
  TA046 RSI2_REVERSAL, TA065 WYCKOFF_SPRING, TA082 FIB_618_BOUNCE, TA086 CROSS_SECTIONAL_MOMENTUM,
  TA099 REGIME_SWITCHING.
- Testes "golden" com velas calculadas à mão e testes de não-acesso ao futuro (truncar o histórico não muda sinais
  passados).

**C — Backtest de carteira** (`radar/technical/backtest.py`)
- Execução na abertura da barra seguinte, custos ×1/×1,5/×2, stops intrabarra pelo pior caso.
- A mesma política de risco da conta Demo (`config/trading_policy.yaml`), para que o backtest e a execução sejam
  iguais.
- Divisão 60/20/20 cronológica + walk-forward; registo de todas as tentativas (`backtest_experiments`); Deflated
  Sharpe e correção para testes múltiplos; métricas da secção 6 do protocolo; comparação com S&P 500 TR e
  Nasdaq-100 TR.

**D — Integração com o radar (event-driven 20%)**
- Os sinais de eventos já validados (f13f_consensus, PEAD, f13f_top…) entram como "event_driven" com gatilho técnico
  (ex.: entrar só quando o preço confirma).
- Motor de confluência: domínios independentes (evento, técnico, regime, risco), com teto por família.
- Separador "Técnico / Trading" no dashboard com a etiqueta `DEMO / VIRTUAL — NÃO É DINHEIRO REAL`.

**E — Execução Demo** (`radar/trading/`)
- Alocador (30/25/15/20/10 por família) → gestor de risco (0,25% por trade no stop, 5% por posição, 50% bruto,
  10 posições, perda diária 1,5%, DD 4/6/8% aviso/redução/paragem; sem alavancagem, sem shorts, sem médias em baixa)
  → gateway único → `EtoroDemo`.
- Idempotência (`order_intents` com ID único), auditoria completa, interruptor de emergência (kill switch).
- Modo `read_only` → `shadow` (intenções sem POST) → `demo`, este só com `demo_order_writes: true` dado pelo
  utilizador.
- Arranque recusado se `mode` não for exatamente `demo`; nunca recorre ao modo real.

## 6. Riscos e lacunas

- **Membros históricos do S&P 500 por reconstrução**: a lista da Wikipedia tem alterações completas para 2021–26 (o
  nosso período), mas não é uma fonte licenciada. Fica documentado.
- **Só 5 anos de histórico diário** (2021-11 →): quase sem mercado em baixa prolongado além de 2022. A análise por
  regime fica limitada.
- **Intradiário (ORB)**: 500 ações × ~1 250 dias de barras de minuto é muito volume de pedidos. Começar por uma amostra
  (100 mais líquidas, 2 anos).
- **100 estratégias × parâmetros = risco enorme de falsos positivos.** Só passam para Demo as que passarem fora da
  amostra com correção para testes múltiplos. Elliott e padrões subjetivos ficam `research_only`.
- **Fills na Demo ≠ fills reais.**

## 7. Estado (2026-11-29, fim do dia 1)

Decisões do utilizador: short_fade fica sempre à parte (exceção com orçamento próprio); universo S&P 500 histórico;
ordens Demo da camada nova só com OK explícito (`execution.demo_order_writes: false`, `mode: shadow`).

Feito (Fases A–C, parcial):
- `config/trading_policy.yaml` + `radar/technical/policy.py` (validação: só demo, sem real, sem alavancagem;
  dimensionamento 0,25%/5%; drawdown 4/6/8%).
- `radar/technical/universe.py` — S&P 500 point-in-time (503–506 membros por data; 595 tickers 2021–26; todos com preço).
- `radar/technical/features.py` — indicadores causais, semanas completas, pivôs causais.
- `radar/technical/plugins.py` — TA007, TA012, TA027, TA029, TA046, TA065, TA082 (research_only), TA086 e o filtro de
  regime TA099. **TA001 ORB_5M em falta** (precisa de barras de 1 minuto; próximo passo, amostra de 100 tickers).
- `radar/technical/backtest.py` — sinal a sinal (R, t, controlo aleatório emparelhado) e carteira com a política
  (custos ×1/×1,5/×2, travões, tetos por família, S&P 500 TR e Nasdaq-100 TR com dividendos), bootstrap em blocos,
  Deflated Sharpe; registo de experiências em `<data_dir>/technical/experiments.parquet`.
- `python -m radar.technical.run` → `reports/technical_2026-11-29.md`. Teste (dez/2025 →) **selado**.

Resultado honesto da 1.ª corrida (parâmetros pré-registados, sem otimização):
- Treino: RSI2 (t 10,4), 10W MA (t 4,5), VCP (t 3,1, n=109) batem o controlo aleatório.
- Validação (2024-12 → 2025-11): **nenhuma estratégia mantém o resultado**; RSI2/EMA21/10W ficam negativas.
  Wyckoff spring (+0,05 R, t 1,0) e momentum transversal (+0,40 R, t 1,5, n=120) positivos mas sem significância.
- Carteira com a política: perde nos dois períodos (treino −7,5% com paragem por drawdown de 8%; com filtro de regime
  +1,6% no treino e −1,3% na validação) contra S&P 500 TR +35,6% / +14,6%.
- Conclusão: **nenhuma estratégia técnica passa para shadow.** Próximos passos em vez de afinar parâmetros
  (afinar = sobreajuste): (1) camada event-driven — sinais do radar já validados (f13f_consensus t 6,0, PEAD t 3,9,
  f13f_top t 3,4) com gatilho técnico de entrada; (2) TA001 ORB_5M com minuto; (3) restantes famílias por lotes.

## 8. Camada event-driven (2026-11-29)

Correção: no relatório de 27/11 só o consenso 13F confirmou no teste contra o aleatório (+0,34%, t 2,2); os t 6,0 /
3,9 / 3,4 eram de treino. `radar/technical/events.py` + `python -m radar.technical.run_events` →
`reports/events_2026-11-29.md` (S&P 500 point-in-time, variantes `event` e `+TRIG` pré-registadas, teste selado).

- Sinal a sinal, nenhum evento bate o controlo aleatório com significância na validação (melhor: consenso 13F t 1,2
  vs controlo; os retornos absolutos são negativos). O gatilho técnico **piora** quase tudo.
- Carteira só com eventos (sem gatilho): +6,6% treino / +2,5% validação com custos ×1 (Sharpe 0,4; DSR 11% / 6%),
  mas com custos ×2 fica −1,5% na validação, e muito abaixo do S&P 500 TR (+35,6% / +14,6%).
- Política oficial (técnico + regime + eventos com gatilho): −6,9% treino / −0,9% validação.
- Conclusão: **nada passa para shadow**. Dentro do S&P 500 (ações grandes, muito analisadas), estes eventos não dão
  vantagem demonstrável com stops e regras de saída técnicas. Os travões de drawdown (8% → paragem) dominam o
  resultado de vários conjuntos (dependência do caminho).

## 9. Eventos fora do S&P 500 (2026-11-29) — `reports/events_broad_2026-11-29.md`

Universo (decisão do utilizador): ações ordinárias fora do S&P 500 na data, preço ≥ $5, ADV 20 sessões anteriores
≥ $2M; escalões L/M/S com custos 5/10/20 pb por lado. Mesmas regras pré-registadas; teste selado.

- Consenso 13F: negativo em M e S no treino (t −6,7 / −10,1), nulo em L. Não confirma.
- PEAD a subir: misto; só L positivo nos dois períodos, mas não bate o controlo com significância.
- **Top 13F em ações grandes fora do S&P (L, ≥ $50M/dia)** é o único consistente:
  - sem gatilho: R +0,11 (t 3,7) treino, +0,13 (t 2,8) validação; carteira +11,7% / +9,5% (Sharpe 0,85 / 1,49,
    DD 7,5% / 4,4%, exposição média 15–23%);
  - com gatilho: R +0,23 (t 4,2) / +0,35 (t 4,2), t vs controlo 1,3 / 2,2; carteira +13,2% / +1,5%.
- ⚠️ Escolhido DEPOIS de ver a validação, entre 36 combinações (42 tentativas registadas) → viés de seleção. Só o
  período de teste selado (dez/2025 →), aberto UMA vez com tudo congelado, pode confirmar.
- Mesmo a confirmar, rende menos que o S&P 500 TR em termos absolutos (exposição baixa); a vantagem seria de retorno
  ajustado ao risco/drawdown.

## 10. Teste aberto (2026-11-29) — candidato DESCARTADO

Critérios congelados antes em `config/technical/frozen_candidates.yaml`. No teste (2025-12 → 2026-11):
- principal EV_F13F_TOP (L, fora do S&P): R médio +0,002 (t 0,1), carteira −0,9% (×1) / −1,8% (×2) vs S&P 500 TR
  +6,5% → **falha**.
- secundária (+TRIG, só informativa): carteira +8,8%, mas R médio sinal a sinal −0,04 (t −1,0) → incoerente; não é
  resgatada.
- O período de teste está gasto para seleção. Nova evidência só com dados novos (ao vivo / shadow sem ordens).

Balanço do dia: 8 plugins técnicos + regime, 3 eventos × 2 variantes × 4 universos/escalões, 78 tentativas
registadas — **nenhuma estratégia confirmada**. A execução Demo da camada nova continua desligada.

## 11. Filtro de ESTADO antes da estratégia (pedido do utilizador, 2026-11-29)

`radar/technical/state.py`: estado por escala (curta 20 / média 60 / longa 200 sessões) — UP, DOWN, RANGE,
TRANSITION — pela força da tendência em unidades de ruído (z = ln(C_t/C_t−n)/(σ√n)), compressão da faixa e
inclinação da SMA; escala dominante = a de maior |z| em tendência. Cada estratégia só atua no estado que a sua lógica
exige (`STATE_RULES`, pré-registado); eventos esperam até 20 sessões por ALTA curta/média sem BAIXA longa.
⚠️ O teste já tinha sido usado → só treino/validação; confirmação só com dados novos.

Resultados (custos ×1, treino / validação; S&P 500 TR +35,6% / +14,6%):
| carteira com a política | sem estado | com estado |
|---|---|---|
| técnicas (S&P 500) | −7,5% / −3,0% | **+10,5% / +0,6%** (×2 custos: +5,1% / −1,3%) |
| técnicas + regime | +1,6% / −1,3% | +5,3% / +0,4% |
| política oficial (técnico + eventos) | −6,9% / −0,9% | **+2,9% / +4,2%** (Sharpe val. 0,79, DD 3,4%) |

- O filtro de estado melhora tudo nos dois períodos — a direção dá razão à hipótese do utilizador.
- Mas nada bate o S&P 500 TR, os Deflated Sharpe ficam ≤ 10%, e sinal a sinal a maioria das técnicas continua
  negativa na validação (exceções não significativas: momentum transversal, Wyckoff).
- Fora do S&P: top 13F + estado nas grandes (L) é o sinal mais forte sinal a sinal (R +0,39 t 5,9 / +0,40 t 2,8;
  bate o controlo, t 2,4), mas a carteira na validação dá −2,0%.
- Próximo passo honesto: correr a "política oficial com estado" em **shadow** (intenções de ordem sem enviar) a partir
  de agora — é a única forma limpa de a confirmar.

## 12. Modo SHADOW (2026-11-29) — `radar/trading/shadow.py`

- Política oficial com filtro de estado (técnicas + regime + eventos com espera pelo estado), a partir de 2026-11-30.
- Todos os dias úteis às 19:45 NY (job `shadow:run`): reconstrói estado/sinais com os preços do dia, repete a carteira
  desde o início com o MESMO motor do backtest (determinístico; um dia falhado recupera-se no seguinte) e grava as
  intenções de ordem para a próxima abertura (`shadow_intents`, ID único → idempotente, `sent = false`).
- Nada é enviado: o módulo não importa nenhum cliente de corretora (há um teste que o garante).
- Telegram: resumo diário com capital virtual e intenções não enviadas. Dashboard: separador "Shadow (técnico)"
  com o aviso DEMO / VIRTUAL — NÃO É DINHEIRO REAL e a política em vigor.
- Eventos ao vivo: 13F top/consenso da tabela `signals`. PEAD ao vivo precisa da FINNHUB_API_KEY (em falta).
- Passar a ordens Demo exige o OK explícito do utilizador (`execution.demo_order_writes: true`) e a fase D
  (gateway com idempotência, reconciliação e interruptor de emergência) — ainda não construída.

## 13. TA001 ORB_5M intradiário (2026-11-29) — `radar/technical/intraday.py`, `reports/orb_2026-11-29.md`

Barras de 5 min (Massive), 100 ações do S&P 500 mais líquidas antes de 2024-01-02, 2024-01 → 2025-11 (teste já usado).
Regras pré-registadas: OR = 1.ª barra; RVOL ≥ 1,5× sazonal; fecho > ORH até às 11:00; entrada na barra seguinte; stop ORL;
alvo 2R; saída 15:55. Variante `+STATE` (véspera: ALTA média ou CONSOLIDAÇÃO curta, sem BAIXA longa).
- Trade a trade: treino R −0,07 (t −2,9), validação +0,04 (t 1,5, IC inclui 0). Com estado: −0,12 / −0,03 (pior).
- Carteira com a política: −7,7% / −8,0% (paragem de DD aos 8%); com estado −4,9% / −3,7%. S&P 500 TR +28,7% / +14,6%.
- Porquê: a faixa de 5 min é estreita (~0,3–0,5% do preço) → cada R vale poucos pontos-base e o custo fixo de $1 por
  ordem numa posição de ~$4 400 (≈ 4,5 pb ida e volta) come a pequena vantagem bruta.
- Conclusão: TA001 **não passa**. Os 10 plugins pedidos na Fase B estão agora todos testados; nenhum confirmado.
