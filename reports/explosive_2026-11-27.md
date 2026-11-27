# Subidas explosivas (≥ +30% num dia) — 2026-11-27

Universo: ações comuns, preço real na véspera ≥ $1, liquidez 20d ≥ $1M/dia. 4,555,561 dias-ação; **4,819 dias explosivos** (0.106% — cerca de 1 em 945).

## Catalisador no próprio dia

(8-K medidos nas 1,227 subidas de empresas com histórico de 8-K.)

- 8-K publicado na noite anterior / antes da abertura: **58%** das subidas (vs 4.1% dos dias normais).
- 8-K publicado durante a sessão: 1% (vs 0.3%).
- Abertura já ≥ +10% face ao fecho anterior: 57% das subidas (o resto da subida acontece durante a sessão).

## O que já era público ANTES da abertura (precursores)

Lift = quantas vezes o sinal é mais frequente antes de um dia explosivo do que num dia normal. P(explosivo | sinal) = probabilidade de o dia ser explosivo quando o sinal está presente (base: 0.106%).

| Sinal antes da abertura | % dos explosivos | % dos dias normais | Lift | P(explosivo \| sinal) |
|---|---|---|---|---|
| k8_3_02_premarket | 0.7% | 0.04% | 18.2× | 1.89% |
| run_up_5d | 30.9% | 2.16% | 14.3× | 1.50% |
| volume_spike_prev | 22.5% | 2.19% | 10.3× | 1.07% |
| k8_2_02_premarket | 9.7% | 0.95% | 10.2× | 1.06% |
| k8_3_01_premarket | 0.1% | 0.01% | 9.2× | 0.97% |
| crashed_52w | 36.1% | 4.80% | 7.5× | 0.79% |
| k8_7_01_premarket | 5.4% | 0.72% | 7.5× | 0.79% |
| k8_8_01_premarket | 3.9% | 0.56% | 6.9× | 0.73% |
| k8_1_01_premarket | 2.0% | 0.30% | 6.6× | 0.69% |
| k8_1_02_premarket | 0.2% | 0.03% | 6.1× | 0.64% |
| k8_premarket | 14.8% | 2.60% | 5.7× | 0.60% |
| k8_2_01_premarket | 0.1% | 0.03% | 4.7× | 0.50% |
| sub_5usd | 55.9% | 12.40% | 4.5× | 0.48% |
| accumulation | 8.6% | 2.21% | 3.9× | 0.41% |
| k8_3_02_30d | 2.4% | 0.86% | 2.8× | 0.29% |
| d13 | 7.3% | 3.97% | 1.8× | 0.19% |
| k8_5_02_premarket | 0.9% | 0.50% | 1.7× | 0.18% |
| liq_S | 55.1% | 37.65% | 1.5× | 0.15% |
| k8_1_01_30d | 5.6% | 5.94% | 0.9× | 0.10% |
| g13 | 18.0% | 19.27% | 0.9× | 0.10% |
| contracts | 0.0% | 0.02% | 0.9× | 0.09% |
| insiders | 4.5% | 5.16% | 0.9× | 0.09% |
| k8_8_01_30d | 8.0% | 10.03% | 0.8× | 0.08% |
| ins_cluster | 1.8% | 2.29% | 0.8× | 0.08% |
| k8_30d | 22.2% | 38.33% | 0.6× | 0.06% |
| pead_up | 0.5% | 1.40% | 0.4× | 0.04% |
| congress_buy | 0.4% | 5.71% | 0.1× | 0.01% |

## Teste negociável: compra na abertura, saída no fecho do dia (0) ou 1–5 sessões depois

Líquido de custos (10/20/40 pb pela liquidez + 50 pb de slippage em aberturas com gap ≥ 5%). Regras fixadas antes de correr. Treino ≤ 2024; teste 2025+. Com ~10 regras × 5 detenções, um t abaixo de ~2,8 pode ser acaso.

