"""Módulo B — compras de insiders em cluster (Form 4).

Conta só compras em mercado aberto: TransactionCode "P" com AcquiredDisposedCode "A". Os restantes códigos
(A = prémio, M = exercício de opções, F = imposto, S = venda, G = doação, ...) são ignorados.

Sem look-ahead: para cada dia em que um Form 4 de compra fica público (`fileDate`), o cluster é calculado
só com as compras já entregues até esse dia. `public_time` = hora de entrega do Form 4.
"""

from __future__ import annotations

import re
from datetime import timedelta

import polars as pl

from radar.core.signal import Direction, Signal
from radar.strategies.base import StrategyModule, parse_dt, to_utc

CEO_CFO = re.compile(r"\b(CEO|CFO|CHIEF EXECUTIVE|CHIEF FINANCIAL|PRESIDENT|CHAIRMAN)\b", re.I)


class InsidersModule(StrategyModule):
    name = "insiders"
    source = "quiver"

    def __init__(self, quiver=None, params=None, ticker_meta=None, price_lookup=None, extra_loader=None) -> None:
        super().__init__(params, ticker_meta)
        self.quiver = quiver
        self.price_lookup = price_lookup  # callable(ticker, date) -> retorno 60d antes, para o bónus de "dip"
        self.extra_loader = extra_loader  # callable() -> linhas no formato Quiver vindas da SEC (tempo quase real)
        p = self.params
        self.window_days = int(p.get("cluster_window_days", 30))
        self.min_value_single = float(p.get("min_value_single", 50_000))
        self.lookback_days = int(p.get("live_lookback_days", 3))

    def fetch(self) -> pl.DataFrame:
        """Quiver (completo, ~15 min de atraso) + Form 4 lidos diretamente da SEC (minutos)."""
        frames = [f for f in (self.quiver.insiders() if self.quiver else pl.DataFrame(),
                              self.extra_loader() if self.extra_loader else pl.DataFrame()) if not f.is_empty()]
        if not frames:
            return pl.DataFrame()
        return pl.concat(frames, how="diagonal_relaxed") if len(frames) > 1 else frames[0]

    def purchases(self, raw: pl.DataFrame) -> pl.DataFrame:
        if raw.is_empty():
            return raw
        df = parse_dt(parse_dt(raw, "Date", "tx_time"), "fileDate", "file_time")
        if "is10b5One" in df.columns:  # compras dentro de um plano 10b5-1 não são decisão discricionária
            df = df.filter(~pl.col("is10b5One").fill_null(False))
        df = df.filter((pl.col("TransactionCode") == "P") & (pl.col("AcquiredDisposedCode") == "A")
                       & pl.col("Ticker").is_not_null() & pl.col("file_time").is_not_null())
        if "officerTitle" not in df.columns:
            df = df.with_columns(pl.lit(None, dtype=pl.Utf8).alias("officerTitle"))
        return (df.with_columns((pl.col("Shares").cast(pl.Float64) * pl.col("PricePerShare").cast(pl.Float64))
                                .alias("value"),
                                pl.col("officerTitle").fill_null("").str.contains(CEO_CFO.pattern)
                                .alias("is_ceo_cfo"),
                                pl.col("Ticker").str.to_uppercase().alias("ticker"))
                  .filter(pl.col("value") > 0)
                  .with_columns(pl.col("Name").str.to_uppercase().str.replace_all(r"[^A-Z ]", "")
                                .str.replace_all(r"\s+", " ").str.strip_chars().alias("_name_key"),
                                pl.col("Shares").cast(pl.Float64).round(2).alias("_shares_key"),
                                pl.col("PricePerShare").cast(pl.Float64).round(4).alias("_price_key"))
                  .sort("file_time")  # a mesma compra vinda da SEC e da Quiver: fica a 1.ª entrega
                  .unique(subset=["ticker", "_name_key", "tx_time", "_shares_key", "_price_key"], keep="first",
                          maintain_order=True)
                  .drop("_name_key", "_shares_key", "_price_key"))

    def detect(self, raw: pl.DataFrame) -> pl.DataFrame:
        buys = self.purchases(raw)
        if buys.is_empty():
            return pl.DataFrame()
        buys = buys.with_columns(pl.col("file_time").dt.date().alias("file_day"))
        events = []
        for (ticker,), g in buys.group_by(["ticker"]):
            g = g.sort("file_time")
            for day in g["file_day"].unique().sort():
                filed = g.filter(pl.col("file_day") <= day)
                win = filed.filter(pl.col("tx_time").dt.date() >= day - timedelta(days=self.window_days))
                today = filed.filter(pl.col("file_day") == day)
                if win.is_empty() or today.is_empty():
                    continue
                n_insiders = win["Name"].n_unique()
                total = float(win["value"].sum())
                if n_insiders < 2 and total < self.min_value_single:
                    continue
                events.append({
                    "ticker": ticker, "file_day": day,
                    "public_time": today["file_time"].max(), "event_time": today["tx_time"].min(),
                    "n_insiders": n_insiders, "total_value": total,
                    "ceo_cfo": bool(win["is_ceo_cfo"].any()),
                    "insiders": sorted(set(win["Name"].to_list()))[:6],
                    "titles": sorted({t for t in win["officerTitle"].to_list() if t})[:4],
                    "avg_price": float((win["value"].sum() / win["Shares"].cast(pl.Float64).sum())),
                })
        return pl.DataFrame(events) if events else pl.DataFrame()

    def strength(self, ev: dict) -> tuple[float, float, str]:
        s = 30.0
        s += 15 * min(3, ev["n_insiders"] - 1)
        if ev["ceo_cfo"]:
            s += 15
        v = ev["total_value"]
        s += 15 if v >= 1_000_000 else 10 if v >= 500_000 else 5 if v >= 100_000 else 0
        if self.meta(ev["ticker"]).get("cap_bucket") in ("micro", "small"):
            s += 10
        dip = None
        if self.price_lookup:
            dip = self.price_lookup(ev["ticker"], ev["file_day"])
            if dip is not None and dip <= -0.20:
                s += 10
        conf = min(0.9, 0.55 + 0.1 * min(3, ev["n_insiders"] - 1) + (0.05 if ev["ceo_cfo"] else 0))
        event_type = "insider_cluster" if ev["n_insiders"] >= 2 else "insider_buy"
        ev["_dip"] = dip  # retorno 60d antes da entrega (vai para o meta; usado no afinamento)
        return min(100.0, s), conf, event_type

    def to_signals(self, events: pl.DataFrame) -> list[Signal]:
        out = []
        for ev in events.iter_rows(named=True):
            strength, conf, event_type = self.strength(ev)
            t = ev["ticker"]
            out.append(Signal(
                ticker=t, strategy=self.name, event_type=event_type, direction=Direction.BULL,
                strength=strength, confidence=conf, expected_horizon=60,
                event_time=to_utc(ev["event_time"]), public_time=to_utc(ev["public_time"]),
                source="quiver:insiders",
                evidence=[f"https://www.secform4.com/insider-trading/{t}.htm",
                          f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&type=4&company={t}"],
                meta={"n_insiders": ev["n_insiders"], "total_value": round(ev["total_value"]),
                      "ceo_cfo": ev["ceo_cfo"], "insiders": ev["insiders"], "titles": ev["titles"],
                      "avg_price": round(ev["avg_price"], 4),
                      "dip_60d": None if ev.get("_dip") is None else round(ev["_dip"], 4),
                      "dedup_key": str(ev["file_day"])},
            ))
        return out

    def recent(self, signals: list[Signal], now=None) -> list[Signal]:
        from datetime import datetime, timezone
        now = now or datetime.now(timezone.utc)
        return [s for s in signals if (now - s.public_time).days <= self.lookback_days]
