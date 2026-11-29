# Technical Radar — 1.ª corrida de investigação (2026-11-29)

**Só investigação. Nenhum resultado aqui é uma promessa de retorno. Conta DEMO / VIRTUAL.**

- config hash `5f6f74aba9cb` · política `7228b77eb107` · features `features-v1` · snapshot 2026-11-25
- universo: S&P 500 point-in-time (Wikipedia), 595 tickers no período
- sinais gerados: 99586 · tentativas registadas até hoje: 18
- divisão: treino ['2021-11-29', '2024-11-29'], validação ['2024-12-02', '2025-11-28'] · **teste selado** (só se abre com parâmetros congelados)
- custos: 5 pb por lado + $1 por ordem (×1 / ×1,5 / ×2 no stress)

## 1. Estratégias, sinal a sinal (sem limites de carteira)

R = ganho em múltiplos do risco até ao stop. Controlo = mesmo dia e regras, ticker sorteado no S&P 500.

| estratégia | período | trades | R médio | t | acerto | PF | R controlo | t vs controlo |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| TA007_HIGH_20D | train | 24979 | 0.012 | 1.3 | +37% | 1.02 | -0.020 | 3.1 |
| TA007_HIGH_20D | validation | 7701 | -0.067 | -3.6 | +34% | 0.88 | -0.063 | -0.2 |
| TA012_VCP | train | 109 | 1.151 | 3.1 | +34% | 2.60 | 0.013 | 2.9 |
| TA012_VCP | validation | 48 | -0.045 | -0.1 | +23% | 0.96 | 0.103 | -0.3 |
| TA027_EMA21_BOUNCE | train | 5199 | 0.039 | 1.9 | +37% | 1.07 | 0.005 | 1.5 |
| TA027_EMA21_BOUNCE | validation | 2139 | -0.119 | -3.9 | +32% | 0.82 | -0.104 | -0.4 |
| TA029_10W_MA_BOUNCE | train | 7332 | 0.113 | 4.5 | +29% | 1.22 | 0.012 | 3.6 |
| TA029_10W_MA_BOUNCE | validation | 2988 | -0.109 | -2.7 | +23% | 0.80 | -0.008 | -2.0 |
| TA046_RSI2_REVERSAL | train | 13959 | 0.040 | 10.4 | +64% | 1.28 | 0.013 | 6.0 |
| TA046_RSI2_REVERSAL | validation | 6244 | -0.028 | -4.4 | +60% | 0.85 | -0.010 | -2.4 |
| TA065_WYCKOFF_SPRING | train | 2713 | 0.038 | 1.2 | +39% | 1.06 | 0.016 | 0.6 |
| TA065_WYCKOFF_SPRING | validation | 882 | 0.054 | 1.0 | +39% | 1.09 | -0.012 | 1.0 |
| TA082_FIB_618_BOUNCE 🔬 | train | 1329 | -0.104 | -2.7 | +37% | 0.84 | -0.029 | -1.8 |
| TA082_FIB_618_BOUNCE 🔬 | validation | 454 | 0.130 | 1.8 | +44% | 1.23 | 0.013 | 1.5 |
| TA086_CROSS_SECTIONAL_MOMENTUM | train | 250 | 0.137 | 1.6 | +48% | 1.31 | -0.003 | 1.5 |
| TA086_CROSS_SECTIONAL_MOMENTUM | validation | 120 | 0.398 | 1.5 | +49% | 1.98 | 0.070 | 1.2 |

🔬 = research_only (Elliott/Fibonacci, regra do handoff).

## 2. Carteira com a política (0,25% risco/trade, 5%/posição, 50% bruto, 10 posições, travões)

| conjunto | período | custos | retorno | CAGR | Sharpe | DD máx | trades | R médio | S&P500 TR | Nasdaq100 TR | dias travados |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| todas | train | ×1.0 | -7.53% | -2.58% | -0.87 | +8.63% | 132 | -0.269 | +35.57% | +30.08% | 551 |
| todas | train | ×1.5 | -7.87% | -2.70% | -0.93 | +8.61% | 128 | -0.277 | +35.57% | +30.08% | 552 |
| todas | train | ×2.0 | -8.07% | -2.76% | -0.96 | +8.87% | 129 | -0.287 | +35.57% | +30.08% | 559 |
| todas | validation | ×1.0 | -3.04% | -3.08% | -0.55 | +7.15% | 264 | -0.086 | +14.58% | +20.82% | 0 |
| todas | validation | ×1.5 | -1.51% | -1.53% | -0.26 | +6.79% | 270 | -0.063 | +14.58% | +20.82% | 1 |
| todas | validation | ×2.0 | -5.93% | -6.00% | -1.12 | +7.44% | 260 | -0.098 | +14.58% | +20.82% | 1 |
| todas+regime(TA099) | train | ×1.0 | +1.60% | +0.53% | 0.16 | +6.16% | 527 | 0.032 | +35.57% | +30.08% | 0 |
| todas+regime(TA099) | train | ×1.5 | +1.11% | +0.37% | 0.11 | +6.05% | 522 | 0.033 | +35.57% | +30.08% | 0 |
| todas+regime(TA099) | train | ×2.0 | +0.77% | +0.26% | 0.09 | +6.25% | 524 | 0.025 | +35.57% | +30.08% | 0 |
| todas+regime(TA099) | validation | ×1.0 | -1.32% | -1.34% | -0.30 | +3.34% | 225 | -0.060 | +14.58% | +20.82% | 0 |
| todas+regime(TA099) | validation | ×1.5 | -2.88% | -2.92% | -0.65 | +4.44% | 219 | -0.108 | +14.58% | +20.82% | 0 |
| todas+regime(TA099) | validation | ×2.0 | -2.38% | -2.41% | -0.54 | +3.89% | 221 | -0.071 | +14.58% | +20.82% | 0 |

## 3. Correção para tentativas múltiplas (Deflated Sharpe, custos ×1)

Probabilidade de o Sharpe verdadeiro ser > 0 depois de descontar 18 tentativas registadas.

| conjunto | período | Sharpe anual | DSR |
|---|---|---:|---:|
| todas | train | -0.87 | +0% |
| todas | validation | -0.55 | +1% |
| todas+regime(TA099) | train | 0.16 | +6% |
| todas+regime(TA099) | validation | -0.30 | +2% |