| Regra | Período | n | Dia (horas) | 1 sessão | 2 | 3 | 5 | Hit (dia) | Dias ≥ +30% |
|---|---|---|---|---|---|---|---|---|---|
| 8K_premarket | treino | 66,736 | -0.26% (t -13.2) | -0.19% (t -7.7) | -0.14% (t -5.1) | -0.11% (t -3.7) | -0.05% (t -1.5) | 45% | 0.5% |
| 8K_premarket | teste | 53,236 | -0.36% (t -16.7) | -0.32% (t -11.3) | -0.23% (t -6.1) | -0.13% (t -3.0) | -0.05% (t -1.0) | 45% | 0.7% |
| gap10 | treino | 6,776 | -1.45% (t -6.2) | -2.12% (t -7.7) | -2.25% (t -7.5) | -2.36% (t -6.9) | -2.97% (t -7.9) | 39% | 18.5% |
| gap10 | teste | 7,297 | -1.97% (t -8.1) | -3.11% (t -9.8) | -3.77% (t -11.7) | -3.94% (t -10.2) | -5.32% (t -11.4) | 36% | 20.2% |
| gap20 | treino | 1,936 | -1.67% (t -2.7) | -3.53% (t -5.0) | -3.79% (t -5.1) | -4.30% (t -5.5) | -4.87% (t -5.3) | 37% | 47.1% |
| gap20 | teste | 2,280 | -2.40% (t -3.9) | -4.77% (t -5.8) | -5.64% (t -6.9) | -5.72% (t -5.8) | -7.59% (t -6.8) | 35% | 47.9% |
| 8K_premarket_gap10 | treino | 1,680 | +0.39% (t 1.0) | +1.12% (t 3.3) | +1.08% (t 3.1) | +1.46% (t 4.0) | +1.62% (t 4.2) | 48% | 15.5% |
| 8K_premarket_gap10 | teste | 2,001 | -0.75% (t -3.4) | -0.66% (t -2.4) | -0.74% (t -2.5) | -0.27% (t -0.6) | -0.49% (t -1.1) | 44% | 16.8% |
| 8K_premarket_gap20 | treino | 390 | +1.02% (t 1.5) | +3.28% (t 3.6) | +3.21% (t 3.4) | +3.28% (t 3.5) | +3.69% (t 3.7) | 49% | 47.7% |
| 8K_premarket_gap20 | teste | 570 | -0.08% (t -0.1) | +0.34% (t 0.5) | +0.22% (t 0.3) | +1.46% (t 1.1) | +1.20% (t 0.9) | 46% | 44.9% |
| 8K_1.01_premarket_gap10 | treino | 109 | +4.44% (t 0.9) | +5.53% (t 2.0) | +5.79% (t 2.1) | +5.65% (t 2.1) | +5.75% (t 2.3) | 42% | 28.4% |
| 8K_1.01_premarket_gap10 | teste | 163 | -1.57% (t -1.9) | -2.35% (t -2.0) | -1.67% (t -1.2) | +1.75% (t 0.4) | +2.37% (t 0.6) | 34% | 30.1% |
| 8K_8.01_premarket_gap10 | treino | 245 | +2.74% (t 1.2) | +2.59% (t 1.9) | +2.40% (t 1.6) | +2.97% (t 2.0) | +3.28% (t 2.2) | 48% | 25.3% |
| 8K_8.01_premarket_gap10 | teste | 323 | -0.72% (t -1.0) | -0.52% (t -0.6) | -0.78% (t -0.8) | -1.10% (t -1.1) | -1.27% (t -1.2) | 41% | 32.2% |
| 8K_2.02_premarket_gap10 | treino | 1,412 | -0.05% (t -0.2) | +0.58% (t 1.9) | +0.68% (t 2.1) | +1.07% (t 3.2) | +1.25% (t 3.5) | 48% | 12.3% |
| 8K_2.02_premarket_gap10 | teste | 1,631 | -0.76% (t -3.4) | -0.55% (t -2.0) | -0.62% (t -2.1) | -0.33% (t -1.0) | -0.74% (t -2.1) | 45% | 13.4% |
| insiders30_gap10 | treino | 307 | +0.42% (t 0.3) | +1.16% (t 0.7) | +0.44% (t 0.3) | -1.52% (t -1.1) | -3.67% (t -2.5) | 44% | 19.9% |
| insiders30_gap10 | teste | 318 | -3.01% (t -3.6) | -3.32% (t -3.0) | -3.58% (t -2.6) | -3.81% (t -1.9) | -6.32% (t -2.9) | 29% | 15.1% |
| volspike_gap10 | treino | 1,176 | -2.64% (t -3.4) | -5.42% (t -5.8) | -6.02% (t -5.8) | -7.01% (t -5.9) | -7.05% (t -5.5) | 36% | 26.9% |
| volspike_gap10 | teste | 1,263 | -3.32% (t -3.8) | -7.06% (t -7.3) | -8.30% (t -8.4) | -9.92% (t -9.8) | -11.70% (t -8.5) | 36% | 33.8% |

