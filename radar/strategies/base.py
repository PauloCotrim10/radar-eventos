"""Interface comum dos módulos de estratégia."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date, datetime, timezone
from typing import Any

import polars as pl

from radar.core.signal import Signal


class StrategyModule(ABC):
    """Cada módulo é independente: pode ser ligado, desligado e avaliado sozinho.

    fetch()      → dados brutos da(s) fonte(s) (polars DataFrame)
    detect(raw)  → eventos detetados (DataFrame, uma linha por evento) — função pura, testável
    to_signals() → objetos Signal
    history()    → dados brutos históricos para backtest (mesmo formato de fetch)
    """

    name: str = "base"
    source: str = ""

    def __init__(self, params: dict[str, Any] | None = None, ticker_meta: dict[str, dict] | None = None) -> None:
        self.params = params or {}
        self.ticker_meta = ticker_meta or {}

    @abstractmethod
    def fetch(self) -> pl.DataFrame: ...

    @abstractmethod
    def detect(self, raw: pl.DataFrame) -> pl.DataFrame: ...

    @abstractmethod
    def to_signals(self, events: pl.DataFrame) -> list[Signal]: ...

    def history(self, start: date, end: date) -> pl.DataFrame:
        raise NotImplementedError(f"{self.name}: histórico ainda não implementado")

    def run(self) -> list[Signal]:
        return self.to_signals(self.detect(self.fetch()))

    def run_on(self, raw: pl.DataFrame) -> list[Signal]:
        return self.to_signals(self.detect(raw))

    # utilidades
    def meta(self, ticker: str) -> dict:
        return self.ticker_meta.get(ticker.upper(), {})

    def is_small_mid(self, ticker: str) -> bool:
        return self.meta(ticker).get("cap_bucket") in ("micro", "small", "mid")


def to_utc(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=timezone.utc)


def parse_dt(df: pl.DataFrame, col: str, out: str | None = None) -> pl.DataFrame:
    """Converte uma coluna de texto ISO (com ou sem hora) para Datetime UTC."""
    if col not in df.columns:
        return df.with_columns(pl.lit(None, dtype=pl.Datetime("us", "UTC")).alias(out or col))
    c = pl.col(col)
    if df.schema[col] == pl.Utf8:
        c = c.str.slice(0, 19).str.to_datetime(strict=False)
    return df.with_columns(c.cast(pl.Datetime("us")).dt.replace_time_zone("UTC").alias(out or col))
