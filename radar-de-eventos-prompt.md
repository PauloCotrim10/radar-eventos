# Projeto: Radar de Eventos — sistema de sinais de trading para ações dos EUA

Quero construir um **radar de eventos**: um sistema que corre 24/7, recolhe sinais de várias fontes públicas
(redes sociais, SEC, contratos públicos, dados alternativos, resultados, prediction markets), dá a cada sinal
um score ligado a um ticker, envia **alertas em tempo real** quando algo relevante acontece, gera um
**resumo diário do mercado** e regista tudo em **paper trading**. Depois, com **backtests** e 1–2 meses de
paper trading, decidimos que estratégias têm edge real antes de investir dinheiro.

Foco: ações americanas (NYSE/NASDAQ), com prioridade a **small e mid caps** (onde os fundos têm menos
presença), com arquitetura preparada para outros mercados no futuro.
Estou em Portugal: horários dos relatórios em **Europe/Lisbon** e relatórios em **português**.

---

## 1. Princípios

- **Só sinais, sem ordens reais.** Execução apenas em paper trading (Alpaca Paper API ou simulador interno).
- **Só dados públicos e legais.** Nada de contornar logins, captchas, paywalls ou rate limits. Respeitar os
  termos de cada API (ex.: a SEC exige User-Agent identificado e no máximo 10 pedidos/segundo).
- **Fiabilidade acima de volume.** Cada sinal tem proveniência (de onde veio, quando, com que confiança).
- **Cada estratégia é um módulo independente**, que pode ser ligado, desligado e avaliado sozinho.
- **Credenciais só via .env**, nunca no código nem nos logs.
- Antes de implementar cada fonte real, verifica a documentação e os termos atuais (preço, quotas,
  uso comercial) e reporta-me um resumo e o custo estimado. **Pergunta-me antes de usar serviços pagos.**

---

## 2. Arquitetura base (core)

- **Universo de tickers:** a partir do `company_tickers.json` da SEC EDGAR, enriquecido com setor,
  market cap, volume médio diário em dólares e spread. Filtros de liquidez configuráveis
  (ex.: volume médio > $2M/dia, preço > $2) para evitar ações impossíveis de negociar.
- **Esquema unificado de sinal (`Signal`):**
  `signal_id, ticker, strategy, event_type, direction (bull/bear/neutral), strength (0–100),
  confidence (0–1), expected_horizon (dias), event_time, detected_at, source, source_tier,
  evidence (links/ids), raw_payload_ref`.
- **Event bus / fila interna** onde todos os módulos publicam sinais.
- **Motor de scoring:** combina sinais por ticker num **score composto**, com bónus por **confluência**
  (várias estratégias independentes a apontar no mesmo sentido) e penalização por baixa qualidade
  de dados ou baixa liquidez. Os pesos são configuráveis e serão recalibrados com os resultados do backtest.
- **Scheduler** (APScheduler) com jobs por fonte (tempo real, horário ou diário).
- **Armazenamento:** DuckDB no MVP, com caminho para PostgreSQL/TimescaleDB.
- **Observabilidade:** logs estruturados, health checks por fonte, alerta quando uma fonte falha ou
  deixa de produzir dados (para não confundir falha técnica com ausência de sinal).

---

## 3. Módulos de estratégia

Cada módulo implementa a interface `StrategyModule` (`fetch()`, `detect()`, `to_signals()`,
`backtest_dataset()`), tem testes próprios e um `MockSource` com dados sintéticos realistas para
desenvolver sem depender de APIs.

### A. Social alpha (multi-plataforma)
Monitoriza conversas públicas e mede volume, velocidade e sentimento de keywords ligadas a tickers.
- **Fontes, por ordem de fiabilidade:**
  - Tier 1 (APIs oficiais): X/Twitter (pesquisa + stream de keywords e cashtags $TICKER), Reddit (OAuth;
    subreddits de consumo e de investimento, lista configurável), YouTube Data API v3 (comentários de
    vídeos em tendência e reviews), Bluesky (Jetstream do AT Protocol), Mastodon, Hacker News, StockTwits
    (se disponível).
  - Tier 2: TikTok (Research API se elegível, ou fornecedor como Apify, Bright Data ou EnsembleData),
    Instagram/Threads (só APIs oficiais da Meta ou fornecedor; caso contrário, adaptador esqueleto).
  - Tier 3: import de CSV/JSON.
- **Esquema unificado de post:** `post_id, platform, parent_id, created_at, collected_at, text, lang,
  author_hash, author_followers_bucket, engagement, reach_estimate, source_tier`.
- **Dicionário keyword → ticker:** base SEC + YAML curado de marcas, produtos e subsidiárias
  (ex.: "Ozempic"/"Wegovy"→NVO, "Mounjaro"/"Zepbound"→LLY, "Crocs"→CROX, "e.l.f."→ELF, "Celsius"→CELH).
  Normalização, gíria, emojis, erros ortográficos, fuzzy matching. Desambiguação de termos ambíguos
  ("Apple", "Target", "Gap", "Monster") com contexto e confidence score. Assinalar marcas privadas ou
  com peso irrelevante na receita do grupo. Multilíngue (EN, ES, PT no mínimo).
