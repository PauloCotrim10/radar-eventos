"""Camada de tendência (swing): ALTA / BAIXA / LATERAL e regra 'a favor da tendência'."""

from __future__ import annotations

import random
from datetime import date, timedelta

import polars as pl

from radar.technical import trend as tr


def _daily(t, drift, n=320, seed=1):
    rng, c, rows, d = random.Random(seed), 100.0, [], date(2025, 1, 2)
    for _ in range(n):
        while d.weekday() >= 5:
            d += timedelta(days=1)
        c *= 1 + drift + rng.gauss(0, 0.01)
        rows.append({"ticker": t, "date": d, "open": c, "high": c * 1.005, "low": c * 0.995, "close": c, "volume": 1e6})
        d += timedelta(days=1)
    return rows


def test_trend_labels_and_rule():
    df = pl.DataFrame(_daily("UP", 0.004) + _daily("DN", -0.004) + _daily("FLAT", 0.0, seed=7))
    t = dict(zip(*tr.latest(df).select("ticker", "trend")))
    assert t["UP"] == "ALTA" and t["DN"] == "BAIXA"
    assert tr.allows("ALTA", "long") and not tr.allows("ALTA", "short")
    assert tr.allows("BAIXA", "short") and not tr.allows("BAIXA", "long")
    assert tr.allows("LATERAL", "long") and tr.allows("LATERAL", "short") and tr.allows(None, "short")
