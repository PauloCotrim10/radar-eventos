"""RSI semanal < 20: cálculo de Wilder em semanas completas, sinal só no cruzamento, alerta de cisão."""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl
import pytest

from radar.technical import rsi_weekly as rw


def _daily(closes_by_week, ticker="X", start=date(2024, 1, 1)):
    rows, d, days = [], start, []
    for c in closes_by_week:
        for k in range(5):
            day = d + timedelta(days=k)
            rows.append({"ticker": ticker, "date": day, "open": c, "high": c, "low": c, "close": c, "volume": 5e6})
            days.append(day)
        d += timedelta(days=7)
    return pl.DataFrame(rows), days


def test_rsi_wilder_and_complete_weeks():
    up_down = [100 + i for i in range(20)] + [119 - 3 * i for i in range(12)]
    df, days = _daily(up_down)
    w = rw.add_rsi(rw.weekly_closes(df, days))
    assert w.height == len(up_down)
    assert w["rsi_w"][14] == pytest.approx(100.0)              # só subidas → 100
    assert w["rsi_w"][-1] < 20                                  # quedas seguidas → < 20
    # semana incompleta (falta a sexta no calendário) não conta
    cut = df.filter(pl.col("date") != days[-1])
    assert rw.weekly_closes(cut, days).height == len(up_down) - 1


def test_scan_liquidity_and_signal_only_on_cross():
    closes = [100 + i for i in range(20)] + [119 - 3 * i for i in range(12)]
    df, days = _daily(closes)
    c = rw.scan(df.with_columns(volume=pl.lit(5e6)), days)       # $ volume ~ $5M × preço ≥ $10M
    assert c.height == 1 and c["stop"][0] == pytest.approx(c["close"][0] * 0.9)
    s, _ = rw.backtest_signals(df, days)
    assert s.height == 1                                         # cruza uma vez; não repete enquanto fica abaixo
    assert rw.scan(df.with_columns(volume=pl.lit(1.0)), days).is_empty()   # sem liquidez → fora


def test_spinoff_flag_and_text():
    df, days = _daily([60.0] * 20 + [8.0] * 3)
    f = rw.corporate_action_flag(df)
    assert f["suspect"][0]
    c = pl.DataFrame({"ticker": ["X"], "rsi_w": [16.0], "close": [8.0], "stop": [7.2], "suspect": [True]})
    txt = rw.telegram_text(c, {"X": "Xco"}, date(2026, 11, 27))
    assert "cisão" in txt and "DEMO" in txt