- **NLP:** entidades, sentimento (transformer multilíngue), intenção de compra ("just bought",
  "sold out"), reclamações de produto (sinal negativo) e separação entre conversa de consumidores e
  conversa de investidores.
- **Qualidade:** deduplicação entre plataformas (hash + MinHash), deteção de bots e spam, deteção de
  campanhas coordenadas/pump (devem ser sinalizadas, não amplificadas), normalização pelo volume total
  de cada plataforma.
- **Sinal:** anomalia de volume vs baseline (z-score 7/30/90 dias) + aceleração + confirmação
  cross-platform + confirmação externa (Google Trends, Wikipedia).

### B. Compras de insiders em cluster (SEC Form 4)
- Ler os Form 4 em tempo quase real (feed/índices da EDGAR).
- Detetar **compras em mercado aberto** (código "P"), ignorando opções, planos 10b5-1, prémios e
  vendas para impostos.
- Sinal forte quando: vários insiders compram num curto período (cluster), compras grandes face ao
  salário/posição, CEO/CFO a comprar, small cap, compra depois de uma queda forte da ação.
- Também monitorizar **13D** (investidores ativistas) e **8-K** com eventos materiais (mudança de CEO,
  acordos relevantes, recompras).

### C. Contratos públicos
- **Anúncios diários de contratos do Departamento de Defesa** (defense.gov, contratos acima de $7,5M),
  **USAspending API** e **SAM.gov**.
- Mapear o adjudicatário ao ticker (incluindo subsidiárias), calcular o **valor do contrato em % da
  receita anual** e dar prioridade a contratos materiais em small/mid caps (defesa, nuclear, espaço,
  tecnologia governamental).

### D. Dados alternativos
- **Google Trends** e **Wikipedia Pageviews API** por marca/produto/empresa.
- **Rankings de apps** (feeds RSS públicos da App Store e equivalentes) para empresas com apps
  (ex.: DUOL, HOOD, UBER, ABNB). Fornecedores pagos (Sensor Tower, Appfigures) só com a minha aprovação.
- **Ofertas de emprego:** contagem de vagas por empresa ao longo do tempo (páginas de carreiras públicas
  ou fornecedor). Picos de contratação = expansão; congelamentos = alerta.
- **Amazon Best Seller Rank / ruturas de stock** via API autorizada (ex.: Keepa) se aprovado.
- **Tráfego web** (fornecedor, se aprovado).
- O objetivo é estimar tendências **antes dos resultados trimestrais** e comparar com o consenso.

### E. Resultados e deriva pós-resultados (PEAD)
- Calendário de resultados, EPS e receita reais vs consenso, revisões de guidance
  (fonte: Finnhub, Financial Modeling Prep ou Polygon — propor a melhor opção custo/qualidade).
- Sinal quando há surpresa forte (positiva ou negativa) + reação de preço/volume no dia, com
  horizonte de 5 a 60 dias. Dar prioridade a small/mid caps.
- Cruzar com os sinais do módulo D antes dos resultados (ex.: downloads a subir + consenso baixo).

### F. Eventos estruturais
- **Spin-offs:** detetar Form 10 e anúncios, acompanhar a nova empresa nos primeiros meses
  (vendas forçadas por fundos e índices).
- **Mudanças em índices:** anúncios de entradas/saídas do S&P 500/400/600 e calendário da
  reconstituição do Russell (junho), com previsão de candidatos.
- **Recompras de ações** anunciadas e **ações com short interest elevado** (se houver dados acessíveis).

### G. Prediction markets
- APIs da **Kalshi** e da **Polymarket**: mercados sobre tarifas, regulação, Fed, eleições,
  aprovações, energia, cripto.
- Mapear cada mercado a setores/tickers expostos (YAML configurável).
- Sinal quando a probabilidade muda de forma relevante (ex.: > 10 pontos em 24h) e as ações expostas
  ainda não reagiram.

### H. Watchlist do meu setor (machine vision, segurança, ótica industrial)
- Watchlist inicial configurável: CGNX, TDY, AXON, MSI, ZBRA, ROK, EMR, KEYS, ADI, NVDA (Jetson/edge AI),
  e equivalentes europeus/japoneses cotados nos EUA via ADR quando existirem.
- Recolher notícias (RSS), resultados, comunicados, sinais dos módulos B–E para estes tickers.
- Permitir que eu adicione **notas manuais** (observações gerais de mercado) como sinal com peso próprio.
  ⚠️ Só informação pública ou observação geral; o sistema nunca deve conter informação confidencial
  do meu empregador ou de clientes.

---

## 4. Dados de mercado

- Preços diários e intradiários, volume, market cap, setor (yfinance no MVP; adaptador para Polygon
  ou Alpaca Market Data).
- Benchmarks: SPY, IWM (small caps), QQQ e ETFs setoriais.
- Calcular retornos anormais vs benchmark e vs setor.

