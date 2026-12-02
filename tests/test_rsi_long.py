"""RSI semanal < 24 → long 2x em 2 pernas na eToro DEMO (MM11 de 4h para entrar, MM20 de 8h para dobrar)."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import httpx
import polars as pl
import pytest

from radar.core.store import Store
from radar.sources.base import SourceError
from radar.sources.etoro import EtoroDemo, as_guid
from radar.trading import rsi_long as rl

NOW = datetime(2026, 12, 2, 17, 5, tzinfo=timezone.utc)     # quarta 12:05 NY (mercado aberto)


def test_open_long_body_is_demo_buy_cfd_2x_with_stop():
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={"orderId": 1})
    c = EtoroDemo("APIKEY12345", "USERKEY12345", client=httpx.Client(transport=httpx.MockTransport(h)))
    c.open_long(777, 2211.25, 2, 9.0, request_id="abc")
    b = json.loads(seen[0].content)
    assert "/demo/" in seen[0].url.path and seen[0].headers["x-request-id"] == as_guid("abc")
    assert b["transaction"] == "buy" and b["settlementType"] == "cfd" and b["leverage"] == 2 and b["stopLossRate"] == 9.0
    with pytest.raises(SourceError):
        c.open_long(777, 100, 2, 0, request_id="x")


# ------------------------------------------------------------------------------------------ barras 4h / 8h
def hourly(closes: list[float], end=datetime(2026, 12, 2, 12)) -> pl.DataFrame:
    """Barras de 1 h (4:00–19:00 NY, dias úteis) cuja ÚLTIMA barra acaba em `end` (por defeito 2/12 às 12:00)."""
    slots, d = [], end - timedelta(hours=1)
    while len(slots) < len(closes):
        if d.weekday() < 5 and 4 <= d.hour < 20:
            slots.append(d)
        d -= timedelta(hours=1)
    rows = [{"ts": t, "open": c, "high": c, "low": c, "close": c, "volume": 1.0} for t, c in zip(reversed(slots), closes)]
    return pl.DataFrame(rows).with_columns(pl.col("ts").dt.replace_time_zone("America/New_York"))


def test_resample_anchored_at_4am():
    h = hourly([float(i) for i in range(32)], end=datetime(2026, 12, 2, 20))   # 2 dias × 16 h
    b4, b8 = rl.resample(h, 4), rl.resample(h, 8)
    assert b4.height == 8 and b8.height == 4
    assert b4["start"][0].hour == 4 and b4["start"][1].hour == 8 and b4["close"][0] == 3.0 and b4["open"][1] == 4.0
    assert b8["start"][1].hour == 12 and b8["close"][0] == 7.0 and b8["high"][1] == 15.0


def test_cross_only_on_completed_bars():
    closes = [100.0] * (16 * 4) + [90.0] * 40 + [95.0] * 4      # queda e depois recuperação na última barra de 4h
    h = hourly(closes)
    b4 = rl.resample(h, 4)
    end_last = b4["end"][-1]
    sig, px = rl.crossed_up(b4, 11, end_last.astimezone(timezone.utc))
    assert sig and px == 95.0
    sig2, _ = rl.crossed_up(b4, 11, (end_last - timedelta(minutes=30)).astimezone(timezone.utc))
    assert not sig2                                               # barra ainda a decorrer não conta


# ------------------------------------------------------------------------------------------ ciclo completo
class FakeEtoro:
    def __init__(self, credit=88_450.0):
        self.orders, self.positions, self.credit = {}, {}, credit

    def portfolio(self):
        return {"credit": self.credit, "positions": [{"positionID": int(k), "amount": v} for k, v in self.positions.items()],
                "unrealizedPnL": 0}

    def eligibility(self, symbols):
        lc = [{"direction": "long", "settlementType": "cfd", "leverageValues": [2, 5]}]
        return {s: {"allowOpenPosition": True, "leverageConfigs": lc} for s in symbols}

    def instrument_id(self, s):
        return abs(hash(s)) % 100000

    def rates(self, ids):
        return {i: {"ask": 20.0, "lastExecution": 20.0, "date": "2026-12-02T17:05:00Z"} for i in ids}

    def open_position(self, iid, direction, amount, lev, stop, request_id, trailing=False, settlement="cfd"):
        self.orders[request_id] = {"amount": amount, "lev": lev, "stop": stop, "settlement": settlement}
        self.credit -= amount
        return {"orderId": 500 + len(self.orders)}

    def order_lookup(self, oid):
        self.positions[str(9000 + int(oid))] = 1.0
        return {"status": {"id": 3}, "positionExecutions": [{"positionId": 9000 + int(oid), "openingData": {"avgPrice": 20.0}}]}


def _weekly(tickers, rsi=18.0):
    return pl.DataFrame({"ticker": tickers, "week_end": [date(2026, 11, 27)] * len(tickers),
                         "rsi_w": [rsi] * len(tickers), "close": [20.0] * len(tickers)})


def _bars_cross_4h_only():
    # muito tempo em queda, recupera nas 2 últimas barras de 4h: cruza a MM11 de 4h, ainda não a MM20 de 8h
    return hourly([100.0 - i * 0.5 for i in range(16 * 8)] + [70.0] * 8)


def _bars_cross_both():
    return hourly([100.0 - i * 0.5 for i in range(16 * 12)] + [100.0] * 8)


def test_arm_enter_double_unlimited_and_cash():
    st, c, msgs = Store(":memory:"), FakeEtoro(), []
    ticks = [f"T{i:02d}" for i in range(15)]
    armed = rl.arm(st, pl.concat([_weekly(ticks), _weekly(["SPN"])]), suspects={"SPN"})
    assert len(armed) == 15                                         # suspeita de cisão não é armada
    now = NOW
    out = rl.check(st, c, lambda t: _bars_cross_4h_only(), now=NOW, notify=msgs.append)
    assert len(out) == 15 and all(o["leg"] == 1 for o in out)       # sem limite de 10 posições
    o = next(iter(c.orders.values()))
    assert o["amount"] == pytest.approx(2211.25) and o["stop"] == pytest.approx(18.0) and o["lev"] == 2
    assert "perna 1" in msgs[0] and "MM11 4h" in msgs[0]
    # repetir a verificação não duplica
    assert rl.check(st, c, lambda t: _bars_cross_4h_only(), now=NOW) == []
    rl.reconcile(st, c)
    # cruzamento da MM20 de 8h → 2.ª perna, uma vez
    bb = _bars_cross_both()
    out2 = rl.check(st, c, lambda t: bb, now=NOW)
    assert {o["leg"] for o in out2} == {2} and len(out2) == 15
    assert rl.check(st, c, lambda t: bb, now=NOW) == []
    assert st.one("SELECT count(*) FROM rsi_trades")[0] == 30


def test_only_cash_limits_and_closed_market():
    st = Store(":memory:")
    c = FakeEtoro(credit=8_000.0)            # % sobre a CAIXA disponível: 2,5% da caixa por perna, cada vez menor
    ticks = [f"T{i:02d}" for i in range(50)]
    rl.arm(st, _weekly(ticks), suspects=set())
    b = _bars_cross_4h_only()
    out = rl.check(st, c, lambda t: b, now=NOW)
    amts = [r["amount"] for r in out]
    assert len(out) == 50 and amts[0] == 200.0 and all(a > b2 for a, b2 in zip(amts, amts[1:]))
    assert c.credit > 0                       # nunca esgota: há sempre espaço para a próxima entrada
    poor = FakeEtoro(credit=500.0)            # 2,5% de $500 = $12,5 < mínimo de ordem → não entra
    st2 = Store(":memory:")
    rl.arm(st2, _weekly(["T00"]), suspects=set())
    assert rl.check(st2, poor, lambda t: b, now=NOW) == []
    sunday = datetime(2026, 12, 6, 17, 0, tzinfo=timezone.utc)
    assert rl.check(Store(":memory:"), FakeEtoro(), lambda t: b, now=sunday) == []


# ------------------------------------------------------------------------------------------ break-even
def test_update_stop_is_demo_patch():
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(202, json={"positionId": 9001})
    c = EtoroDemo("APIKEY12345", "USERKEY12345", client=httpx.Client(transport=httpx.MockTransport(h)))
    c.update_stop(9001, 20.0, request_id="be1")
    assert seen[0].method == "PATCH" and seen[0].url.path == "/api/v2/trading/demo/positions/9001"
    assert json.loads(seen[0].content) == {"stopLossRate": 20.0, "stopLossType": "fixed"}


class FakeBE(FakeEtoro):
    def __init__(self, price):
        super().__init__()
        self.price, self.stops = price, []

    def rates(self, ids):
        return {i: {"ask": self.price, "bid": self.price, "lastExecution": self.price, "date": "2026-12-02T17:05:00Z"}
                for i in ids}

    def update_stop(self, pid, rate, request_id=None, trailing=False):
        assert trailing                                         # o break-even mantém o stop MÓVEL
        self.stops.append((pid, rate))


def test_breakeven_moves_stop_once_at_plus_4pct():
    st = Store(":memory:")
    rl.ensure(st)
    st.upsert_df("rsi_trades", pl.DataFrame([{"trade_id": "s-1", "setup_id": "s", "leg": 1, "ticker": "AAA", "status": "open",
                                              "instrument_id": 1, "position_id": "9001", "entry_fill": 20.0,
                                              "stop_price": 18.0, "amount": 2211.25}]))
    c = FakeBE(price=20.7)                                       # +3,5% → ainda não
    assert rl.breakeven(st, c, now=NOW) == [] and c.stops == []
    c.price = 20.85                                              # +4,25% → stop para 20,00
    msgs = []
    assert rl.breakeven(st, c, now=NOW, notify=msgs.append) == ["AAA"] and c.stops == [("9001", 20.0)]
    assert st.one("SELECT stop_price FROM rsi_trades")[0] == 20.0 and "break-even" in msgs[0]
    assert rl.breakeven(st, c, now=NOW) == []                    # só uma vez
    c.positions.clear()                                          # o stop em break-even foi executado
    rl.reconcile(st, c)
    assert st.one("SELECT status, ret FROM rsi_trades") == ("stopped", 0.0)


# ------------------------------------------------------------------------------------------ horário alargado (2026-11-30)
class FakeQuote(FakeEtoro):
    def __init__(self, when: str, bid=20.0, ask=20.0, **kw):
        super().__init__(**kw)
        self.when, self.bid, self.ask = when, bid, ask

    def rates(self, ids):
        return {i: {"bid": self.bid, "ask": self.ask, "lastExecution": self.ask, "date": self.when} for i in ids}


def test_stocks_trade_in_premarket_with_fresh_quote_only():
    pre = datetime(2026, 12, 2, 13, 5, tzinfo=timezone.utc)              # quarta 8:05 NY (pré-mercado)
    b = _bars_cross_4h_only()
    st = Store(":memory:")
    rl.arm(st, _weekly(["AAA"]), suspects=set())
    assert len(rl.check(st, FakeQuote("2026-12-02T13:04:30.1234567Z"), lambda t: b, now=pre)) == 1
    st2 = Store(":memory:")
    rl.arm(st2, _weekly(["AAA"]), suspects=set())
    assert rl.check(st2, FakeQuote("2026-12-01T21:00:00Z"), lambda t: b, now=pre) == []   # cotação de ontem
    st3 = Store(":memory:")
    rl.arm(st3, _weekly(["AAA"]), suspects=set())
    assert rl.check(st3, FakeQuote("2026-12-02T13:04:30Z", bid=19.8, ask=20.0), lambda t: b, now=pre) == []  # spread 1%
    late = datetime(2026, 12, 3, 1, 30, tzinfo=timezone.utc)             # 20:30 NY: fora do horário alargado
    assert rl.check(Store(":memory:"), FakeEtoro(), lambda t: b, now=late) == []


# ------------------------------------------------------------------------------------------ ativos 24/7
def _candles(start: datetime, hours: int, closes: list[float]) -> list[dict]:
    return [{"fromDate": (start + timedelta(hours=hours * i)).strftime("%Y-%m-%dT%H:%M:%SZ"), "open": c, "high": c,
             "low": c, "close": c} for i, c in enumerate(closes)]


def test_candles_to_4h_8h_and_weekly_complete_only():
    b4 = rl.candles_df(_candles(datetime(2026, 12, 1, 0), 4, [float(i) for i in range(12)]), 4)
    b8 = rl.to_8h(b4)
    assert b4.height == 12 and b8.height == 6 and b8["start"][1].hour == 8 and b8["close"][0] == 1.0
    assert (b8["end"][0] - b8["start"][0]) == timedelta(hours=8)

    class C:
        def instrument_id(self, s):
            return 1

        def candles(self, iid, interval, count):
            assert interval == "OneWeek"
            return _candles(datetime(2026, 6, 7, 22), 24 * 7, [100.0 - i for i in range(26)])   # última: semana corrente
    now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    w = rl.weekly_247(C(), ["BTC"], now)
    assert w["week_end"].max() == date(2026, 11, 29) and w.height == 25 and w["rsi_w"][-1] < 5


class Fake247(FakeEtoro):
    def __init__(self, when="2026-12-06T16:05:00Z"):
        super().__init__()
        self.when = when

    def rates(self, ids):
        return {i: {"bid": 60000.0, "ask": 60001.0, "lastExecution": 60000.0, "date": self.when} for i in ids}


def test_247_assets_trade_on_sunday_and_stocks_do_not():
    sunday = datetime(2026, 12, 6, 16, 5, tzinfo=timezone.utc)
    st, c, msgs = Store(":memory:"), Fake247(), []
    rl.arm(st, _weekly(["BTC"]), suspects=set(), asset_class=rl.A247)
    rl.arm(st, _weekly(["AAA"]), suspects=set())
    b4 = rl.candles_df(_candles(datetime(2026, 11, 26, 0), 4, [100.0 - i * 0.5 for i in range(56)] + [99.0, 99.0]), 4)
    calls = []
    out = rl.check(st, c, lambda t: calls.append(t), now=sunday, notify=msgs.append, assets_247={"BTC"},
                   bars247_fn=lambda t: (b4, rl.to_8h(b4)))
    assert [o["ticker"] for o in out] == ["BTC"] and calls == []           # ação ao domingo: nem pede barras
    assert st.one("SELECT asset_class FROM rsi_trades")[0] == "247" and "(24/7)" in msgs[0]
    # mercado fechado (ex.: índice ao fim de semana) → cotação velha → nada
    st2 = Store(":memory:")
    rl.arm(st2, _weekly(["SPX500"]), suspects=set(), asset_class=rl.A247)
    assert rl.check(st2, Fake247(when="2026-12-04T21:59:00Z"), None, now=sunday, assets_247={"SPX500"},
                    bars247_fn=lambda t: (b4, rl.to_8h(b4))) == []
    # only="stock" não mexe nos 24/7
    st3 = Store(":memory:")
    rl.arm(st3, _weekly(["BTC"]), suspects=set(), asset_class=rl.A247)
    assert rl.check(st3, Fake247(), None, now=sunday, assets_247={"BTC"}, bars247_fn=lambda t: (b4, rl.to_8h(b4)),
                    only="stock") == []


def test_breakeven_247_on_weekend_not_stocks():
    sunday = datetime(2026, 12, 6, 16, 5, tzinfo=timezone.utc)
    st = Store(":memory:")
    rl.ensure(st)
    base = {"setup_id": "s", "leg": 1, "status": "open", "instrument_id": 1, "position_id": "9001", "entry_fill": 20.0,
            "stop_price": 18.0, "amount": 100.0}
    st.upsert_df("rsi_trades", pl.DataFrame([{**base, "trade_id": "a-1", "ticker": "BTC", "asset_class": "247"},
                                              {**base, "trade_id": "b-1", "ticker": "AAA", "asset_class": "stock",
                                               "position_id": "9002"}]))
    assert rl.breakeven(st, FakeBE(price=22.0), now=sunday) == ["BTC"]
