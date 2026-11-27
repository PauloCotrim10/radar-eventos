"""Finnhub (plano gratuito, 60 pedidos/min): calendário de resultados com EPS/receita reais vs estimados e
métricas básicas (receita por ação TTM → receita anual para a materialidade dos contratos).

A chave vai no cabeçalho X-Finnhub-Token (nunca no URL).
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import httpx
import polars as pl

from radar.sources.base import HttpSource

CAL_SCHEMA = {"symbol": pl.Utf8, "date": pl.Utf8, "hour": pl.Utf8, "epsActual": pl.Float64,
              "epsEstimate": pl.Float64, "revenueActual": pl.Float64, "revenueEstimate": pl.Float64,
              "quarter": pl.Int64, "year": pl.Int64}


class FinnhubSource(HttpSource):
    name = "finnhub"

    def __init__(self, api_key: str, per_minute: float = 50, cache_dir: Path | None = None,
                 client: httpx.Client | None = None) -> None:
        super().__init__("https://finnhub.io/api/v1", {"X-Finnhub-Token": api_key, "Accept": "application/json"},
                         per_minute, cache_dir, client=client)

    def earnings_calendar(self, start: date, end: date) -> pl.DataFrame:
        data = self.get_json("/calendar/earnings", {"from": start.isoformat(), "to": end.isoformat()}, ttl=0)
        rows = (data or {}).get("earningsCalendar") or []
        if not rows:
            return pl.DataFrame(schema=CAL_SCHEMA)
        return pl.DataFrame(rows, infer_schema_length=None).select(
            [pl.col(c).cast(t, strict=False) if c in rows[0] else pl.lit(None, t).alias(c) for c, t in CAL_SCHEMA.items()])

    def annual_revenue(self, symbol: str) -> float | None:
        """Receita TTM ≈ receita por ação TTM × ações em circulação (profile2, em milhões). Cache de 30 dias."""
        m = (self.get_json("/stock/metric", {"symbol": symbol, "metric": "all"}, ttl=30 * 86400) or {}).get("metric") or {}
        rps = m.get("revenuePerShareTTM")
        shares = (self.get_json("/stock/profile2", {"symbol": symbol}, ttl=30 * 86400) or {}).get("shareOutstanding")
        if rps and shares:
            return float(rps) * float(shares) * 1e6
        return None
