# Backtest do filtro do SPY (2026-12-02)

Simulação diária, antes/depois do filtro de mercado, conta de $100 000 (dez/2021–nov/2026).

1. Com a tarefa RadarEventos parada (ou numa cópia de `radar.duckdb`), exportar para uma pasta `<dados>`:
   `daily.parquet` (ticker, date, open, high, low, close, volume de `prices_daily` para tickers CS/ADRC + SPY).
2. `python -I bt_tf.py <dados>` — Tendência: 6 variantes de filtro.
3. `python -I bt_others.py <dados>` — Short de gaps e RSI semanal.

Resultados e conclusões: relatório "Radar — Filtro do SPY: backtest antes/depois e conclusões por estratégia".
4. `python -I bt_be.py <dados> bt_tf.py` — break-even 3/4/5/6% com e sem trailing: ganhos, perdas e ganhos perdidos por fechar cedo.
