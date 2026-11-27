"""Backtest (Dia 3): event study por estratégia sobre o histórico da Quiver, SEC e Massive.

Corre sobre um snapshot em parquet da base (preços + tickers), para não ter de parar o radar 24/7:
  python -m radar.backtest snapshot      (com a tarefa parada: exporta prices_daily e tickers)
  python -m radar.backtest run           (descarrega o histórico de sinais, calcula, escreve o relatório)
"""
