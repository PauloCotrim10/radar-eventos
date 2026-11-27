"""Ranking dos tickers com maior acumulação (módulo J, sub-sinal volume_accumulation).

Uso: python scripts/accumulation_ranking.py [--n 25] [--window 20]
Lê preços e universo da DuckDB (parar a tarefa agendada antes).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radar.core.config import settings  # noqa: E402
from radar.core.logging import setup_logging  # noqa: E402
from radar.core.store import Store  # noqa: E402
from radar.core.universe import ticker_meta  # noqa: E402
from radar.strategies.money_flow import accumulation_ranking, prices_loader_from_store  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=25)
    ap.add_argument("--window", type=int, default=20)
    a = ap.parse_args()
    s = settings()
    setup_logging(s.secrets.all_values())
    store = Store(s.db_path)
    rank = accumulation_ranking(prices_loader_from_store(store)(a.window * 3), ticker_meta(store), a.window)
    store.close()
    cols = [pl.col("ticker"), pl.col("cap_bucket").alias("cap"), pl.col("acc_score").alias("score"),
            pl.col("cmf").round(3), pl.col("obv_slope").round(2).alias("obv"),
            pl.col("acc_days").alias("acc"), pl.col("dist_days").alias("dist"),
            (pl.col("ret_window") * 100).round(1).alias("ret20%"), pl.col("vol_x").round(2).alias("vol_hoje"),
            (pl.col("dollar_volume") / 1e6).round(0).alias("adv_M$"), pl.col("sector")]
    pl.Config.set_tbl_rows(100); pl.Config.set_tbl_width_chars(220); pl.Config.set_tbl_hide_dataframe_shape(True)
    print(f"Universo negociável: {rank.height} tickers · janela {a.window} sessões · até {rank['date'].max()}")
    print(f"\n== TOP {a.n} ACUMULAÇÃO (todos) ==")
    print(rank.head(a.n).select(cols))
    print(f"\n== TOP {a.n} ACUMULAÇÃO (small + mid + micro) ==")
    print(rank.filter(pl.col("cap_bucket").is_in(["micro", "small", "mid"])).head(a.n).select(cols))
    print("\n== TOP 10 DISTRIBUIÇÃO ==")
    print(rank.tail(10).reverse().select(cols))


if __name__ == "__main__":
    main()