---

## 5. Alertas e relatórios

- **Alertas em tempo real** (Telegram, com email como alternativa) quando o score composto de um ticker
  ultrapassa um limiar ou quando há um evento de alta prioridade (ex.: cluster de insiders, contrato
  material, surpresa forte nos resultados). Cada alerta inclui: ticker, estratégia(s), direção,
  score, confiança, horizonte, evidências com links, liquidez e o preço no momento.
- Limitar o número de alertas por dia (configurável) para evitar ruído.
- **Resumo diário pré-abertura** (por volta das 13:30 de Lisboa, antes da abertura de Wall Street):
  principais sinais das últimas 24h, top 10 tickers por score, eventos do dia (resultados, dados
  macro, mercados de previsão), estado das posições em paper trading.
- **Resumo pós-fecho** (depois das 21:00 de Lisboa): desempenho dos sinais e das posições do dia.
- **Relatório semanal** de desempenho por estratégia.
- Opcional: usar a Claude API para redigir os resumos em linguagem natural (perguntar-me antes,
  por causa do custo).
- **Dashboard** (Streamlit): sinais em tempo real, ranking de tickers, gráficos de sinais vs preço,
  evidências, desempenho por estratégia, carteira de paper trading.

---

## 6. Backtest

- Para cada estratégia, construir um dataset histórico (o mais longo possível: Form 4, contratos,
  resultados, Google Trends e Wikipedia têm vários anos de histórico; social terá menos).
- **Event study:** retorno anormal em t+1, t+5, t+20 e t+60 dias depois do sinal.
- Métricas: hit rate, retorno médio e mediano, Sharpe, drawdown máximo, comparação com sinais aleatórios
  e com SPY/IWM.
- Incluir **custos realistas** (spread, comissões, slippage maior em small caps).
- Evitar **look-ahead bias** (usar só a informação disponível na hora do sinal) e **survivorship bias**
  (incluir empresas deslistadas quando possível).
- **Walk-forward validation** para afinar pesos e limiares sem sobre-ajuste.
- Resultado por estratégia, por setor, por market cap e por combinação de sinais (confluência).

---

## 7. Paper trading (1–2 meses)

- Regras de entrada e saída explícitas por estratégia (entrada quando o score passa X, saída por
  horizonte temporal, stop-loss e take-profit configuráveis).
- **Sizing:** máximo 2–5% do capital simulado por posição, limite de exposição por setor, número
  máximo de posições abertas.
- Executar no Alpaca Paper Trading (ou simulador interno com preços reais e custos simulados).
- Registar cada trade com o sinal que o originou, para atribuição de desempenho por estratégia.
- **Critérios de decisão definidos antes de começar** (propor valores, ex.: pelo menos 30 trades por
  estratégia, retorno acima do IWM depois de custos, drawdown máximo abaixo de um limite, resultados
  coerentes com o backtest). Ao fim do período, gerar um relatório "go / no-go" por estratégia.
- Nota: 1–2 meses servem para validar a execução e a coerência com o backtest; a prova estatística
  principal vem do backtest com anos de dados.

---

## 8. Stack sugerida

Python 3.12, DuckDB (→ PostgreSQL/TimescaleDB), polars/pandas, httpx async, APScheduler,
spaCy + transformers, datasketch (MinHash), vectorbt ou backtesting próprio, Alpaca SDK, Streamlit,
python-telegram-bot, pytest, Docker Compose. Configuração em `.env` e `config.yaml`
(fontes, watchlists, keywords, pesos, limiares, horários).
Deve poder correr 24/7 num VPS barato ou num PC em casa; propor a opção mais simples e fiável.

---

## 9. Forma de trabalhar

1. **Começa por propor** a arquitetura, o esquema de dados, a estrutura de pastas e a lista de fontes
   com custo estimado. **Espera pela minha aprovação.**
2. Fases:
   - **Fase 1 — Core:** universo de tickers, esquema `Signal`, scoring, armazenamento, scheduler,
     MockSources, testes.
   - **Fase 2 — Fontes gratuitas de alto valor:** Form 4 / 13D / 8-K (SEC), contratos (DoD, USAspending),
     resultados (fonte gratuita ou barata), Wikipedia, Google Trends, Kalshi/Polymarket, dados de mercado.
   - **Fase 3 — Alertas e relatórios:** Telegram, resumo diário pré-abertura e pós-fecho, dashboard.
   - **Fase 4 — Backtest** de cada estratégia + calibração de pesos.
   - **Fase 5 — Paper trading** com regras, sizing e relatórios de desempenho.
   - **Fase 6 — Social alpha** completo (Reddit, YouTube, Bluesky primeiro; X e TikTok depois, se aprovado)
     e restantes dados alternativos pagos.
3. No fim de cada fase: testes a passar, README atualizado, `.env.example`, resumo do que foi feito,
   do que falta e de qualquer custo novo.
4. Sempre que um sinal ou estratégia parecer bom demais no backtest, procura ativamente erros
   (look-ahead, dados errados, custos em falta) antes de o reportar.
