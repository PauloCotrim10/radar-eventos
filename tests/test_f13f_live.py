"""Dia 7 — sinais de 13F ao vivo iguais aos validados no backtest, e backfill dos dias recentes."""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl

from radar.strategies.fund_alpha import BUY_SCHEMA, backfill_step, live_conviction_signals
from radar.strategies.money_flow import MoneyFlowModule

TODAY = date(2026, 11, 27)
Q2, Q3 = date(2026, 6, 30), date(2026, 9, 30)


def _buy(fund, ticker, filed, period=Q3, value=1e6):
    return {"fund": fund, "ticker": ticker, "filed": filed, "period": period, "value": value, "change_pct": None,
            "new_position": True}


def _seed(store):
    rows = [_buy(f, "OLD", date(2026, 8, 10), Q2) for f in ("F1", "F2", "F3", "TOP")]  # 1.º trimestre de cada fundo
    rows += [_buy("F1", "ACME", TODAY - timedelta(days=20)), _buy("F2", "ACME", TODAY - timedelta(days=3)),
             _buy("F3", "ACME", TODAY - timedelta(days=2)),          # 3.º fundo há 2 dias → consenso
             _buy("F1", "ACME", TODAY - timedelta(days=1)),          # emenda do F1: não conta 2 vezes
             _buy("TOP", "ZED", TODAY - timedelta(days=1))]
    store.upsert_df("f13f_buys", pl.DataFrame(rows, schema=BUY_SCHEMA))


def test_live_conviction_signals(store):
    _seed(store)
    sigs = live_conviction_signals(store, {"TOP": 1.9, "F1": 1.0}, today=TODAY, lookback_days=7)
    by = {(s.sub_type, s.ticker): s for s in sigs}
    assert set(by) == {("f13f_consensus", "ACME"), ("f13f_top", "ZED")}
    c = by[("f13f_consensus", "ACME")]
    assert c.public_time.date() == TODAY - timedelta(days=2) and c.meta["n_funds"] == 3
    assert by[("f13f_top", "ZED")].strength == 56.0  # 40 + (1,9 − 1,5) / 0,5 × 20


def test_money_flow_sub_uses_store(store):
    _seed(store)
    mod = MoneyFlowModule({"sub_signals": {"f13f_conviction": {"enabled": True, "weight": 1.0}}}, {})
    mod.store, mod.fund_weights = store, {"TOP": 1.9}
    sigs = mod.run_sub("f13f_conviction")
    assert {s.sub_type for s in sigs} == {"f13f_consensus", "f13f_top"}


class PagedQuiver:
    SEC13F_PAGE_SIZE = 2

    def __init__(self):
        self.calls = []

    def sec13f_changes_day(self, day, page=1):
        self.calls.append(day)
        if page > 1:
            return pl.DataFrame()
        return pl.DataFrame([{"Date": f"{day}T16:00:00", "ReportPeriod": "2026-09-30T00:00:00", "Ticker": "ACME",
                              "Fund": f"F{day.day}", "Change": 5e5, "Change_Share": 100.0, "Change_Pct": None,
                              "Held": 100.0}])


def test_backfill_reads_open_recent_days_without_marking_them(store):
    q = PagedQuiver()
    r = backfill_step(store, q, TODAY - timedelta(days=4), {"ACME"}, max_pages=50, today=TODAY)
    assert r["remaining_days"] == 0
    done = set(store.query("SELECT day FROM f13f_days")["day"].to_list())
    assert TODAY not in done and TODAY - timedelta(days=2) in done  # dias abertos não ficam "feitos"
    assert TODAY in q.calls and store.one("SELECT count(*) FROM f13f_buys WHERE filed = ?", [TODAY])[0] == 1
