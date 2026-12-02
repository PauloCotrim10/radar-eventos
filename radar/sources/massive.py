"""Massive (ex-Polygon.io) — plano Stocks Starter.

Limites medidos no smoke test (2026-11-26): ~5 anos de histórico diário, sem trades/quotes (403),
sem 429 em rajadas. Usamos "grouped daily" (todo o mercado num pedido por dia) para preços.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

import httpx
import polars as pl

from radar.sources.base import HttpSource

DAY = 86400


class MassiveSource(HttpSource):
    name = "massive"

    def __init__(self, api_key: str, base_url: str = "https://api.massive.com", per_minute: float = 300,
                 cache_dir: Path | None = None, client: httpx.Client | None = None) -> None:
        super().__init__(base_url, {"Authorization": f"Bearer {api_key}"}, per_minute, cache_dir, client=client)

    def iter_tickers(self, active: bool, market: str = "stocks") -> Iterator[dict]:
        params: dict | None = {"market": market, "active": str(active).lower(), "limit": 1000, "order": "asc",
                               "sort": "ticker"}
        url = "/v3/reference/tickers"
        while url:
            data = self.get_json(url, params, ttl=DAY)
            yield from data.get("results", [])
            url, params = data.get("next_url"), None

    def ticker_details(self, ticker: str) -> dict:
        return self.get_json(f"/v3/reference/tickers/{ticker}", ttl=7 * DAY).get("results", {})

    def grouped_daily(self, day: date) -> pl.DataFrame:
        """Barras diárias de todas as ações dos EUA para um dia (ajustadas a splits)."""
        # dias passados não mudam → cache sem expiração; os 3 dias mais recentes expiram em 1h (um pedido feito antes
        # de a Massive publicar o dia não fica em cache vazio para sempre — 2026-12-02)
        ttl = None if day < date.today() - timedelta(days=3) else 3600
        data = self.get_json(f"/v2/aggs/grouped/locale/us/market/stocks/{day.isoformat()}",
                             {"adjusted": "true"}, ttl=ttl)
        rows = data.get("results") or []
        if not rows:
            return pl.DataFrame()
        df = pl.DataFrame(rows)
        rename = {"T": "ticker", "o": "open", "h": "high", "l": "low", "c": "close", "v": "volume",
                  "vw": "vwap", "n": "transactions"}
        for col in rename:
            if col not in df.columns:
                df = df.with_columns(pl.lit(None).alias(col))
        return (df.select(list(rename)).rename(rename)
                .with_columns(pl.lit(day).alias("date"),
                              pl.col("transactions").cast(pl.Int64, strict=False),
                              *(pl.col(c).cast(pl.Float64, strict=False)
                                for c in ("open", "high", "low", "close", "volume", "vwap")))
                .select(["ticker", "date", "open", "high", "low", "close", "volume", "vwap", "transactions"]))

    def daily_bars(self, ticker: str, start: date, end: date) -> pl.DataFrame:
        data = self.get_json(f"/v2/aggs/ticker/{ticker}/range/1/day/{start}/{end}",
                             {"adjusted": "true", "sort": "asc", "limit": 50000},
                             ttl=None if end < date.today() else 3600)
        rows = data.get("results") or []
        if not rows:
            return pl.DataFrame()
        return pl.DataFrame([{
            "ticker": ticker, "date": datetime.fromtimestamp(r["t"] / 1000, tz=timezone.utc).date(),
            "open": r.get("o"), "high": r.get("h"), "low": r.get("l"), "close": r.get("c"),
            "volume": r.get("v"), "vwap": r.get("vw"), "transactions": r.get("n"),
        } for r in rows])
