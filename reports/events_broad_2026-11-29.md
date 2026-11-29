# Eventos fora do S&P 500, com ESTADO (2026-11-29)

⚠️ Teste já usado → só treino e validação.

**Só investigação; conta DEMO / VIRTUAL; nada aqui é promessa de retorno.**

- universo: ações ordinárias fora do S&P 500 na data, preço ≥ $5, volume médio 20 sessões anteriores ≥ $2M
- escalões L ≥ $50M/dia, M $10–50M, S $2–10M · custos por lado 5 / 10 / 20 pb + $1/ordem
- sinais: 128829 · tentativas registadas até hoje: 134 · **teste selado**
- controlo: mesmo dia e escalão, ticker sorteado entre os elegíveis com algum evento no histórico

## 1. Sinal a sinal

| escalão | sinal | período | trades | R médio | t | acerto | R controlo | t vs controlo |
|---|---|---|---:|---:|---:|---:|---:|---:|
| L | EV_F13F_CONSENSUS | train | 4977 | -0.003 | -0.1 | +35% | 0.017 | -0.5 |
| L | EV_F13F_CONSENSUS | validation | 2835 | -0.031 | -1.3 | +34% | -0.030 | -0.0 |
| L | EV_F13F_CONSENSUS+STATE | train | 1952 | 0.051 | 1.0 | +29% | -0.058 | 1.7 |
| L | EV_F13F_CONSENSUS+STATE | validation | 1054 | 0.116 | 1.8 | +32% | 0.047 | 0.9 |
| L | EV_F13F_CONSENSUS+TRIG | train | 2693 | -0.118 | -2.3 | +24% | -0.088 | -0.5 |
| L | EV_F13F_CONSENSUS+TRIG | validation | 1423 | -0.001 | -0.0 | +27% | -0.020 | 0.3 |
| L | EV_F13F_TOP | train | 2295 | 0.114 | 3.7 | +40% | 0.101 | 0.3 |
| L | EV_F13F_TOP | validation | 1404 | 0.125 | 2.8 | +37% | 0.007 | 2.3 |
| L | EV_F13F_TOP+STATE | train | 962 | 0.392 | 5.9 | +40% | 0.146 | 3.1 |
| L | EV_F13F_TOP+STATE | validation | 483 | 0.398 | 2.8 | +35% | 0.029 | 2.4 |
| L | EV_F13F_TOP+TRIG | train | 1236 | 0.233 | 4.2 | +34% | 0.140 | 1.4 |
| L | EV_F13F_TOP+TRIG | validation | 751 | 0.354 | 4.2 | +35% | 0.118 | 2.5 |
| L | EV_PEAD_UP | train | 936 | 0.115 | 2.1 | +38% | 0.016 | 1.6 |
| L | EV_PEAD_UP | validation | 496 | 0.151 | 1.9 | +35% | 0.154 | -0.0 |
| L | EV_PEAD_UP+STATE | train | 707 | 0.122 | 1.9 | +36% | 0.021 | 1.3 |
| L | EV_PEAD_UP+STATE | validation | 331 | 0.224 | 2.0 | +37% | 0.124 | 0.8 |
| L | EV_PEAD_UP+TRIG | train | 851 | 0.124 | 2.1 | +34% | -0.027 | 2.3 |
| L | EV_PEAD_UP+TRIG | validation | 447 | 0.199 | 2.2 | +34% | 0.183 | 0.1 |
| M | EV_F13F_CONSENSUS | train | 10187 | -0.119 | -6.7 | +34% | -0.128 | 0.4 |
| M | EV_F13F_CONSENSUS | validation | 3473 | -0.017 | -0.8 | +36% | 0.003 | -0.6 |
| M | EV_F13F_CONSENSUS+STATE | train | 3929 | -0.222 | -8.9 | +26% | -0.197 | -0.8 |
| M | EV_F13F_CONSENSUS+STATE | validation | 1150 | 0.048 | 0.6 | +32% | 0.000 | 0.5 |
| M | EV_F13F_CONSENSUS+TRIG | train | 5871 | -0.223 | -9.8 | +25% | -0.175 | -1.8 |
| M | EV_F13F_CONSENSUS+TRIG | validation | 1691 | 0.090 | 2.0 | +29% | -0.011 | 1.7 |
| M | EV_F13F_TOP | train | 3591 | 0.087 | 4.2 | +42% | 0.022 | 2.5 |
| M | EV_F13F_TOP | validation | 895 | 0.029 | 0.6 | +36% | -0.053 | 1.4 |
| M | EV_F13F_TOP+STATE | train | 1274 | 0.201 | 4.0 | +39% | 0.067 | 2.2 |
| M | EV_F13F_TOP+STATE | validation | 255 | 0.023 | 0.1 | +36% | -0.129 | 0.8 |
| M | EV_F13F_TOP+TRIG | train | 1908 | 0.113 | 3.1 | +34% | 0.069 | 0.9 |
| M | EV_F13F_TOP+TRIG | validation | 437 | 0.097 | 0.8 | +35% | 0.060 | 0.3 |
| M | EV_PEAD_UP | train | 1713 | -0.092 | -2.9 | +32% | -0.106 | 0.3 |
| M | EV_PEAD_UP | validation | 645 | 0.135 | 1.8 | +34% | 0.137 | -0.0 |
| M | EV_PEAD_UP+STATE | train | 1120 | -0.100 | -2.2 | +31% | -0.151 | 1.0 |
| M | EV_PEAD_UP+STATE | validation | 386 | 0.110 | 1.2 | +36% | 0.099 | 0.1 |
| M | EV_PEAD_UP+TRIG | train | 1524 | -0.104 | -2.9 | +30% | -0.066 | -0.6 |
| M | EV_PEAD_UP+TRIG | validation | 581 | 0.173 | 2.1 | +35% | 0.050 | 1.3 |
| S | EV_F13F_CONSENSUS | train | 8314 | -0.131 | -10.1 | +32% | -0.142 | 0.6 |
| S | EV_F13F_CONSENSUS | validation | 2553 | -0.035 | -1.4 | +36% | -0.040 | 0.1 |
| S | EV_F13F_CONSENSUS+STATE | train | 2800 | -0.230 | -6.7 | +25% | -0.220 | -0.2 |
| S | EV_F13F_CONSENSUS+STATE | validation | 764 | -0.098 | -1.5 | +29% | 0.039 | -1.4 |
| S | EV_F13F_CONSENSUS+TRIG | train | 4460 | -0.200 | -8.4 | +24% | -0.186 | -0.5 |
| S | EV_F13F_CONSENSUS+TRIG | validation | 1340 | 0.039 | 0.8 | +29% | -0.051 | 1.5 |
| S | EV_F13F_TOP | train | 2365 | 0.038 | 1.5 | +40% | 0.005 | 1.0 |
| S | EV_F13F_TOP | validation | 395 | -0.078 | -1.3 | +29% | -0.147 | 0.9 |
| S | EV_F13F_TOP+STATE | train | 733 | 0.376 | 4.3 | +40% | 0.074 | 3.0 |
| S | EV_F13F_TOP+STATE | validation | 87 | -0.042 | -0.2 | +26% | -0.160 | 0.5 |
| S | EV_F13F_TOP+TRIG | train | 1121 | 0.240 | 4.4 | +35% | 0.074 | 2.4 |
| S | EV_F13F_TOP+TRIG | validation | 180 | 0.012 | 0.1 | +27% | 0.072 | -0.4 |
| S | EV_PEAD_UP | train | 1147 | -0.087 | -2.1 | +31% | -0.137 | 1.0 |
| S | EV_PEAD_UP | validation | 417 | 0.135 | 1.3 | +35% | 0.056 | 0.6 |
| S | EV_PEAD_UP+STATE | train | 651 | -0.169 | -2.9 | +28% | -0.128 | -0.6 |
| S | EV_PEAD_UP+STATE | validation | 189 | 0.108 | 0.6 | +36% | 0.005 | 0.5 |
| S | EV_PEAD_UP+TRIG | train | 1024 | -0.082 | -1.8 | +29% | -0.084 | 0.0 |
| S | EV_PEAD_UP+TRIG | validation | 378 | 0.114 | 1.0 | +33% | -0.011 | 1.1 |

