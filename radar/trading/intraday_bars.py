"""Barras de 5 minutos de uma sessão (Massive), em hora de Nova Iorque — usadas pelo ORB ao vivo."""

from __future__ import annotations

from datetime import date

import polars as pl


def bars5(massive, ticker: str, session: date) -> pl.DataFrame:
    js = massive.get_json(f"/v2/aggs/ticker/{ticker}/range/5/minute/{session}/{session}",
                          {"limit": 50000, "adjusted": "true", "sort": "asc"}, ttl=0) or {}
    rows = js.get("results") or []
    if not rows:
        return pl.DataFrame(schema={"ts": pl.Datetime("ms", "America/New_York"), "high": pl.Float64, "low": pl.Float64})
    return pl.DataFrame(rows).select(
        ts=pl.from_epoch(pl.col("t"), time_unit="ms").dt.replace_time_zone("UTC").dt.convert_time_zone("America/New_York"),
        high=pl.col("h").cast(pl.Float64), low=pl.col("l").cast(pl.Float64))
