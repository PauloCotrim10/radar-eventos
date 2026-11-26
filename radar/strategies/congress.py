"""Módulo I — trades de membros do Congresso.

Divulgados com até 45 dias de atraso: `public_time` = ReportDate (data de divulgação), nunca TransactionDate.
Compras → bull; vendas → bear com metade da força. Cluster = vários membros no mesmo sentido em 30 dias.
"""

from __future__ import annotations

from datetime import timedelta

import polars as pl

from radar.core.signal import Direction, Signal
from radar.strategies.base import StrategyModule, parse_dt, to_utc


class CongressModule(StrategyModule):
    name = "congress"
    source = "quiver"

    def __init__(self, quiver=None, params=None, ticker_meta=None) -> None:
        super().__init__(params, ticker_meta)
        self.quiver = quiver
        self.window_days = int(self.params.get("cluster_window_days", 30))

    def fetch(self) -> pl.DataFrame:
        return self.quiver.congress()

    def history(self, start, end) -> pl.DataFrame:
        df = self.quiver.congress_bulk()
        if "Filed" in df.columns and "ReportDate" not in df.columns:
            df = df.rename({"Filed": "ReportDate"})
        if "Traded" in df.columns and "TransactionDate" not in df.columns:
            df = df.rename({"Traded": "TransactionDate"})
        return df

    def detect(self, raw: pl.DataFrame) -> pl.DataFrame:
        if raw.is_empty():
            return pl.DataFrame()
        df = parse_dt(parse_dt(raw, "ReportDate", "public_time"), "TransactionDate", "event_time")
        if "TickerType" in df.columns:
            df = df.filter(pl.col("TickerType").is_null() | pl.col("TickerType").is_in(["ST", "Stock"]))
        df = (df.with_columns(
                pl.col("Ticker").str.to_uppercase().alias("ticker"),
                pl.when(pl.col("Transaction").str.contains("(?i)purchase")).then(pl.lit("bull"))
                  .when(pl.col("Transaction").str.contains("(?i)sale")).then(pl.lit("bear"))
                  .otherwise(None).alias("dir"),
                pl.col("Amount").cast(pl.Float64, strict=False).alias("amount"))
              .filter(pl.col("dir").is_not_null() & pl.col("ticker").is_not_null() & pl.col("public_time").is_not_null())
              .unique(subset=["ticker", "Representative", "event_time", "dir", "amount"]))
        df = df.with_columns(pl.col("public_time").dt.date().alias("pub_day"))
        events = []
        for (ticker, d), g in df.group_by(["ticker", "dir"]):
            for day in g["pub_day"].unique().sort():
                known = g.filter(pl.col("pub_day") <= day)
                win = known.filter(pl.col("pub_day") >= day - timedelta(days=self.window_days))
                today = known.filter(pl.col("pub_day") == day)
                events.append({
                    "ticker": ticker, "dir": d, "pub_day": day,
                    "public_time": today["public_time"].max(), "event_time": today["event_time"].min(),
                    "n_members": win["Representative"].n_unique(),
                    "amount": float(win["amount"].fill_null(0).sum()),
                    "members": sorted(set(win["Representative"].to_list()))[:5],
                })
        return pl.DataFrame(events) if events else pl.DataFrame()

    def to_signals(self, events: pl.DataFrame) -> list[Signal]:
        out = []
        for ev in events.iter_rows(named=True):
            s = 25 + 15 * min(3, ev["n_members"] - 1)
            a = ev["amount"]
            s += 15 if a >= 500_000 else 10 if a >= 100_000 else 5 if a >= 15_000 else 0
            if ev["dir"] == "bear":
                s *= 0.5
            out.append(Signal(
                ticker=ev["ticker"], strategy=self.name,
                event_type="congress_cluster" if ev["n_members"] >= 2 else "congress_trade",
                direction=Direction(ev["dir"]), strength=min(100.0, s),
                confidence=min(0.7, 0.35 + 0.1 * (ev["n_members"] - 1)), expected_horizon=20,
                event_time=to_utc(ev["event_time"] or ev["public_time"]), public_time=to_utc(ev["public_time"]),
                source="quiver:congress",
                evidence=[f"https://www.quiverquant.com/congresstrading/stock/{ev['ticker']}"],
                meta={"n_members": ev["n_members"], "amount_min": round(a), "members": ev["members"],
                      "dedup_key": f"{ev['dir']}:{ev['pub_day']}"},
            ))
        return out
