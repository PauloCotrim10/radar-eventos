# Backtest social — crescimento exponencial das visualizações da Wikipedia (2026-11-27)

Dicionário: 2,382 de 3,314 empresas com artigo encontrado + 25 marcas. Visualizações: 2,327 artigos, 8,090,383 dias-artigo. Disparos do detetor: 3,558; eventos (1 por empresa a cada 30 dias, desde 2022): **1,827**.

Detetor igual ao do radar (sem afinar). Sinal = compra no fecho do dia a seguir ao último dia contado. Retornos líquidos de custos; "vs aleatório" = diferença para uma ação ao acaso da mesma liquidez no mesmo dia.

| Período | n | 1 sessão vs aleat. (t) | 5 | 20 | 60 | 20 vs SPY | 20 coberto |
|---|---|---|---|---|---|---|---|
| treino ≤ 2024 | 770 | +0.10% (0.6) | +0.95% (2.5) | +2.41% (2.4) | +4.26% (3.2) | +0.89% | +1.03% |
| teste 2025+ | 647 | -0.23% (-1.2) | -0.62% (-1.5) | +0.81% (0.9) | -0.78% (-0.5) | +0.61% | +0.68% |
| total | 1,417 | -0.05% (-0.4) | +0.24% (0.8) | +1.70% (2.5) | +2.15% (2.1) | +0.77% | +0.88% |

Por liquidez (20 sessões): L n=915 vs aleat. +1.61%, vs SPY +0.79%; M n=298 vs aleat. +0.41%, vs SPY +0.49%; S n=204 vs aleat. +3.93%, vs SPY +1.08%

Leitura: um pico de atenção na Wikipedia muitas vezes É a notícia (resultados, escândalos, aquisições), por isso a direção do efeito não é óbvia; este teste só mede a hipótese 'bull' do módulo social.
