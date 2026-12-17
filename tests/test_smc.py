"""SMC do Justin Bennett (radar/trading/smc.py): CHoCH 1h → pullback 62–79% → vela forte de 15 min."""

from datetime import datetime, timedelta, timezone

import numpy as np

from radar.core.store import Store
from radar.trading import smc

T0 = datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc)


def _path(final_push: float = 1.2) -> np.ndarray:
    """Fechos de 15 min: queda em ziguezague, rali que parte o último topo (CHoCH), pullback à zona, vela forte."""
    down = [110 - 10 * i / 192 + 1.5 * np.sin(i / 32 * 2 * np.pi) for i in range(192)]       # 48 h de queda
    up = list(np.linspace(down[-1], 107, 48))                                                  # 12 h de rali
    leg_lo = min(down[-40:] + up)
    pb = list(np.linspace(107, 107 - 0.70 * (107 - leg_lo), 32))                               # 8 h de pullback
    flat = [pb[-1] + 0.03 * np.sin(i) for i in range(24)]
    return np.array(down + up + pb + flat + [flat[-1] + final_push])


def _rows(closes: np.ndarray, minutes: int = 15) -> list[dict]:
    o = np.r_[closes[0], closes[:-1]]
    return [{"fromDate": (T0 + timedelta(minutes=minutes * i)).strftime("%Y-%m-%dT%H:%M:%SZ"), "open": float(a),
             "high": float(max(a, b) + 0.02), "low": float(min(a, b) - 0.02), "close": float(b)}
            for i, (a, b) in enumerate(zip(o, closes))]


def _hourly(rows15: list[dict]) -> list[dict]:
    out = []
    for i in range(0, len(rows15) - 3, 4):
        g = rows15[i:i + 4]
        out.append({"fromDate": g[0]["fromDate"], "open": g[0]["open"], "high": max(r["high"] for r in g),
                    "low": min(r["low"] for r in g), "close": g[-1]["close"]})
    return out


def _bars(closes):
    r15 = _rows(closes)
    now = T0 + timedelta(minutes=15 * len(r15) + 1)
    return smc.to_bars(_hourly(r15), 60, now), smc.to_bars(r15, 15, now), now


def test_long_signal_after_choch_pullback_and_strong_candle():
    H, T, _ = _bars(_path())
    s = smc.analyze(H, T)
    assert s["long"]["nivel"] == 3, s["long"]
    sig = s["long"]
    assert sig["stop"] < sig["entry"] < sig["target"]
    assert abs((sig["target"] - sig["entry"]) - 3 * (sig["entry"] - sig["stop"])) < 1e-9


def test_without_strong_candle_it_waits_in_pullback():
    H, T, _ = _bars(_path(final_push=0.01))
    s = smc.analyze(H, T)["long"]
    assert s["nivel"] == 2 and s["zona_de"] < s["zona_ate"]


def test_short_is_the_mirror():
    H, T, _ = _bars(200 - _path())
    s = smc.analyze(H, T)["short"]
    assert s["nivel"] == 3 and s["target"] < s["entry"] < s["stop"]


def test_size_risks_half_percent_and_caps_exposure():
    m, lev, expo = smc.size(100_000, 100_000, 100.0, 99.0, [1, 5, 20])
    assert lev == 20 and abs(expo - 50_000) < 1                 # 0,5% / 1% de stop = 0,5× capital
    m, lev, expo = smc.size(100_000, 100_000, 100.0, 99.99, [1, 5, 20])
    assert abs(expo - 200_000) < 1                              # stop curtíssimo → limitado a 2× capital


class FakeClient:
    def __init__(self, closes):
        self.r15 = _rows(closes)
        self.orders, self.closed = [], []
        self.price = float(closes[-1])

    def instrument_id(self, s):
        return 1 if s == "EURUSD" else None

    def rates(self, ids):
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        return {i: {"bid": self.price, "ask": self.price + 0.001, "date": now} for i in ids}

    def candles(self, iid, interval, n):
        return _hourly(self.r15) if interval == "OneHour" else self.r15

    def eligibility(self, syms):
        return {s: {"allowOpenPosition": True, "leverageConfigs": [{"direction": d, "settlementType": "cfd",
                                                                     "leverageValues": [1, 5, 20]} for d in ("long", "short")]}
                for s in syms}

    def portfolio(self):
        return {"credit": 100_000, "positions": [{"positionID": 900 + i} for i in range(1, len(self.orders) + 1)]}

    def open_position(self, iid, side, amount, lev, stop, **kw):
        self.orders.append((iid, side, amount, lev, stop))
        return {"orderId": len(self.orders)}

    def order_lookup(self, oid):
        return {"status": {"id": 3}, "positionExecutions": [{"positionId": 900 + int(oid), "openingData": {"avgPrice": self.price}}]}

    def close_position(self, pid, iid):
        self.closed.append(pid)


def test_step_opens_once_and_marks_checkbox(monkeypatch):
    monkeypatch.setattr(smc, "quote_ok", lambda q, now: q.get("ask"))
    smc._H_CACHE.clear()
    st = Store(":memory:")
    closes = _path()
    c = FakeClient(closes)
    now = T0 + timedelta(minutes=15 * len(closes) + 1)
    out = smc.step(st, c, now=now)
    assert out["entries"] == 1 and c.orders[0][1] == "long"
    row = st.query("SELECT * FROM smc_state WHERE ticker = 'EURUSD' AND side = 'long'").row(0, named=True)
    assert row["nivel"] == 3 and row["posicao_aberta"] is True
    assert smc.step(st, c, now=now + timedelta(minutes=1))["entries"] == 0       # mesmo sinal não abre duas vezes
    assert st.one("SELECT status FROM smc_trades")[0] == "open"
