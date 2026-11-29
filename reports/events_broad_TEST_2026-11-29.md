# Eventos fora do S&P 500 — 1.ª corrida (2026-11-29)

**Só investigação; conta DEMO / VIRTUAL; nada aqui é promessa de retorno.**

- universo: ações ordinárias fora do S&P 500 na data, preço ≥ $5, volume médio 20 sessões anteriores ≥ $2M
- escalões L ≥ $50M/dia, M $10–50M, S $2–10M · custos por lado 5 / 10 / 20 pb + $1/ordem
- sinais: 25016 · tentativas registadas até hoje: 78
- controlo: mesmo dia e escalão, ticker sorteado entre os elegíveis com algum evento no histórico

## 1. Sinal a sinal

| escalão | sinal | período | trades | R médio | t | acerto | R controlo | t vs controlo |
|---|---|---|---:|---:|---:|---:|---:|---:|
| L | EV_F13F_TOP | test | 2889 | 0.002 | 0.1 | +38% | -0.038 | 1.3 |
| L | EV_F13F_TOP | train | 2295 | 0.114 | 3.7 | +40% | 0.112 | 0.0 |
| L | EV_F13F_TOP | validation | 1404 | 0.125 | 2.8 | +37% | -0.001 | 2.4 |
| L | EV_F13F_TOP+TRIG | test | 1411 | -0.044 | -1.0 | +28% | -0.056 | 0.2 |
| L | EV_F13F_TOP+TRIG | train | 1236 | 0.233 | 4.2 | +34% | 0.159 | 1.0 |
| L | EV_F13F_TOP+TRIG | validation | 751 | 0.354 | 4.2 | +35% | 0.131 | 2.3 |

## 2. Carteira com a política de risco (100% do orçamento em event-driven, investigação)

| escalão | conjunto | período | retorno | Sharpe | DD máx | trades | R médio | exposição | S&P500 TR | Nasdaq100 TR |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| L | EV_F13F_TOP custos×1.0 | train | +11.74% | 0.85 | +7.45% | 337 | 0.174 | +15% | +35.57% | +30.08% |
| L | EV_F13F_TOP custos×2.0 | train | +7.58% | 0.61 | +7.87% | 337 | 0.156 | +15% | +35.57% | +30.08% |
| L | EV_F13F_TOP custos×1.0 | validation | +9.48% | 1.49 | +4.42% | 140 | 0.328 | +23% | +14.58% | +20.82% |
| L | EV_F13F_TOP custos×2.0 | validation | +8.71% | 1.38 | +4.48% | 140 | 0.308 | +23% | +14.58% | +20.82% |
| L | EV_F13F_TOP custos×1.0 | test | -0.87% | -0.09 | +7.10% | 166 | -0.016 | +23% | +6.49% | +3.19% |
| L | EV_F13F_TOP custos×2.0 | test | -1.80% | -0.23 | +7.40% | 166 | -0.028 | +22% | +6.49% | +3.19% |
| L | EV_F13F_TOP+TRIG custos×1.0 | train | +13.16% | 0.82 | +4.96% | 173 | 0.329 | +17% | +35.57% | +30.08% |
| L | EV_F13F_TOP+TRIG custos×2.0 | train | +12.04% | 0.75 | +5.09% | 173 | 0.310 | +17% | +35.57% | +30.08% |
| L | EV_F13F_TOP+TRIG custos×1.0 | validation | +1.51% | 0.28 | +6.30% | 95 | 0.110 | +22% | +14.58% | +20.82% |
| L | EV_F13F_TOP+TRIG custos×2.0 | validation | +1.08% | 0.21 | +6.34% | 95 | 0.093 | +22% | +14.58% | +20.82% |
| L | EV_F13F_TOP+TRIG custos×1.0 | test | +8.77% | 1.12 | +4.67% | 108 | 0.367 | +23% | +6.49% | +3.19% |
| L | EV_F13F_TOP+TRIG custos×2.0 | test | +8.03% | 1.04 | +4.68% | 108 | 0.349 | +23% | +6.49% | +3.19% |
