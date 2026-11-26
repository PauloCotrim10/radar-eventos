# Projeto: Radar de Eventos — v2 (arranque acelerado)

Quero construir hoje o **radar de eventos**: um sistema que corre 24/7, recolhe sinais de fontes públicas e
pagas, dá a cada sinal um score ligado a um ticker, envia **alertas em tempo real** no Telegram, gera um
**resumo diário do mercado**, faz **backtest** de cada estratégia e regista tudo em **paper trading**.
Ao fim de ~30 dias de paper trading decidimos que estratégias passam a dinheiro real.

Foco: ações americanas (NYSE/NASDAQ), prioridade a **small e mid caps**.
Estou em Portugal: horários em **Europe/Lisbon**, relatórios e alertas em **português**.

**Já tenho assinadas e com API key:**
- **Quiver Quantitative API — plano Trader** (insiders/Form 4, 13F, contratos públicos, trades do Congresso,
  lobbying, patentes, off-exchange, etc., já mapeados a tickers).
- **Massive (ex-Polygon.io) — Stocks Starter** (preços históricos e agregados, inclui tickers deslistados).

Objetivo: **velocidade**. Não quero uma fase longa de planeamento. Faz uma proposta curta de arquitetura
(uma página), espera pelo meu "ok" e começa logo a construir.

---

## 0. Primeiros 30 minutos

1. Criar o projeto, `.gitignore` (com `.env`), `.env.example` e `config.yaml`.
2. Eu colo as chaves no `.env`. **Nunca** imprimir chaves no terminal, nos logs ou em commits.
3. **Smoke test** às duas APIs pagas: um pedido simples a cada uma, confirmar que a chave funciona e
   **reportar-me os limites reais do meu plano** (pedidos por minuto, profundidade do histórico, atraso
   dos dados, endpoints incluídos). Adaptar o desenho a esses limites.
4. Dizer-me que chaves gratuitas ainda faltam e como as criar em 2 minutos cada:
   - `ALPACA_API_KEY` / `ALPACA_SECRET` (conta **paper**)
   - `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` (via @BotFather)
   - `FINNHUB_API_KEY` (plano gratuito)
   - `SEC_USER_AGENT` (nome + email, exigido pela SEC)
   - `YOUTUBE_API_KEY` (mais tarde, para o social)

---

## 1. Princípios

- **Só sinais e paper trading.** Nenhuma ordem real.
- **Só dados legais e públicos ou licenciados.** Respeitar termos e rate limits de cada API
  (SEC: User-Agent identificado, máx. 10 pedidos/segundo).
- **Fiabilidade acima de volume.** Cada sinal guarda proveniência (fonte, hora, confiança).
- **Cada estratégia é um módulo independente**, ligável e avaliável sozinho.
- **Pergunta-me antes de qualquer novo serviço pago.**
- Fuso horário: guardar tudo em UTC, mostrar em Europe/Lisbon.

---

## 2. Core

- **Universo de tickers:** referência de tickers da Massive (ativos + deslistados) cruzada com o
  `company_tickers.json` da SEC (CIK ↔ ticker). Setor, market cap, volume médio diário em dólares.
  Filtros de liquidez configuráveis (ex.: volume médio > $2M/dia, preço > $2).
- **Esquema `Signal`:** `signal_id, ticker, strategy, event_type, direction (bull/bear/neutral),
  strength (0–100), confidence (0–1), expected_horizon (dias), event_time, detected_at, source,
  evidence (links/ids), raw_payload_ref`.
- **Event bus interno** onde os módulos publicam sinais.
- **Scoring composto** por ticker, com bónus de **confluência** (várias estratégias no mesmo sentido) e
  penalização por baixa liquidez ou baixa qualidade de dados. Pesos em `config.yaml`, recalibrados pelo backtest.
- **Scheduler** (APScheduler) com jobs por fonte.
- **Armazenamento:** DuckDB (com caminho para PostgreSQL).
- **Cache local** de todas as respostas das APIs pagas, para não repetir pedidos nem gastar quota.
- **Observabilidade:** logs estruturados, health check por fonte, alerta no Telegram se uma fonte falhar
  ou deixar de produzir dados.

