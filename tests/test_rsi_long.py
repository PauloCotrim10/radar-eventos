"""Regra RSI semanal < 20 → long 2x na eToro DEMO: corpo da ordem, dimensionamento, ciclo e segurança."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone

import httpx
import polars as pl
import pytest

from radar.core.store import Store
from radar.sources.base import SourceError
from radar.sources.etoro import EtoroDemo
from radar.trading import rsi_long as rl

OPEN = datetime(2026, 11, 30, 14, 35, tzinfo=timezone.utc)   # segunda 9:35 NY


def test_open_long_body_is_demo_buy_cfd_2x_with_stop():
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={"orderId": 1})
    c = EtoroDemo("APIKEY12345", "USERKEY12345", client=httpx.Client(transport=httpx.MockTransport(h)))
    c.open_long(777, 2211.25, 2, 9.0, request_id="abc")
    b = json.loads(seen[0].content)
    assert "/demo/" in seen[0].url.path and seen[0].headers["x-request-id"] == "abc"
    assert b["transaction"] == "buy" and b["settlementType"] == "cfd" and b["leverage"] == 2
    assert b["stopLossRate"] == 9.0 and b["amount"] == 2211.25
    with pytest.raises(SourceError):
        c.open_long(777, 100, 2, 0, request_id="x")          # alavancagem sem stop → recusado


class FakeEtoro:
    def __init__(self, long_ok=True):
        self.orders, self.positions, self.long_ok, self.closed = {}, {}, long_ok, []

    def portfolio(self):
        return {"credit": 88_450.0, "positions": [{"positionID": int(k), "amount": v} for k, v in self.positions.items()],
                "unrealizedPnL": 0}

    def eligibility(self, symbols):
        lc = [{"direction": "long" if self.long_ok else "short", "settlementType": "cfd", "leverageValues": [1, 2, 5]}]
        return {s: {"allowOpenPosition": True, "leverageConfigs": lc} for s in symbols}

    def instrument_id(self, s):
        return 1000 + len(s)

    def rates(self, ids):
        return {i: {"ask": 20.0, "bid": 19.98, "lastExecution": 20.0, "date": "2026-11-30T14:35:00Z"} for i in ids}

    def open_long(self, iid, amount, lev, stop, request_id):
        self.orders[request_id] = {"amount": amount, "lev": lev, "stop": stop}
        return {"orderId": 500 + len(self.orders)}

    def order_lookup(self, oid):
        self.positions[str(9000 + int(oid))] = 1.0
        return {"status": {"id": 3}, "positionExecutions": [{"positionId": 9000 + int(oid), "openingData": {"avgPrice": 20.0}}]}

    def close_position(self, pid, iid):
        self.closed.append(pid)
        self.positions.pop(str(pid), None)
        return {"orderForClose": {"orderID": 1}}


def _cands():
    return pl.DataFrame({"ticker": ["AAA", "BBB", "SPN"], "week_end": [date(2026, 11, 27)] * 3, "rsi_w": [15.0, 18.0, 12.0],
                         "close": [20.0, 30.0, 8.0], "stop": [18.0, 27.0, 7.2], "suspect": [False, False, True]})


def test_full_cycle_sizing_stop_and_exit():
    st, c, msgs = Store(":memory:"), FakeEtoro(), []
    q = rl.queue(st, _cands())
    assert [x["ticker"] for x in q] == ["AAA", "BBB"] and q[0]["for_open"] == date(2026, 11, 30)   # cisão fica de fora
    assert rl.queue(st, _cands()) == []                                                         # idempotente
    assert rl.enter(st, c, now=datetime(2026, 11, 29, 15, 0, tzinfo=timezone.utc)) == []        # domingo: nada
    done = rl.enter(st, c, now=OPEN, notify=msgs.append)
    assert len(done) == 2
    o = next(iter(c.orders.values()))
    # margem = 0,5% × 88 450 / (2 × 10%) = 2 211,25 → perda no stop = 2 × 2 211,25 × 10% = 442 ≈ 0,5%
    assert o["amount"] == pytest.approx(2211.25) and o["lev"] == 2 and o["stop"] == pytest.approx(18.0)
    assert "DEMO" in msgs[0] and "2x" in msgs[0]
    rl.reconcile(st, c)
    t = st.query("SELECT * FROM rsi_trades WHERE ticker = 'AAA'").row(0, named=True)
    assert t["status"] == "open" and t["entry_fill"] == 20.0
    rl.exit_due(st, c, {"AAA": 55.0, "BBB": 30.0}, now=OPEN)        # AAA recuperou (RSI ≥ 50) → fecha
    assert len(c.closed) == 1
    bbb = st.query("SELECT position_id FROM rsi_trades WHERE ticker = 'BBB'")["position_id"][0]
    c.positions.pop(bbb)                                             # a eToro executou o stop do BBB
    rl.reconcile(st, c)
    s = dict(st.query("SELECT ticker, status FROM rsi_trades").rows())
    assert s == {"AAA": "closed", "BBB": "stopped"}
    r = st.query("SELECT ret FROM rsi_trades WHERE ticker = 'BBB'")["ret"][0]
    assert r == pytest.approx(-0.2)                                  # stop −10% × 2x = −20% da margem


def test_skips_when_not_eligible_or_already_held():
    st, c = Store(":memory:"), FakeEtoro(long_ok=False)
    rl.queue(st, _cands())
    assert rl.enter(st, c, now=OPEN) == []
    assert set(st.query("SELECT status FROM rsi_trades")["status"]) == {"skipped"}
