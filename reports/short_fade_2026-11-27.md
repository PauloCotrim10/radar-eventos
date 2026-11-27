# Short de gaps após pico de volume — verificação (2026-11-27)

Regra: gap na abertura ≥ +10% e volume da véspera ≥ 3× a média de 20 dias → **vender a descoberto na abertura**, recomprar no fecho do dia (0) ou h sessões depois. Ganho positivo = a ação desceu.

> ⚠️ Regra encontrada a olhar para todo o histórico: **não há período fora da amostra**. Isto testa robustez, não valida. Só paper trading futuro pode confirmar.

## 1. Preço real e custo de empréstimo (anual)

| Variante | n | Dia | 1 | 2 | 3 | 5 sessões | Hit (5) | Pior 1% (5) | Pior trade (5) |
|---|---|---|---|---|---|---|---|---|---|
| preço ≥ $2, empréstimo 10% | 2,009 | +1.19% (t 1.9) | +4.94% (t 6.7) | +5.89% (t 7.7) | +7.39% (t 9.3) | +8.64% (t 9.4) | 67% | -132% | -500% |
| preço ≥ $5, empréstimo 10% | 1,224 | +1.91% (t 2.6) | +5.14% (t 6.0) | +6.69% (t 7.8) | +8.28% (t 9.3) | +8.92% (t 8.2) | 65% | -109% | -500% |
| preço ≥ $5, empréstimo 50% | 1,224 | +1.75% (t 2.4) | +4.99% (t 5.8) | +6.37% (t 7.4) | +7.80% (t 8.8) | +8.13% (t 7.5) | 63% | -110% | -500% |
| preço ≥ $5, empréstimo 100% | 1,224 | +1.55% (t 2.1) | +4.79% (t 5.6) | +5.97% (t 6.9) | +7.21% (t 8.1) | +7.13% (t 6.6) | 61% | -111% | -500% |
| preço ≥ $5, empréstimo 200% | 1,224 | +1.16% (t 1.6) | +4.39% (t 5.1) | +5.18% (t 6.0) | +6.02% (t 6.8) | +5.15% (t 4.7) | 57% | -113% | -500% |

## 2. Liquidez (preço ≥ $5, empréstimo 50%)

| Variante | n | Dia | 1 | 2 | 3 | 5 sessões | Hit (5) | Pior 1% (5) | Pior trade (5) |
|---|---|---|---|---|---|---|---|---|---|
| liquidez L | 373 | +1.85% (t 1.4) | +3.68% (t 2.0) | +5.23% (t 2.9) | +8.07% (t 5.1) | +8.61% (t 5.1) | 62% | -98% | -175% |
| liquidez M | 350 | +1.53% (t 1.4) | +2.82% (t 1.8) | +5.51% (t 4.0) | +6.96% (t 4.5) | +6.52% (t 2.7) | 63% | -162% | -500% |
| liquidez S | 501 | +1.83% (t 1.4) | +7.47% (t 6.5) | +7.82% (t 6.0) | +8.20% (t 5.5) | +8.89% (t 5.4) | 64% | -105% | -370% |

## 3. Por ano (preço ≥ $5, empréstimo 50%)

| Variante | n | Dia | 1 | 2 | 3 | 5 sessões | Hit (5) | Pior 1% (5) | Pior trade (5) |
|---|---|---|---|---|---|---|---|---|---|
| 2021 | 6 | +4.09% (t 1.1) | +5.71% (t 1.4) | +4.59% (t 1.1) | +7.94% (t 1.5) | +8.28% (t 1.5) | 50% | -4% | -4% |
| 2022 | 156 | +2.64% (t 1.9) | +5.75% (t 3.1) | +6.26% (t 3.2) | +8.17% (t 3.4) | +8.11% (t 3.3) | 61% | -75% | -84% |
| 2023 | 171 | +2.09% (t 1.5) | +5.99% (t 4.2) | +6.73% (t 4.3) | +7.49% (t 4.8) | +8.55% (t 4.6) | 65% | -50% | -103% |
| 2024 | 280 | +0.77% (t 0.4) | +4.36% (t 2.5) | +6.04% (t 3.5) | +6.63% (t 3.3) | +4.28% (t 1.8) | 58% | -119% | -370% |
| 2025 | 334 | +2.71% (t 2.3) | +6.31% (t 4.5) | +5.95% (t 3.6) | +7.72% (t 4.4) | +8.47% (t 3.6) | 63% | -105% | -500% |
| 2026 | 277 | +0.83% (t 0.5) | +2.96% (t 1.2) | +7.08% (t 3.1) | +9.08% (t 4.4) | +11.35% (t 4.6) | 69% | -173% | -288% |

