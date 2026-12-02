"""Seguimento de tendência: candidatas em impulso (incl. IPOs), gatilho de 4h, risco 1%, stop móvel, erros por ticker."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import polars as pl
import pytest

from radar.core.store import Store
from radar.trading import trend_follow as tf

NOW = datetime(2026, 12, 1, 17, 5, tzinfo=timezone.utc)      # terça 12:05 NY


def _daily(t, closes, vol=5e5, last_vol=None):
    rows, d = [], date(2026, 9, 1)
    for i, c in enumerate(closes):
        while d.weekday() >= 5:
            d += timedelta(days=1)
        v = last_vol if (last_vol and i == len(closes) - 1) else vol
        rows.append({"ticker": t, "date": d, "open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": v})
        d += timedelta(days=1)
    return rows


def test_candidates_momentum_ipo_and_trend():
    be = [180 - i for i in range(30)] + [150, 152, 160, 175, 192]           # queda e depois arranque (como a BE)
    ipo = [100, 95, 90, 85, 82, 83, 86, 92, 99, 106, 107]                    # 11 sessões (como a ANT)
    flat = [50.0] * 40
    dn = [150 - i for i in range(35)] + [118, 120, 125, 130, 133]            # ressalto em tendência de BAIXA
    df = pl.DataFrame(_daily("BE", be, last_vol=2e6) + _daily("ANT", ipo, vol=3e6) + _daily("FLAT", flat, vol=1e6)
                      + _daily("DN", dn) + _daily("NEW", [10, 12, 14]))
    trends = pl.DataFrame({"ticker": ["BE", "DN"], "trend": ["LATERAL", "BAIXA"]})
    tf.REQUIRE_STOCK_TREND = True                               # 2026-12-02: arranque dentro de queda diária → fora
    assert set(tf.candidates(df, trends)["ticker"]) == {"ANT"}  # a BE ainda abaixo da MM20 diária a descer
    tf.REQUIRE_STOCK_TREND = False
    c = tf.candidates(df, trends)
    assert set(c["ticker"]) == {"BE", "ANT"}                    # sem impulso / em BAIXA / < 5 sessões → fora
    small = tf.candidates(df, trends, caps={"BE": 3e10, "ANT": 5e8})
    assert set(small["ticker"]) == {"BE"}                       # capitalização < $2 mil M → fora (micro caps)
    assert c["ticker"][0] == "BE"                               # mais forte (subida × volume relativo)
    tf.REQUIRE_STOCK_TREND = True


def _hourly(closes, end=datetime(2026, 12, 1, 12)):
    slots, d = [], end - timedelta(hours=1)
    while len(slots) < len(closes):
        if d.weekday() < 5 and 4 <= d.hour < 20:
            slots.append(d)
        d -= timedelta(hours=1)
    rows = [{"ts": t, "open": c, "high": c, "low": c, "close": c, "volume": 1.0} for t, c in zip(reversed(slots), closes)]
    return pl.DataFrame(rows).with_columns(pl.col("ts").dt.replace_time_zone("America/New_York"))


def test_trigger_4h():
    up = _hourly([100 + i * 0.5 for i in range(16 * 6)])
    ok, c4, ma = tf.trigger_4h(up, NOW)
    assert ok and c4 > ma
    down = _hourly([200 - i * 0.5 for i in range(16 * 6)])
    assert not tf.trigger_4h(down, NOW)[0]


class Fake:
    def __init__(self, fail=()):
        self.orders, self.fail, self.positions = {}, set(fail), {}

    def instrument_id(self, s):
        return 10 + len(s)

    def eligibility(self, symbols):
        lc = [{"direction": "long", "settlementType": "cfd", "leverageValues": [2]}]
        return {s: {"allowOpenPosition": True, "leverageConfigs": lc} for s in symbols}

    def portfolio(self):
        return {"credit": 88_450.0, "positions": [], "unrealizedPnL": 0}

    def rates(self, ids):
        return {i: {"ask": 100.0, "bid": 99.95, "lastExecution": 100.0, "date": "2026-12-01T17:04:00Z"} for i in ids}

    def open_position(self, iid, direction, amount, lev, stop, request_id, trailing=False, settlement="cfd"):
        if any(request_id.startswith(f"tf|{t}|") for t in self.fail):
            raise RuntimeError("etoro: 400 recusado")
        self.orders[request_id] = (direction, amount, lev, stop, trailing)
        return {"orderId": 1}


def test_check_enters_with_1pct_risk_and_moves_on_after_rejection():
    st, c, msgs = Store(":memory:"), Fake(fail={"AAA"}), []
    tf.arm(st, pl.DataFrame({"ticker": ["AAA", "BBB"], "date": [date(2026, 11, 30)] * 2, "close": [100.0] * 2,
                             "run10": [0.3, 0.2], "rvol": [2.0, 1.5], "adv20": [5e7] * 2, "sessions": [30, 30],
                             "trend": ["LATERAL", "ALTA"], "score": [0.6, 0.3]}), date(2026, 12, 1))
    up = _hourly([90 + i * 0.3 for i in range(16 * 6)])
    out = tf.check(st, c, lambda t: up, gainers_fn=lambda: ["CCC"], now=NOW, notify=msgs.append)
    assert {o["ticker"] for o in out} == {"BBB", "CCC"}          # AAA recusada → passa às seguintes
    d, amount, lev, stop, trailing = c.orders["tf|BBB|2026-12-01"]
    assert d == "long" and lev == 2 and trailing and amount == pytest.approx(88_450 * 0.70 * 0.005 / (2 * 0.10), abs=0.01)   # 0,5% sobre a caixa acima da reserva de 30%
    assert stop == pytest.approx(90.0)
    assert st.one("SELECT status FROM tf_trades WHERE ticker = 'AAA'")[0] == "rejected"
    assert any("recusado" in m for m in msgs) and any("maiores subidas" in m for m in msgs)
    assert tf.check(st, c, lambda t: up, now=NOW) == []          # uma entrada por ticker e sessão
