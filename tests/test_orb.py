"""TA001 ORB_5M: faixa de abertura, RVOL sazonal, entrada na barra seguinte, stop/alvo/fecho, carteira intradiária."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

import polars as pl
import pytest

from radar.technical import intraday as iv
from radar.technical.policy import load


def _day(d: date, orh=101.0, orl=99.0, or_vol=1000.0, path=None):
    """Sessão de 78 barras de 5 min. path: lista de (high, low, close) a partir da 2.ª barra (9:35)."""
    rows, t0 = [], datetime(d.year, d.month, d.day, 9, 30)
    rows.append({"ts": t0, "open": 100.0, "high": orh, "low": orl, "close": 100.0, "volume": or_vol})
    path, prev = path or [], 100.0
    for i in range(1, 78):
        h, lo, c = path[i - 1] if i - 1 < len(path) else (100.5, 99.5, 100.0)
        rows.append({"ts": t0 + timedelta(minutes=5 * i), "open": prev, "high": h, "low": lo, "close": c, "volume": 100.0})
        prev = c
    return rows


def _bars(days_rows):
    df = pl.DataFrame([r for rows in days_rows for r in rows])
    return df.with_columns(pl.col("ts").dt.replace_time_zone(iv.NY))


def _history(n=20):
    out, d = [], date(2024, 1, 1)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(_day(d))
        d += timedelta(days=1)
    return out, d


def test_orb_needs_rvol_and_enters_next_bar_then_hits_target():
    hist, d = _history()
    while d.weekday() >= 5:
        d += timedelta(days=1)
    # 9:35 fecha 101,5 > ORH 101 → sinal; entra na abertura da barra 9:40 (= fecho anterior 101,5); alvo 2R
    path = [(101.6, 100.8, 101.5), (101.8, 101.2, 101.7), (110.0, 101.5, 105.0)]
    tr = iv.orb_trades(_bars(hist + [_day(d, or_vol=2000.0, path=path)]), "X", slip=0.0)
    assert len(tr) == 1
    t = tr[0]
    assert t["entry_tm"] == time(9, 40) and t["entry"] == pytest.approx(101.5) and t["stop"] == 99.0
    assert t["reason"] == "target" and t["r"] == pytest.approx(2.0) and t["exit_tm"] == time(9, 45)
    # sem volume na 1.ª barra (RVOL < 1,5) → sem trade
    assert iv.orb_trades(_bars(hist + [_day(d, or_vol=1200.0, path=path)]), "X", slip=0.0) == []


def test_orb_stop_and_close_and_late_signal():
    hist, d = _history()
    while d.weekday() >= 5:
        d += timedelta(days=1)
    stop_path = [(101.6, 100.8, 101.5), (101.6, 98.0, 99.0)]
    t = iv.orb_trades(_bars(hist + [_day(d, or_vol=3000.0, path=stop_path)]), "X", 0.0)[0]
    assert t["reason"] == "stop" and t["r"] == pytest.approx(-1.0)
    flat = [(101.6, 100.8, 101.5)] + [(101.9, 101.0, 101.6)] * 76
    t = iv.orb_trades(_bars(hist + [_day(d, or_vol=3000.0, path=flat)]), "X", 0.0)[0]
    assert t["reason"] == "close" and t["exit_tm"] == time(15, 55)
    late = [(100.5, 99.5, 100.0)] * 18 + [(101.6, 100.8, 101.5)] * 5   # rompe só depois das 11:00
    assert iv.orb_trades(_bars(hist + [_day(d, or_vol=3000.0, path=late)]), "X", 0.0) == []


def test_intraday_portfolio_policy_limits():
    d = date(2024, 3, 1)
    rows = [{"ticker": f"T{i}", "date": d, "entry_tm": time(9, 40), "exit_tm": time(15, 55), "entry": 100.0,
             "stop": 99.0, "exit": 101.0} for i in range(15)]
    c = iv.simulate_day_portfolio(pl.DataFrame(rows), 88450.0, load(), fee=0.0, days=[d, date(2024, 3, 4)])
    # risco $221 / $1 = 221 ações → limitado a 5% ($4 422 → 44 ações); 50% bruto → máx. 10 posições
    assert c["trades"][0] == 10 and c["equity"][0] == pytest.approx(88450 + 10 * 44 * 1.0)
    assert c.height == 2 and c["equity"][1] == c["equity"][0]
