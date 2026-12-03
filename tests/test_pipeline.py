"""Separador "na calha" da fase 0b — convicção 0–100 (radar/trading/pipeline.py)."""

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl

from radar.core.store import Store
from radar.trading import pipeline as pp

NY = ZoneInfo("America/New_York")


def _bars(lows, closes=None):
    t0 = datetime(2026, 11, 2, 9, 0, tzinfo=NY)
    ts = [t0 + timedelta(hours=i) for i in range(len(lows))]
    closes = closes if closes is not None else [x + 0.5 for x in lows]
    return pl.DataFrame({"ts": ts, "low": [float(x) for x in lows], "close": [float(x) for x in closes]})


def test_div_score_bounds_and_compass():
    rng = np.random.default_rng(1)
    lows = list(100 + np.cumsum(rng.normal(0, 0.4, 80)))
    a = pp.div_score(_bars(lows), "ALTA")
    b = pp.div_score(_bars(lows), "BAIXA")
    assert 0 <= a["conviction"] <= 100 and 0 <= b["conviction"] <= 100
    assert a["c_compass"] == 10 and b["c_compass"] == 0
    assert a["conviction"] - b["conviction"] == 10 or a["conviction"] == 100


def test_div_score_falling_market_scores_higher_than_rising():
    down = [100 - 0.3 * i for i in range(80)]
    up = [100 + 0.3 * i for i in range(80)]
    assert pp.div_score(_bars(down), "ALTA")["conviction"] > pp.div_score(_bars(up), "ALTA")["conviction"]


def test_div_score_too_few_bars():
    assert pp.div_score(_bars([100] * 10), "ALTA") is None


def test_mom_scores_rank_and_compass():
    ranked = pl.DataFrame({"ticker": ["A", "B", "C"], "mom": [0.9, 0.5, 0.1], "close": [50.0, 40.0, 30.0],
                           "c_skip": [45.0, 42.0, 30.0], "adv20": [1e8] * 3})
    mas = pl.DataFrame({"ticker": ["A", "B", "C"], "ma50": [40.0, 45.0, 20.0], "ma200": [30.0, 50.0, 25.0]})
    s = pp.mom_scores(ranked, mas, "ALTA")
    a = s.filter(pl.col("ticker") == "A").row(0, named=True)
    assert a["rank"] == 1 and a["c_rank"] == 50 and a["c_trend"] == 20 and a["c_month"] == 10 and a["c_compass"] == 20
    assert a["conviction"] == 100
    b = s.filter(pl.col("ticker") == "B").row(0, named=True)
    assert b["c_trend"] == 0 and b["c_month"] == 5          # −4,8% no mês → metade
    assert pp.mom_scores(ranked, mas, "BAIXA")["c_compass"].max() == 0
    assert s["conviction"].max() <= 100 and s["conviction"].min() >= 0


def test_refresh_writes_tables():
    st = Store(":memory:")
    rng = np.random.default_rng(2)
    lows = list(100 + np.cumsum(rng.normal(0, 0.4, 120)))
    t0 = datetime(2026, 11, 2, 9, 0, tzinfo=NY)
    h = pl.DataFrame({"ts": [t0 + timedelta(hours=i % 7, days=i // 7) for i in range(120)],
                      "low": lows, "close": [x + 0.3 for x in lows]})
    spy = [400 + i * 0.5 for i in range(260)]
    now = datetime(2026, 12, 1, 20, 0, tzinfo=timezone.utc)
    res = pp.refresh(st, lambda t: h, spy, date(2026, 12, 1), now=now, universe=["GLD", "SLV"])
    assert res["r1"] == "ALTA" and res["r2"] == "ALTA" and res["div"] == 2
    d = st.query("SELECT * FROM pipe_div")
    assert d.height == 2 and d["conviction"].is_between(0, 100).all()
    assert st.query("SELECT * FROM pipe_compass").height == 2
