"""Consolidação contraída → direção pelo ORB → CFD 2x com stop móvel de 10% (eToro DEMO, simulado)."""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta, timezone

import httpx
import polars as pl
import pytest

from radar.core.store import Store
from radar.sources.etoro import EtoroDemo
from radar.trading import consol_orb as co

NOW = datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc)      # quarta 10:00 NY
SESSION = date(2026, 12, 2)


def _daily(ticker, closes, vol=2e6, spread=0.002):
    rows, d = [], date(2025, 6, 2)
    for c in closes:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        rows.append({"ticker": ticker, "date": d, "open": c, "high": c * (1 + spread), "low": c * (1 - spread),
                     "close": c, "volume": vol})
        d += timedelta(days=1)
    return rows


def test_candidates_tight_range_and_pinned_flag():
    trend = [20 * (1.003 ** i) for i in range(300)]
    box = [20 + 1.0 * math.sin(i / 3) for i in range(260)] + [20 + 0.15 * math.sin(i / 2) for i in range(40)]
    pin = [34 + 0.05 * math.sin(i) for i in range(300)]
    deal = [20.0] * 200 + [34 + 0.05 * math.sin(i) for i in range(100)]     # salto (OPA) e depois preso
    df = pl.DataFrame(_daily("TRND", trend) + _daily("BOX", box) + _daily("PIN", pin) + _daily("TINY", pin, vol=1e3)
                      + _daily("DEAL", deal))
    c = co.candidates(df)
    t = {r["ticker"]: (r["pinned"], r["likely_deal"]) for r in c.iter_rows(named=True)}
    assert "TRND" not in t and "TINY" not in t            # em tendência / sem liquidez → fora
    assert t["BOX"] == (False, False) and t["PIN"] == (True, False) and t["DEAL"] == (True, True)
    st = Store(":memory:")
    assert set(co.arm(st, c, SESSION, skip_pinned=True)["ticker"]) == {"BOX"}


def test_direction_and_open_position_body():
    assert co.direction(10.2, 10.1, 9.9) == "long" and co.direction(9.8, 10.1, 9.9) == "short"
    assert co.direction(10.0, 10.1, 9.9) is None
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={"orderId": 1})
    c = EtoroDemo("APIKEY12345", "USERKEY12345", client=httpx.Client(transport=httpx.MockTransport(h)))
    c.open_position(5, "short", 2211.25, 2, 11.0, request_id="X|d", trailing=True)
    b = json.loads(seen[0].content)
    assert b["transaction"] == "sellShort" and b["stopLossType"] == "trailing" and b["leverage"] == 2
    assert "/demo/" in seen[0].url.path


class FakeEtoro:
    def __init__(self, price):
        self.price, self.orders, self.positions = price, {}, {}

    def portfolio(self):
        return {"credit": 88_450.0, "positions": [{"positionID": int(k), "amount": 1} for k in self.positions], "unrealizedPnL": 0}

    def eligibility(self, symbols):
        lc = [{"direction": "long", "settlementType": "cfd", "leverageValues": [2]},
              {"direction": "short", "settlementType": "cfd", "leverageValues": [1, 2]}]
        return {s: {"allowOpenPosition": True, "leverageConfigs": lc} for s in symbols}

    def instrument_id(self, s):
        return 42

    def rates(self, ids):
        return {i: {"ask": self.price, "bid": self.price, "lastExecution": self.price, "date": "2026-12-02T15:00:00Z"} for i in ids}

    def open_position(self, iid, d, amount, lev, stop, request_id, trailing=False, settlement="cfd"):
        self.orders[request_id] = (d, amount, lev, stop, trailing)
        return {"orderId": 77}

    def order_lookup(self, oid):
        self.positions["9077"] = 1
        return {"status": {"id": 3}, "positionExecutions": [{"positionId": 9077, "openingData": {"avgPrice": self.price}}]}


def _bars(session, orh, orl):
    t0 = datetime(session.year, session.month, session.day, 9, 30)
    return pl.DataFrame({"ts": [t0, t0 + timedelta(minutes=5)], "high": [orh, orh], "low": [orl, orl]}).with_columns(
        pl.col("ts").dt.replace_time_zone("America/New_York"))


