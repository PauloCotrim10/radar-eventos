"""Carteira intradiária de ETFs (radar/trading/intraday.py)."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl

from radar.core.store import Store
from radar.trading import intraday as it

NY = ZoneInfo("America/New_York")
SESSION = date(2026, 12, 8)                       # terça-feira


def _session_rows(d: date, opens: np.ndarray, spread=0.05) -> list[dict]:
    t0 = datetime.combine(d, time(9, 30), NY)
    c = np.r_[opens[1:], opens[-1]]
    return [{"ts": (t0 + timedelta(minutes=5 * i)).astimezone(timezone.utc), "open": float(o), "high": float(max(o, x) + spread),
             "low": float(min(o, x) - spread), "close": float(x), "volume": 1000.0} for i, (o, x) in enumerate(zip(opens, c))]


def _hist(ticker, a, b):
    rows, d = [], a
    while d <= b:
        if d.weekday() < 5:
            rows += _session_rows(d, 100 + 0.2 * np.sin(np.arange(78) / 5))
        d += timedelta(days=1)
    return pl.DataFrame(rows)


def _up(ticker, session):
    return list(np.linspace(80, 100, 60))


class FakeClient:
    def __init__(self, today_opens, price):
        self.today, self.price, self.orders, self.closed, self.positions = today_opens, price, [], [], []

    def instrument_id(self, s):
        return {"SPY": 1, "GLD": 2}.get(s)

    def rates(self, ids):
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        return {i: {"bid": self.price, "ask": self.price + 0.01, "date": now} for i in ids}

    def candles(self, iid, interval, n):
        return [{"fromDate": r["ts"].strftime("%Y-%m-%dT%H:%M:%SZ"), **{k: r[k] for k in ("open", "high", "low", "close", "volume")}}
                for r in _session_rows(SESSION, self.today)]

    def eligibility(self, syms):
        return {s: {"allowOpenPosition": True, "leverageConfigs": [{"direction": d, "settlementType": "cfd",
                                                                     "leverageValues": [1, 2, 5, 10, 20]} for d in ("long", "short")]}
                for s in syms}

    def portfolio(self):
        return {"credit": 100_000, "positions": self.positions}

    def open_position(self, iid, side, amount, lev, stop, **kw):
        self.orders.append((iid, side, amount, lev, stop))
        return {"orderId": len(self.orders)}

    def order_lookup(self, oid):
        return {"status": {"id": 3}, "positionExecutions": [{"positionId": 900 + int(oid), "openingData": {"avgPrice": self.price}}]}

    def close_position(self, pid, iid):
        self.closed.append(pid)


def _setup(monkeypatch, rules):
    monkeypatch.setattr(it, "RULES", rules)
    it._CTX.clear()
    monkeypatch.setattr("radar.trading.rsi_long.MAX_QUOTE_AGE_S", 10 ** 9, raising=False)
    monkeypatch.setattr(it, "quote_ok", lambda q, now: q.get("ask"))
    return Store(":memory:")


def test_pure_helpers():
    assert it.trend_of(list(np.linspace(80, 100, 60))) == 1 and it.trend_of(list(np.linspace(100, 80, 60))) == -1
    assert it.trend_of([1.0] * 10) == 0
    nz = np.full(78, 0.01)
    up, dn = it.noise_bounds(100.0, 99.0, nz, 1.5)
    assert abs(up[0] - 101.5) < 1e-9 and abs(dn[0] - 99 * 0.985) < 1e-9
    stop, tg = it.orb_levels(101.0, 1, 101.0, 100.0, 1.0)
    assert stop == 100.0 and tg == 102.0
    m, lv, ex = it.size(100_000, 100_000, 0.2, [1, 2, 5, 10, 20])
    assert lv == 20 and abs(ex - it.EXPO_X * 0.2 * 100_000) < 1 and abs(m - ex / 20) < 1e-6


def test_orb_enters_on_breakout_and_flattens_at_close(monkeypatch):
    st = _setup(monkeypatch, [("GLD", "ORB", {"mins": 30, "tgt": None}, 0.5)])
    opens = np.full(78, 100.0)
    c = FakeClient(opens, price=101.0)                                  # faixa 99,95–100,05; preço acima → long
    now = datetime.combine(SESSION, time(10, 40), NY)
    res = it.step(st, c, _hist, _up, now=now)
    assert res["entries"] == 1 and c.orders[0][1] == "long" and c.orders[0][3] == 20
    assert abs(c.orders[0][4] - (101.01 - 0.1)) < 1e-6                  # stop = entrada − faixa
    assert it.step(st, c, _hist, _up, now=now + timedelta(minutes=1))["entries"] == 0   # 1 trade por dia
    c.positions = [{"positionID": 901}]
    it.step(st, c, _hist, _up, now=now + timedelta(minutes=2))          # reconcilia → open
    out = it.step(st, c, _hist, _up, now=datetime.combine(SESSION, time(15, 55), NY))
    assert out["exits"] == 1 and c.closed == [901]
    assert st.one("SELECT status FROM intra_trades")[0] == "closed"


def test_orb_ignores_breakout_against_trend(monkeypatch):
    st = _setup(monkeypatch, [("GLD", "ORB", {"mins": 30, "tgt": None}, 0.5)])
    c = FakeClient(np.full(78, 100.0), price=99.0)                      # rompe para baixo com tendência de ALTA
    assert it.step(st, c, _hist, _up, now=datetime.combine(SESSION, time(10, 40), NY))["entries"] == 0


def test_noise_enters_once_per_checkpoint(monkeypatch):
    st = _setup(monkeypatch, [("SPY", "NOISE", {"k": 1.5, "exit": "bound"}, 0.5)])
    opens = np.r_[np.full(5, 100.0), np.full(73, 103.0)]               # fecho das 10:00 bem acima da zona
    c = FakeClient(opens, price=103.0)
    now = datetime.combine(SESSION, time(10, 0, 30), NY)
    assert it.step(st, c, _hist, _up, now=now)["entries"] == 1 and c.orders[0][1] == "long"
    assert it.step(st, c, _hist, _up, now=now + timedelta(minutes=1))["entries"] == 0
    assert it.step(st, c, _hist, _up, now=datetime.combine(SESSION, time(10, 15), NY))["entries"] == 0   # fora do fecho de meia hora


def test_market_closed_does_nothing():
    st = Store(":memory:")
    assert it.step(st, None, _hist, _up, now=datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)) == {"open": False}


class _LockClient:
    def __init__(self, positions):
        self.positions, self.updates = positions, []

    def portfolio(self):
        return {"positions": self.positions}

    def update_stop(self, pid, rate, request_id=None, trailing=False):
        self.updates.append((pid, rate, trailing))

    def symbol(self, iid):
        return "X"


def _pos(pid, buy, entry, price, stop, margin, pnl, tsl=False):
    return {"positionID": pid, "instrumentID": 1, "isBuy": buy, "openRate": entry, "stopLossRate": stop, "amount": margin,
            "isTslEnabled": tsl, "unrealizedPnL": {"pnL": pnl, "closeRate": price}}


def test_profit_lock_moves_stop_into_profit_with_trailing():
    from radar.trading import conviction as cv
    st = Store(":memory:")
    c = _LockClient([
        _pos(1, False, 343.91, 338.58, 347.19, 5000, 1550),       # short +31% → tranca
        _pos(2, True, 100.0, 104.0, 95.0, 1000, 80),              # +8% → nada
        _pos(3, True, 100.0, 120.0, 112.0, 1000, 200, tsl=True),  # já em ganho e móvel, melhor que o novo → nada
        _pos(4, True, 100.0, 120.0, 105.0, 1000, 200, tsl=False), # stop em ganho mas pior → sobe para 110
    ])
    moved = cv.profit_lock_all(st, c, at=0.10, lock=0.5)
    assert len(moved) == 2
    (p1, r1, t1), (p4, r4, t4) = c.updates
    assert p1 == 1 and abs(r1 - (343.91 - 0.5 * (343.91 - 338.58))) < 1e-3 and t1
    assert p4 == 4 and abs(r4 - 110.0) < 1e-9 and t4


class _CapClient(FakeClient):
    """Conta com limite de alavancagem 1x: a ordem a mais de 1x é recusada (assíncrona, como na eToro)."""
    def order_lookup(self, oid):
        if self.orders[int(oid) - 1][3] > 1:
            return {"status": {"id": 4, "errorMessage": "Requested value: 20 exceeds User MaxLeverage setting [1]"}}
        return super().order_lookup(oid)


def test_orb_learns_account_leverage_cap_and_retries(monkeypatch):
    st = _setup(monkeypatch, [("GLD", "ORB", {"mins": 30, "tgt": None}, 0.5)])
    c = _CapClient(np.full(78, 100.0), price=101.0)
    now = datetime.combine(SESSION, time(10, 40), NY)
    assert it.step(st, c, _hist, _up, now=now)["entries"] == 1 and c.orders[0][3] == 20
    assert it.step(st, c, _hist, _up, now=now + timedelta(minutes=1))["entries"] == 1   # recusada → repete a 1x
    assert it.lev_cap(st, "GLD") == 1 and c.orders[1][3] == 1
    assert it.step(st, c, _hist, _up, now=now + timedelta(minutes=2))["entries"] == 0   # já entrou: 1 por dia
