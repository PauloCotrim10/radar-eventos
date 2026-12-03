# Runbook — trading da fase 0b (eToro DEMO)

Só paper trading. A passagem à conta real **não existe no código**: exige a aprovação escrita do utilizador,
capital reduzido e uma alteração deliberada (chaves Real e caminhos `/real/` no cliente da eToro).

## O que corre sozinho (tarefa agendada `RadarEventos`)

| Quando (NY) | Job | O quê |
|---|---|---|
| 9:35 e 10:17 … 15:17 | `div:check_*` | Divergência RSI 1h: entra se o SPY estiver em ALTA (R1) e um fundo acabou de confirmar |
| :02 e :32, 9–15 h | `div:manage` | Reconcilia ordens; fecha no alvo 3R ou ao fim de 30 sessões (o stop está na eToro) |
| 9:40 | `mom:rebalance` | Momentum top 20: R2 ALTA → (re)abre de 21 em 21 sessões; LATERAL mantém; BAIXA fecha tudo |
| :27, 10–16 h | `mom:reconcile` | Reconcilia as ordens do momentum |
| a cada 15 min | `risk:step` | Regista o capital e avalia os disjuntores e o kill switch |
| domingo 18:20 (Lisboa) | `demo:report` | Relatório demo vs backtest no Telegram + `<dados>/reports/` |

Estratégias ainda ativas além destas: RSI semanal, Consolidação + ORB (só long) e Tendência 24/7.
Pausadas: Tendência em ações (`trend_follow.stocks: false`), Short de gaps (`paper_trading.short_fade.enabled: false`).
Shorts desligados em tudo o que passa pelo filtro de mercado (`market_regime.allow_shorts: false`). Cripto fora.

## Parâmetros (um só ficheiro: `config.yaml`)
`divergence_rsi`, `momentum_stocks`, `risk_guard`, `market_regime`, `positions_review` (`exempt`), `trend_follow`.
Depois de mudar o `config.yaml`: reiniciar a tarefa (abaixo).

## Disjuntores (`risk_guard`)
- Drawdown ≥ 10% desde o máximo (desde `start`) → sem entradas novas; retoma abaixo de 5%.
- Drawdown ≥ 15% → fecha as posições em perda até metade da margem (uma vez) e continua parado.
- Perda ≥ 3% no dia / ≥ 6% na semana → sem entradas até ao dia / semana seguinte.
- Cada mudança de estado chega ao Telegram. Stops, alvos e reconciliações continuam sempre.

## Kill switch (funciona com a tarefa a correr)
```powershell
python -m radar killswitch on                # sem entradas novas, de imediato
python -m radar killswitch on --close-all    # e fecha todas as posições da DEMO no próximo passo (≤ 15 min)
python -m radar killswitch status
python -m radar killswitch off
```
(Correr na pasta `_RadarEventos` com o venv `%USERPROFILE%\.venvs\radar-eventos` ativo.)

## Operação
- Reiniciar: `Stop-ScheduledTask RadarEventos; Start-ScheduledTask RadarEventos`.
- Logs: `<dados>\logs\radar.log` (procurar `div_`, `mom_`, `risk_`). Erros dos passos de trading → Telegram (1 aviso / 6 h por job).
- Diagnóstico por ticker: tabela `strategy_checks` (estratégias `divergencia`, `momentum`, `RISCO`).
- Relatório à mão (com a tarefa parada, por causa do bloqueio da base): `python -m radar demo-report [--send]`.

## Portão para a conta real
1. ≥ 4–8 semanas e ≥ 30 trades fechados nas famílias da fase 0b (o relatório de domingo diz quando chega).
2. Relatório final demo vs backtest: acerto, R médio, retorno e queda máxima contra as referências do backtest.
3. Aprovação ESCRITA do utilizador, com capital reduzido. Até lá: só DEMO.