@pytest.mark.parametrize("price,d,stop", [(10.30, "long", 9.27), (9.70, "short", 10.67)])
def test_check_opens_in_breakout_direction_with_trailing_stop(price, d, stop):
    co._SESSION_CACHE.clear()
    st, c, msgs = Store(":memory:"), FakeEtoro(price), []
    co.arm(st, pl.DataFrame({"ticker": ["BOW"], "close": [10.0], "range60": [0.03], "range20": [0.01], "adv20": [1e7],
                             "pinned": [True]}), SESSION)
    out = co.check(st, c, lambda t, s: _bars(s, 10.1, 9.9), now=NOW, notify=msgs.append)
    assert len(out) == 1 and out[0]["direction"] == d and out[0]["stop"] == pytest.approx(stop)
    o = c.orders["BOW|2026-12-02"]
    assert o[0] == d and o[1] == pytest.approx(2211.25) and o[2] == 2 and o[4] is True
    assert "possível OPA" in msgs[0]
    assert co.check(st, c, lambda t, s: _bars(s, 10.1, 9.9), now=NOW) == []          # 1 por ticker e sessão
    co.reconcile(st, c)
    assert st.one("SELECT status FROM consol_trades")[0] == "open"
    c.positions.clear()
    co.reconcile(st, c)
    assert st.one("SELECT status FROM consol_trades")[0] == "stopped"


def test_no_entry_inside_range_enters_later_in_session_not_after_close():
    co._SESSION_CACHE.clear()
    st, c = Store(":memory:"), FakeEtoro(10.0)
    co.arm(st, pl.DataFrame({"ticker": ["X"], "close": [10.0], "range60": [0.1], "range20": [0.02], "adv20": [1e7],
                             "pinned": [False]}), SESSION)
    assert co.check(st, c, lambda t, s: _bars(s, 10.1, 9.9), now=NOW) == []
    c.price = 11.0
    after = datetime(2026, 12, 2, 20, 57, tzinfo=timezone.utc)  # 15:57 NY → já não entra
    assert co.check(st, c, lambda t, s: _bars(s, 10.1, 9.9), now=after) == []
    late = datetime(2026, 12, 2, 18, 30, tzinfo=timezone.utc)   # 13:30 NY → rompimento a meio do dia: entra
    out = co.check(st, c, lambda t, s: _bars(s, 10.1, 9.9), now=late)
    assert len(out) == 1 and out[0]["direction"] == "long"


def test_check_skips_pinned_when_asked():
    co._SESSION_CACHE.clear()
    st, c = Store(":memory:"), FakeEtoro(10.30)
    co.arm(st, pl.DataFrame({"ticker": ["DV"], "close": [10.0], "range60": [0.03], "range20": [0.01], "adv20": [1e7],
                             "pinned": [True]}), SESSION)
    assert co.check(st, c, lambda t, s: _bars(s, 10.1, 9.9), now=NOW, skip_pinned=True) == []


def test_breakout_against_trend_is_skipped():
    co._SESSION_CACHE.clear()
    st, c = Store(":memory:"), FakeEtoro(9.70)                    # rompe para BAIXO
    co.arm(st, pl.DataFrame({"ticker": ["UPT"], "close": [10.0], "range60": [0.10], "range20": [0.02], "adv20": [1e7],
                             "pinned": [False], "trend": ["ALTA"]}), SESSION)
    assert co.check(st, c, lambda t, s: _bars(s, 10.1, 9.9), now=NOW) == []      # short contra a alta → não entra
    c.price = 10.30                                                # rompe para CIMA (a favor) → entra
    out = co.check(st, c, lambda t, s: _bars(s, 10.1, 9.9), now=NOW)
    assert len(out) == 1 and out[0]["direction"] == "long"


def test_rearm_replaces_session_list():
    st = Store(":memory:")
    row = lambda t: {"ticker": t, "close": 10.0, "range60": 0.1, "range20": 0.02, "adv20": 1e7, "pinned": False}  # noqa: E731
    co.arm(st, pl.DataFrame([row("BOW"), row("PAG")]), SESSION)
    co.arm(st, pl.DataFrame([row("PAG")]), SESSION)              # BOW saiu (não existe na eToro)
    assert st.query("SELECT ticker FROM consol_armed")["ticker"].to_list() == ["PAG"]
