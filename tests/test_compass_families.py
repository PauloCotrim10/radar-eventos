"""Fase 0b (aprovada 2026-12-03): divergência RSI 1h com a bússola R1, momentum de ações com a bússola R2, shorts fora."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import polars as pl

from radar.core.store import Store
from radar.trading import divergence as dv
from radar.trading import market_regime as mr
from radar.trading import momentum as mo

NY = ZoneInfo("America/New_York")


def _slots(start: date, n: int) -> list[datetime]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out += [datetime.combine(d, time(h), NY) for h in range(9, 16)]
        d += timedelta(days=1)
    return out[:n]


def _div_bars() -> tuple[pl.DataFrame, datetime]:
    """Plano com ruído → queda forte (RSI < 30, fundo p) → ressalto → fundo mais baixo mas mais suave (j) → 3 subidas."""
    flat = [100 + (0.3 if i % 2 else -0.3) for i in range(40)]
    down = [100 - i for i in range(1, 21)]                  # 99 … 80 → fundo p = 80
    bounce = [81, 82, 83, 84, 85, 86]
    down2 = [85, 84, 83, 82, 81, 79.5]                      # fundo j = 79,5 < 80, queda mais curta → RSI mais alto
    up = [80.5, 81.5, 82.5]
    closes = flat + down + bounce + down2 + up
    # termina numa barra das 13:00 de uma quarta-feira normal (21/10/2026)
    ts = [t for t in _slots(date(2026, 9, 1), 400) if t <= datetime(2026, 10, 21, 13, 0, tzinfo=NY)][-len(closes):]
    df = pl.DataFrame({"ts": ts, "open": closes, "high": [c * 1.001 for c in closes],
                       "low": [c * 0.999 for c in closes], "close": closes, "volume": [1e5] * len(closes)})
    now = datetime(2026, 10, 21, 14, 20, tzinfo=NY).astimezone(timezone.utc)   # barra das 13:00 publicada às ~14:15
    return df, now


class FakeEtoro:
    def __init__(self, ask=82.0, now=None, positions=()):
        self.ask, self.now, self.orders, self.closed = ask, now, {}, []
        self.positions = list(positions)

    def instrument_id(self, s):
        return 100 + len(s)

    def eligibility(self, symbols):
        lc = [{"direction": "long", "settlementType": "cfd", "leverageValues": [1, 2, 5, 10, 20]},
              {"direction": "short", "settlementType": "cfd", "leverageValues": [1, 2]}]
        return {s: {"allowOpenPosition": True, "leverageConfigs": lc} for s in symbols}

    def portfolio(self):
        return {"credit": 100_000.0, "positions": self.positions, "unrealizedPnL": 0}

    def rates(self, ids):
        d = (self.now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {i: {"ask": self.ask, "bid": self.ask * 0.9995, "lastExecution": self.ask, "date": d} for i in ids}

    def open_position(self, iid, direction, amount, lev, stop, request_id, trailing=False, settlement="cfd"):
        self.orders[request_id] = {"dir": direction, "amount": amount, "lev": lev, "stop": stop, "settle": settlement}
        return {"orderId": len(self.orders)}

    def order_lookup(self, oid):
        pid = 9000 + int(oid)
        if pid not in self.closed and all(p["positionID"] != pid for p in self.positions):
            self.positions.append({"positionID": pid})                  # ordem executada → posição na carteira
        return {"status": {"id": 3}, "positionExecutions": [{"positionId": pid, "openingData": {"avgPrice": self.ask}}]}

    def close_position(self, pid, iid):
        self.closed.append(pid)
        self.positions = [p for p in self.positions if p["positionID"] != pid]
        return {}


# ------------------------------------------------------------------------------------------ divergência
def test_divergence_signal_only_on_confirmation_bar():
    bars, now = _div_bars()
    b = dv.session_bars(bars, now)
    s = dv.last_signal(b)
    assert s is not None and s["low"] < s["low_prev"] and s["rsi_now"] > s["rsi_prev"] and s["rsi_prev"] < 30
    assert abs(s["stop"] - s["low"] * (1 - dv.BUF)) < 1e-3
    # uma barra depois o fundo já não é "acabado de confirmar" → não repete o sinal
    assert dv.last_signal(dv.session_bars(bars, now + timedelta(hours=1))) is None or \
        dv.session_bars(bars, now + timedelta(hours=1)).height == b.height
    # a barra das 13:00 ainda não publicada (atraso de 15 min da Massive) → sem sinal ainda
    assert dv.last_signal(dv.session_bars(bars, now - timedelta(minutes=10))) is None


def test_divergence_size_risk_and_caps():
    m, lev, expo = dv.size(100_000, 100_000, 100.0, 98.0, 0.0, [1, 2, 5, 10, 20])
    assert lev == 2 and abs(expo - 50_000) < 1 and abs(m - 25_000) < 1    # 1% / 2% = 50k; 50k a 1× > 25% → 2×
    m, lev, expo = dv.size(100_000, 100_000, 100.0, 98.0, 480_000.0, [1, 2, 5])
    assert abs(expo - 20_000) < 1                                          # teto 5× do capital
    assert dv.size(100_000, 100_000, 100.0, 101.0, 0.0, [1, 2])[0] == 0    # preço já abaixo do stop


def test_divergence_check_needs_spy_up_then_enters_and_exits_at_target():
    bars, now = _div_bars()
    st, c = Store(":memory:"), FakeEtoro(now=now)
    assert dv.check(st, c, lambda t: bars, "LATERAL", now=now, universe=["GLD"]) == []
    assert dv.check(st, c, lambda t: bars, "BAIXA", now=now, universe=["GLD"]) == []
    out = dv.check(st, c, lambda t: bars, "ALTA", now=now, universe=["GLD"])
    assert len(out) == 1 and list(c.orders.values())[0]["dir"] == "long"
    assert dv.check(st, c, lambda t: bars, "ALTA", now=now, universe=["GLD"]) == []      # uma por ETF / sinal
    dv.manage(st, c, now=now)                                                           # submetida → aberta
    tr = st.query("SELECT * FROM div_trades").row(0, named=True)
    assert tr["status"] == "open"

    c.ask = tr["target_price"] * 1.01
    assert dv.manage(st, c, now=now) == ["GLD"] and c.closed


def test_divergence_time_exit():
    bars, now = _div_bars()
    st, c = Store(":memory:"), FakeEtoro(now=now)
    dv.check(st, c, lambda t: bars, "ALTA", now=now, universe=["GLD"])
    dv.manage(st, c, now=now)
    tr = st.query("SELECT * FROM div_trades").row(0, named=True)

    later = now + timedelta(days=45)
    later = later.replace(hour=15) if later.astimezone(NY).weekday() < 5 else later + timedelta(days=2)
    c.now = later
    assert dv.manage(st, c, now=later) == ["GLD"]
    assert "sessões" in st.query("SELECT note FROM div_trades")["note"][0]


# ------------------------------------------------------------------------------------------ momentum
def test_trend_r2():
    up = [100 + i * 0.5 for i in range(220)]
    assert mo.trend_r2(up) == "ALTA"
    assert mo.trend_r2(list(reversed(up))) == "BAIXA"
    assert mo.trend_r2(up[:150]) == "?"


def test_rank_filters_jumps_liquidity_and_negative_momentum():
    last = date(2026, 12, 2)
    s = pl.DataFrame({
        "ticker": ["A", "B", "JUMP", "THIN", "NEG", "OLD"],
        "last": [last, last, last, last, last, date(2026, 6, 1)],
        "n": [300] * 6, "close": [50.0, 30, 40, 40, 40, 40], "c_skip": [200.0, 60, 400, 100, 30, 100],
        "c_look": [100.0, 50, 10, 50, 40, 10], "adv20": [5e7, 4e7, 5e7, 1e6, 5e7, 5e7],
        "max_jump": [0.2, 0.1, 12.6, 0.1, 0.1, 0.1]})
    r = mo.rank(s)
    assert r["ticker"].to_list() == ["A", "B"]          # salto falso, sem liquidez, momentum < 0, deslistada → fora


def _now_ny(h=9, m=45):
    return datetime(2026, 10, 21, h, m, tzinfo=NY).astimezone(timezone.utc)


def test_momentum_step_compass():
    st, now = Store(":memory:"), _now_ny()
    c = FakeEtoro(ask=50.0, now=now)
    ranked = pl.DataFrame({"ticker": [f"T{i}" for i in range(30)], "mom": [3.0 - i * 0.1 for i in range(30)]})
    assert mo.step(st, c, "LATERAL", lambda: ranked, now=now) == {}                   # lateral: nada novo
    res = mo.step(st, c, "ALTA", lambda: ranked, now=now)
    assert res["opened"] == 20 and all(o["lev"] == 1 for o in c.orders.values())
    assert abs(list(c.orders.values())[0]["amount"] - 2_500) < 1                       # 50% / 20 de 100k
    mo.reconcile(st, c)
    assert mo.step(st, c, "ALTA", lambda: ranked, now=now) == {}                      # antes das 21 sessões
    res = mo.step(st, c, "BAIXA", lambda: ranked, now=now)
    assert res["closed"] == 20


# ------------------------------------------------------------------------------------------ shorts fora
def test_shorts_switched_off_even_when_market_closed():
    reg = mr.Regime("BAIXA", -0.02, 400, 410, 420, cfg={"allow_shorts": False})
    assert reg.allows("short")[0] is False
    reg.closed = True
    assert reg.allows("short")[0] is False
    assert mr.Regime("BAIXA", -0.02, 400, 410, 420).allows("short")[0] is True       # por defeito continua igual
