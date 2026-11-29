"""Camada de TENDÊNCIA para posições de swing ("trend is your friend" — princípio do utilizador, 2026-11-29).

Tendência diária de cada ação a partir do detetor de estado por escala (radar/technical/state.py), no fecho:
- ALTA:    estado longo (200 sessões) UP, ou estado médio (60) UP sem o longo em DOWN;
- BAIXA:   estado longo DOWN, ou estado médio DOWN sem o longo em UP;
- LATERAL: o resto (consolidação / transição).
`scale` = a escala que decide (longa "l" ou média "m").

Uso: a consolidação + ORB só aceita o rompimento A FAVOR da tendência (LATERAL aceita os dois sentidos); o rank
global soma ±10 pela tendência; o dashboard mostra-a. Pré-registado — os limiares são os do detetor de estado.
"""

from __future__ import annotations

import polars as pl

from radar.technical.state import add_state

TREND_SCHEMA = {"ticker": pl.Utf8, "date": pl.Date, "trend": pl.Utf8, "scale": pl.Utf8,
                "state_m": pl.Utf8, "state_l": pl.Utf8, "z_m": pl.Float64, "z_l": pl.Float64}


def label(f: pl.DataFrame) -> pl.DataFrame:
    """f com state_m / state_l (add_state) → colunas trend e scale."""
    up = (pl.col("state_l") == "UP") | ((pl.col("state_m") == "UP") & (pl.col("state_l").fill_null("NA") != "DOWN"))
    dn = (pl.col("state_l") == "DOWN") | ((pl.col("state_m") == "DOWN") & (pl.col("state_l").fill_null("NA") != "UP"))
    return f.with_columns(
        trend=pl.when(up).then(pl.lit("ALTA")).when(dn).then(pl.lit("BAIXA")).otherwise(pl.lit("LATERAL")),
        scale=pl.when(pl.col("state_l").is_in(["UP", "DOWN"])).then(pl.lit("l"))
        .when(pl.col("state_m").is_in(["UP", "DOWN"])).then(pl.lit("m")).otherwise(pl.lit(None, pl.Utf8)))


def latest(daily: pl.DataFrame) -> pl.DataFrame:
    """Tendência no último fecho de cada ticker. daily: ticker, date, open, high, low, close, volume (≥ ~260 sessões)."""
    f = label(add_state(daily))
    last = f.sort("date").group_by("ticker").last()
    return last.select(list(TREND_SCHEMA)).cast({k: v for k, v in TREND_SCHEMA.items() if k in ("z_m", "z_l")})


def allows(trend: str | None, direction: str) -> bool:
    """A favor da tendência: long não entra em BAIXA; short não entra em ALTA; LATERAL/desconhecida aceita os dois."""
    if trend == "BAIXA" and direction == "long":
        return False
    if trend == "ALTA" and direction == "short":
        return False
    return True
