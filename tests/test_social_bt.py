"""Dia 6 — o detetor vetorizado do backtest social tem de concordar com o detetor do radar."""

from __future__ import annotations

import random
from datetime import date, timedelta

import polars as pl

from radar.backtest.social_bt import clean_name, cooldown, detect_daily, fill_days, first_word
from radar.strategies.social import exponential_growth


def _series(seed: int, n: int = 90) -> list[float]:
    rng = random.Random(seed)
    v = [1000 * (1 + rng.uniform(-0.2, 0.2)) for _ in range(n)]
    start = rng.randrange(40, n - 8)
    for k in range(8):  # surto exponencial em alguns dias
        if start + k < n:
            v[start + k] *= 1.6 ** (k + 1)
    return v


def test_vectorized_detector_matches_live_detector():
    d0 = date(2024, 1, 1)
    rows, expected = [], set()
    for a in range(12):
        vals = _series(a)
        for i, x in enumerate(vals):
            rows.append({"article": f"A{a}", "day": d0 + timedelta(days=i), "views": x})
        for t in range(35, len(vals)):  # o detetor do radar sobre os dias até t (inclusive)
            if exponential_growth(vals[: t + 1], min_volume=500)["triggered"]:
                expected.add((f"A{a}", d0 + timedelta(days=t)))
    got = detect_daily(pl.DataFrame(rows))
    got_set = set(zip(got["article"], got["day"]))
    assert expected and got_set == expected


def test_helpers():
    assert clean_name("Cathay General Bancorp, Inc.") == "Cathay General"
    assert first_word("The Coca-Cola Company") == "coca-cola"
    v = pl.DataFrame({"article": ["A", "A"], "day": [date(2024, 1, 1), date(2024, 1, 4)], "views": [5.0, 7.0]})
    assert fill_days(v).sort("day")["views"].to_list() == [5.0, 0.0, 0.0, 7.0]
    ev = pl.DataFrame({"ticker": ["X", "X", "X", "Y"],
                       "day": [date(2024, 1, 1), date(2024, 1, 10), date(2024, 2, 15), date(2024, 1, 2)]})
    assert cooldown(ev, 30).height == 3  # X: 1/1 e 15/2 (o de 10/1 é o mesmo surto); Y: 2/1