---

## 3. Módulos de estratégia (por ordem de implementação)

Cada módulo implementa `StrategyModule` (`fetch()`, `detect()`, `to_signals()`, `history()` para
backtest) e tem testes.

### B. Insiders (Quiver + SEC EDGAR)
- Histórico e dados diários via **Quiver** (insiders).
- Tempo quase real via **feed da SEC EDGAR** (Form 4 acabados de sair), porque pode ser mais rápido
  que a Quiver. Deduplicar entre as duas fontes.
- Contar só **compras em mercado aberto** (código "P"); ignorar opções, prémios, planos 10b5-1 e
  vendas para impostos.
- Sinal forte: cluster de vários insiders num curto período, CEO/CFO a comprar, compras grandes,
  small cap, compra depois de queda forte da ação.
- Também: **13D** (ativistas) e **8-K** materiais via SEC; movimentos de fundos (13F) via Quiver como
  sinal secundário (os 13F chegam com atraso de até 45 dias — tratar como confirmação, não como gatilho).

### C. Contratos públicos (Quiver + DoD)
- Histórico via **Quiver** (contratos governamentais).
- Diário via **anúncios de contratos do Departamento de Defesa** (defense.gov, contratos > $7,5M) e
  **USAspending API**.
- Calcular **valor do contrato em % da receita anual** e dar prioridade a contratos materiais em
  small/mid caps.

### I. Trades do Congresso e lobbying (Quiver)
- Trades de membros do Congresso (atenção: são divulgados com atraso de até 45 dias — medir no
  backtest se ainda há edge depois da divulgação).
- Picos de lobbying por empresa como sinal secundário.

### E. Resultados e deriva pós-resultados (PEAD)
- Calendário e surpresas de EPS/receita via **Finnhub (gratuito)**; preços e reação via **Massive**.
- Sinal quando há surpresa forte + reação de preço/volume no dia; horizonte 5–60 dias.

### G. Prediction markets
- APIs públicas da **Kalshi** e da **Polymarket**.
- YAML que mapeia mercados a setores/tickers expostos.
- Sinal quando a probabilidade muda > 10 pontos em 24h e as ações expostas ainda não reagiram.

### F. Eventos estruturais
- Spin-offs (Form 10 na SEC), mudanças em índices (anúncios S&P, calendário Russell), recompras (8-K).

### D. Dados alternativos gratuitos
- **Wikipedia Pageviews**, **Google Trends**, **GDELT**, **rankings RSS da App Store**.
- Patentes via **Quiver** como sinal de inovação (secundário).

### H. Watchlist do meu setor
- Machine vision, segurança e ótica industrial: CGNX, TDY, AXON, MSI, ZBRA, ROK, EMR, KEYS, ADI, NVDA
  (lista configurável).
- Notas manuais minhas como sinal com peso próprio. ⚠️ Só informação pública ou observação geral de
  mercado; nunca informação confidencial do meu empregador ou de clientes.

### A. Social alpha (mais tarde, ver calendário)
- Primeiro fontes gratuitas: YouTube Data API, Bluesky (Jetstream), Mastodon, Hacker News.
- Depois, **só com a minha aprovação**: X API (pagamento por uso, ~$0,005 por post lido, com teto de
  gastos) e TikTok via fornecedor (ex.: Apify, ~$0,25–1,00 por 1.000 comentários).
- Reddit: **fora do MVP** (novos acessos à API fecharam a 31/10/2026; acesso público termina em março de 2027).
- Dicionário keyword → ticker (marcas, produtos, subsidiárias), desambiguação, sentimento,
  deteção de bots e pumps, confirmação cross-platform — como no prompt v1.

---

## 4. Dados de mercado (Massive)

- Preços diários e agregados intradiários, volume, tickers deslistados (para evitar survivorship bias).
- Benchmarks: SPY, IWM, QQQ e ETFs setoriais.
- Retornos anormais vs benchmark e vs setor.
- Respeitar os limites do plano Starter descobertos no smoke test; cache agressivo.