## 2. Carteira com a política de risco (100% do orçamento em event-driven, investigação)

| escalão | conjunto | período | retorno | Sharpe | DD máx | trades | R médio | exposição | S&P500 TR | Nasdaq100 TR |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| L | eventos | train | -7.77% | -1.01 | +8.42% | 201 | -0.183 | +4% | +35.57% | +30.08% |
| L | eventos | validation | -5.65% | -1.09 | +7.40% | 222 | -0.056 | +23% | +14.58% | +20.82% |
| L | eventos+gatilho | train | -8.07% | -0.85 | +8.40% | 204 | -0.229 | +11% | +35.57% | +30.08% |
| L | eventos+gatilho | validation | -8.10% | -2.16 | +8.60% | 60 | -0.628 | +9% | +14.58% | +20.82% |
| L | eventos+ESTADO | train | -7.11% | -1.14 | +8.49% | 85 | -0.427 | +5% | +35.57% | +30.08% |
| L | eventos+ESTADO | validation | -5.77% | -1.04 | +7.84% | 130 | -0.120 | +20% | +14.58% | +20.82% |
| L | EV_F13F_TOP (pós-hoc) | train | +11.74% | 0.85 | +7.45% | 337 | 0.174 | +15% | +35.57% | +30.08% |
| L | EV_F13F_TOP (pós-hoc) | validation | +9.48% | 1.49 | +4.42% | 140 | 0.328 | +23% | +14.58% | +20.82% |
| L | EV_F13F_TOP+STATE (pós-hoc) | train | +7.82% | 0.55 | +7.41% | 169 | 0.303 | +18% | +35.57% | +30.08% |
| L | EV_F13F_TOP+STATE (pós-hoc) | validation | -2.00% | -0.26 | +7.50% | 101 | -0.033 | +19% | +14.58% | +20.82% |
| L | EV_F13F_TOP+TRIG (pós-hoc) | train | +13.16% | 0.82 | +4.96% | 173 | 0.329 | +17% | +35.57% | +30.08% |
| L | EV_F13F_TOP+TRIG (pós-hoc) | validation | +1.51% | 0.28 | +6.30% | 95 | 0.110 | +22% | +14.58% | +20.82% |
| L | EV_PEAD_UP+TRIG (pós-hoc) | train | -8.28% | -1.39 | +8.46% | 78 | -0.515 | +3% | +35.57% | +30.08% |
| L | EV_PEAD_UP+TRIG (pós-hoc) | validation | -2.21% | -0.35 | +6.43% | 115 | -0.071 | +24% | +14.58% | +20.82% |
| M | eventos | train | -8.34% | -1.22 | +8.78% | 128 | -0.343 | +4% | +35.57% | +30.08% |
| M | eventos | validation | -6.62% | -1.41 | +8.43% | 179 | -0.146 | +16% | +14.58% | +20.82% |
| M | eventos+gatilho | train | -7.74% | -0.91 | +8.65% | 190 | -0.187 | +9% | +35.57% | +30.08% |
| M | eventos+gatilho | validation | -3.72% | -0.57 | +7.43% | 131 | 0.001 | +26% | +14.58% | +20.82% |
| M | eventos+ESTADO | train | -7.91% | -1.12 | +8.34% | 87 | -0.403 | +4% | +35.57% | +30.08% |
| M | eventos+ESTADO | validation | -7.03% | -1.67 | +8.59% | 103 | -0.321 | +18% | +14.58% | +20.82% |
| S | eventos | train | -7.02% | -0.86 | +8.16% | 154 | -0.194 | +4% | +35.57% | +30.08% |
| S | eventos | validation | -7.84% | -2.00 | +8.74% | 159 | -0.184 | +14% | +14.58% | +20.82% |
| S | eventos+gatilho | train | -6.75% | -0.64 | +8.79% | 135 | -0.252 | +7% | +35.57% | +30.08% |
| S | eventos+gatilho | validation | -9.19% | -2.16 | +9.35% | 118 | -0.351 | +15% | +14.58% | +20.82% |
| S | eventos+ESTADO | train | -4.21% | -0.42 | +8.15% | 75 | -0.243 | +6% | +35.57% | +30.08% |
| S | eventos+ESTADO | validation | -2.31% | -0.45 | +7.93% | 109 | 0.026 | +21% | +14.58% | +20.82% |
