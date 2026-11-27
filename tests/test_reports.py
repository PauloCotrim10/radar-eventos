"""Dia 4 — resumos, desempenho ao vivo, export do dashboard e divisão de mensagens do Telegram."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import polars as pl

from radar import reports as rp
from radar.alerts.telegram import TelegramNotifier
from radar.core.signal import Direction, Signal

NOW = datetime(2026, 11, 27, 13, 30, tzinfo=timezone.utc)


def test_telegram_split_keeps_lines_intact():
    text = "\n".join(f"<b>linha {i}</b> " + "x" * 50 for i in range(200))
    parts = TelegramNotifier.split(text, limit=1000)
    assert all(len(p) <= 1000 for p in parts) and "\n".join(parts) == text
    assert all(p.count("<b>") == p.count("</b>") for p in parts)


def _sessions(n, start=date(2026, 9, 1)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _seed(store):
    days = _sessions(60)
    rows = []
    for t, step in (("SPY", 0.0), ("IWM", 0.0), ("ACME", 0.01)):
        px = 100.0
        for d in days:
            px *= 1 + step
            rows.append({"ticker": t, "date": d, "open": px, "high": px, "low": px, "close": px, "volume": 1e6,
                         "vwap": px, "transactions": 1})
    store.upsert_df("prices_daily", pl.DataFrame(rows))
    store.upsert_df("tickers", pl.DataFrame([{"ticker": "ACME", "name": "Acme", "cap_bucket": "small", "type": "CS",
                                              "liquid": True, "market_cap": 1e9}]))
    pub = datetime(days[30].year, days[30].month, days[30].day, 15, tzinfo=timezone.utc)
    store.save_signals([
        Signal(ticker="ACME", strategy="insiders", event_type="insider_buy", direction=Direction.BULL, strength=60,
               confidence=0.6, expected_horizon=60, event_time=pub, public_time=pub, source="t"),
        Signal(ticker="ACME", strategy="sec_8k", sub_type="item_1.01", event_type="material_agreement",
               direction=Direction.BULL, strength=40, confidence=0.3, expected_horizon=20,
               event_time=NOW - timedelta(hours=3), public_time=NOW - timedelta(hours=3), source="t"),
    ])
    return days


def test_live_performance_uses_backtest_rules(store):
    days = _seed(store)
    ev = rp.live_performance(store, days=120, now=datetime(days[-1].year, days[-1].month, days[-1].day, 22, tzinfo=timezone.utc))
    ins = ev.filter(pl.col("strategy") == "insiders").row(0, named=True)
    assert ins["entry_date"] == days[30]  # público às 15:00 UTC (10:00 NY) → fecho do mesmo dia
    assert abs(ins["abn_spy_5"] - (1.01 ** 5 - 1 - 0.001)) < 1e-9  # ~$100M/dia → liquidez L, 10 pb
    p = rp.perf_by_strategy(ev)
    assert set(p["strat"]) >= {"insiders"} and "mean_5" in p.columns


class FakeRadar:
    def __init__(self, store, data_dir):
        from types import SimpleNamespace
        self.store = store
        self.meta = {"ACME": {"cap_bucket": "small"}}
        self.s = SimpleNamespace(data_dir=data_dir)

    def top(self, n=10):
        from radar.core.scoring import TickerScore
        return [TickerScore("ACME", 72.0, Direction.BULL, 2, {"insiders": 40.0, "sec_8k": 10.0}, [], False)]

    def money_flow_summary(self):
        return "<b>💰 Money flow</b>"


def test_pre_open_post_close_weekly_and_export(store, tmp_path):
    _seed(store)
    r = FakeRadar(store, tmp_path)
    pre = rp.pre_open(r, NOW)
    assert "pré-abertura" in pre and "ACME" in pre and "Top 10" in pre and "Money flow" in pre and "sem ordens reais" in pre
    post = rp.post_close(r, NOW, intraday={"ACME": (100.0, 105.0), "SPY": (100.0, 101.0)})
    assert "+5.0%" in post and "SPY +1.0%" in post
    wk = rp.weekly(r, NOW)
    assert "relatório semanal" in wk
    n = rp.export_dashboard(r, out_dir=tmp_path / "dash", now=NOW)
    assert n["signals"] == 2 and n["ranking"] == 1 and (tmp_path / "dash" / "signals.parquet").exists()
    meta = json.loads((tmp_path / "dash" / "exported.json").read_text())
    assert meta["rows"]["prices"] > 0