---

## 5. Alertas e relatórios (Telegram)

- **Alerta em tempo real** quando o score de um ticker passa o limiar ou há um evento de alta prioridade
  (cluster de insiders, contrato material, surpresa forte nos resultados, salto num prediction market).
  Cada alerta: ticker, estratégia(s), direção, score, confiança, horizonte, evidências com links,
  liquidez e preço no momento. Máximo de alertas por dia configurável.
- **Resumo pré-abertura às 13:30 (Lisboa):** sinais das últimas 24h, top 10 tickers, eventos do dia,
  estado do paper trading.
- **Resumo pós-fecho às 21:30 (Lisboa):** desempenho dos sinais e das posições do dia.
- **Relatório semanal** por estratégia (domingo).
- **Dashboard Streamlit:** sinais, ranking, gráficos sinal vs preço, evidências, desempenho por estratégia,
  carteira de paper trading.

---

## 6. Backtest

- **Event study** por estratégia: retorno anormal em t+1, t+5, t+20, t+60 dias.
- Métricas: hit rate, retorno médio e mediano, Sharpe, drawdown máximo, vs sinais aleatórios, vs SPY e IWM.
- **Custos realistas** (spread, comissões, slippage maior em small caps).
- Sem **look-ahead bias** (usar a data/hora de divulgação pública, não a data do evento) e sem
  **survivorship bias** (incluir deslistadas da Massive).
- **Walk-forward validation** para afinar pesos e limiares.
- Resultado por estratégia, setor, market cap e combinações (confluência).
- Se um resultado parecer bom demais, procura erros antes de o reportar.

---

## 7. Paper trading (Alpaca Paper)

- Regras explícitas por estratégia: entrada quando o score passa X, saída por horizonte, stop-loss e
  take-profit configuráveis.
- Sizing: 2–5% do capital simulado por posição, limite por setor, máximo de posições abertas.
- Só estratégias que passaram no backtest entram no paper trading.
- Cada trade ligado ao sinal que o originou (atribuição por estratégia).
- **Critérios de "go" por estratégia:** pelo menos 30 trades (backtest recente + paper), retorno acima do
  IWM depois de custos, drawdown máximo < 15%, paper coerente com o backtest. Relatório "go / no-go" ao dia ~34.

---

## 8. Stack

Python 3.12, DuckDB, polars/pandas, httpx async, APScheduler, cliente Python oficial da Massive
(ou REST), cliente/REST da Quiver, Alpaca SDK, python-telegram-bot, Streamlit, pytest, Docker Compose.
Correr 24/7 no meu PC ou num VPS barato — propor a opção mais simples.

---

## 9. Calendário (em dias, a começar hoje)

- **Dia 1 (hoje):** setup, smoke test das APIs, core (universo, `Signal`, scoring, DuckDB, scheduler),
  ingestão Quiver (insiders, contratos, Congresso) e preços Massive. Primeiro alerta de teste no Telegram.
- **Dia 2:** módulos B e C em tempo quase real (SEC EDGAR + DoD), módulo E (Finnhub) e G (Kalshi/Polymarket).
  Alertas reais a funcionar.
- **Dia 3:** backtest de insiders, contratos, Congresso e PEAD com o histórico da Quiver e da Massive.
  Relatório com as estratégias aprovadas.
- **Dia 4:** resumos diários, dashboard e **arranque do paper trading** com as estratégias aprovadas.
- **Dia 5:** robustez (24/7, health checks, cache, recuperação de falhas), módulos D, F e H.
- **Dias 6–10:** social alpha com fontes gratuitas; afinar pesos com os primeiros dados reais.
- **Dias 11–15:** X e TikTok, **só se eu aprovar** e com teto de gastos.
- **Dias 4–34:** paper trading a correr; relatório semanal; decisão "go / no-go" ao dia ~34
  (prolongar se houver menos de 30 trades).

No fim de cada dia: testes a passar, README atualizado, resumo curto do que ficou feito, do que falta
e de qualquer custo novo.