## Dias explosivos por ano

| Ano | Dias explosivos | Dias-ação | % |
|---|---|---|---|
| 2021 | 29 | 58,967 | 0.049% |
| 2022 | 663 | 951,665 | 0.070% |
| 2023 | 644 | 875,219 | 0.074% |
| 2024 | 1,007 | 878,660 | 0.115% |
| 2025 | 1,362 | 923,484 | 0.147% |
| 2026 | 1,114 | 867,566 | 0.128% |

## Leitura

- Os precursores com lift alto continuam a ter P(explosivo | sinal) baixa em termos absolutos: são raros os dias explosivos. Servem como fator de prioridade, não como certeza.
- A maior parte das subidas é causada por notícias do próprio dia; antecipá-las antes da abertura não é possível com estes dados — o que é possível é reagir depressa (8-K em 2 min, abertura).
- Média diária de +3%: nenhum resultado aqui se aproxima disso de forma sustentada; ver valores acima.

## Só empresas com histórico de 8-K (market cap atual) — 1,227 dias explosivos

| Sinal antes da abertura | % dos explosivos | % dos dias normais | Lift | P(explosivo \| sinal) |
|---|---|---|---|---|
| k8_3_02_premarket | 2.9% | 0.06% | 44.9× | 1.88% |
| k8_2_02_premarket | 38.1% | 1.52% | 25.1× | 1.06% |
| k8_3_01_premarket | 0.2% | 0.01% | 22.8× | 0.97% |
| k8_7_01_premarket | 21.0% | 1.14% | 18.5× | 0.78% |
| k8_8_01_premarket | 15.3% | 0.89% | 17.1× | 0.73% |
| k8_1_01_premarket | 7.7% | 0.48% | 16.3× | 0.69% |
| k8_1_02_premarket | 0.7% | 0.05% | 15.0× | 0.64% |
| k8_premarket | 57.9% | 4.13% | 14.0× | 0.60% |
| run_up_5d | 17.8% | 1.35% | 13.2× | 0.56% |
| k8_2_01_premarket | 0.5% | 0.04% | 11.6× | 0.49% |
| volume_spike_prev | 18.3% | 1.67% | 10.9× | 0.46% |
| crashed_52w | 15.9% | 2.05% | 7.7× | 0.33% |
| k8_3_02_30d | 9.3% | 1.37% | 6.8× | 0.29% |
| sub_5usd | 30.2% | 4.53% | 6.7× | 0.28% |
| k8_5_02_premarket | 3.4% | 0.80% | 4.3× | 0.18% |
| accumulation | 9.0% | 2.17% | 4.1× | 0.18% |
| k8_1_01_30d | 21.8% | 9.44% | 2.3× | 0.10% |
| contracts | 0.1% | 0.04% | 2.2× | 0.09% |
| d13 | 6.9% | 3.42% | 2.0× | 0.09% |
| k8_8_01_30d | 31.5% | 15.94% | 2.0× | 0.08% |
| liq_S | 43.1% | 27.03% | 1.6× | 0.07% |
| k8_30d | 87.0% | 60.92% | 1.4× | 0.06% |
| g13 | 27.2% | 20.92% | 1.3× | 0.06% |
| ins_cluster | 2.4% | 2.55% | 1.0× | 0.04% |
| pead_up | 2.1% | 2.23% | 1.0× | 0.04% |
| insiders | 5.4% | 5.84% | 0.9× | 0.04% |
| congress_buy | 1.1% | 8.11% | 0.1× | 0.01% |