## 4. Stop-loss contra squeezes (preço ≥ $5, empréstimo 50%)

| Variante | n | Dia | 1 | 2 | 3 | 5 sessões | Hit (5) | Pior 1% (5) | Pior trade (5) |
|---|---|---|---|---|---|---|---|---|---|
| sem stop | 1,224 | +1.75% (t 2.4) | +4.99% (t 5.8) | +6.37% (t 7.4) | +7.80% (t 8.8) | +8.13% (t 7.5) | 63% | -110% | -500% |
| stop +15% | 1,224 | +0.38% (t 0.9) | +1.60% (t 3.0) | +1.65% (t 2.8) | +2.12% (t 3.4) | +1.84% (t 2.8) | 43% | -18% | -18% |
| stop +30% | 1,224 | +1.11% (t 2.1) | +2.88% (t 4.4) | +3.23% (t 4.6) | +3.80% (t 5.0) | +3.85% (t 4.7) | 53% | -33% | -33% |

## 5. Concentração e dependência de colapsos (preço ≥ $5, empréstimo 50%, 5 sessões)

- Tickers distintos: 852; os 10 maiores contribuem 17% do ganho total; os 50 maiores 55%.
- Sem os trades em que a ação caiu ≥ 60%: média +4.19% (n=1,152).
- Top 10: MLGO (4), LPA (3), OMH (4), MCTR (2), JEM (4), TNON (3), ACON (3), SDEV (2), AMTD (2), VERO (2)

## 6. Carteira (5% do capital por short, até 5 por dia, resto em caixa, preço ≥ $5)

| Cenário | Detenção | Total | SPY | CAGR | Max DD | Trades | Blocos com −50% ou pior |
|---|---|---|---|---|---|---|---|
| empréstimo 50%, sem stop | 0 | +133% | +54% | +19% | 31% | 1,191 | 0 |
| empréstimo 50%, sem stop | 1 | +1493% | +54% | +74% | 37% | 1,183 | 0 |
| empréstimo 50%, sem stop | 5 | +8706% | +54% | +146% | 27% | 1,176 | 0 |
| empréstimo 50%, stop +30% | 0 | +67% | +54% | +11% | 15% | 1,191 | 0 |
| empréstimo 50%, stop +30% | 1 | +369% | +54% | +36% | 20% | 1,183 | 0 |
| empréstimo 50%, stop +30% | 5 | +718% | +54% | +53% | 15% | 1,176 | 0 |
| empréstimo 100%, stop +30% | 0 | +49% | +54% | +8% | 16% | 1,191 | 0 |
| empréstimo 100%, stop +30% | 1 | +318% | +54% | +33% | 20% | 1,183 | 0 |
| empréstimo 100%, stop +30% | 5 | +359% | +54% | +36% | 18% | 1,176 | 0 |

## Limitações

- Disponibilidade para short (locate) não é observável no histórico: muitas destas ações não estariam disponíveis, ou só com custos acima de 100%/ano. A Alpaca só permite short em ações easy-to-borrow.
- Entrada ao preço de abertura oficial: num gap, o primeiro preço executável pode ser pior (assumidos 50 pb).
- O stop assume execução exatamente no nível; em squeezes há saltos acima do stop (perdas maiores).
- Shorts têm perda ilimitada; a coluna 'pior trade' mostra o que um único squeeze faz.
