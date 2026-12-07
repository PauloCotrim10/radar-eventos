"""Ouro — zonas de suporte + RSI 1h + ciclo + ADR (radar/trading/gold.py)."""

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl

from radar.core.store import Store
from radar.trading import gold as gd

NY = ZoneInfo("America/New_York")


def _bars(closes, spread=0.4):
    """Barras de 1h da sessão (9:00–15:00 NY), 7 por dia útil."""
    ts, d = [], datetime(2026, 1, 5, tzinfo=NY)
    while len(ts) < len(closes):
        if d.weekday() < 5:
            ts += [d.replace(hour=h) for h in range(9, 16)]
        d += timedelta(days=1)
    ts = ts[:len(closes)]
    c = np.array(closes, float)
    o = np.r_[c[0], c[:-1]]
    return pl.DataFrame({"ts": ts, "open": o, "high": np.maximum(o, c) + spread, "low": np.minimum(o, c) - spread, "close": c})


def _uptrend_pullback():
    """Subida longa, um fundo, nova subida e recuo até esse fundo nas últimas barras."""
    up = list(100 + np.arange(560) * 0.05)                     # 80 dias a subir
    dip = list(np.linspace(up[-1], up[-1] - 3, 21))            # fundo
    rally = list(np.linspace(dip[-1], dip[-1] + 4, 35))
    back = list(np.linspace(rally[-1], dip[-1] + 0.1, 28))     # volta ao fundo
    return up + dip + rally + back


def test_analyze_none_with_few_bars():
    assert gd.analyze(_bars([100 + i * 0.1 for i in range(50)])) is None


def test_analyze_uptrend_fields_and_signal_logic():
    a = gd.analyze(_bars(_uptrend_pullback()))
    assert a is not None and a["trend"] == "ALTA"
    assert a["adr"] > 0 and 0 <= a["cycle"] <= 100 and 0 <= a["rsi"] <= 100
    assert a["stop"] < a["close"] < a["target"]
    assert a["signal"] == all(a["conds"].values())
    assert a["lev_plan"] in (5, 10, 20) and a["certainty"] == gd.certainty(a["target_adr"])[0]
    assert a["cycle"] <= 25 and a["rsi"] <= 40                  # recuo forte até ao fundo


def test_downtrend_never_signals():
    down = list(200 - np.arange(700) * 0.05)
    a = gd.analyze(_bars(down))
    assert a["trend"] == "BAIXA" and not a["signal"]


def test_size_five_times_capital():
    levs = [1, 2, 5, 10, 20, 30, 50, 100]
    m, lv, ex = gd.size(100_000, 100_000, 0.02, 20, levs)
    assert lv == 20 and abs(ex - 500_000) < 1 and abs(m - 25_000) < 1          # 5× o capital, margem 25%
    m, lv, ex = gd.size(100_000, 100_000, 0.02, 10, levs)
    assert lv == 10 and abs(m - 50_000) < 1
    m, lv, ex = gd.size(100_000, 60_000, 0.02, 5, levs)                          # 5x pedia 100k de margem
    assert lv == 10 and abs(ex - 500_000) < 1                                    # sobe para 10x (50k cabe)
    m, lv, ex = gd.size(100_000, 10_000, 0.02, 10, levs)                         # nem a 20x cabe
    assert lv == 20 and ex < 500_000 and m <= 10_000
    assert gd.size(100_000, 50_000, 0.02, 10, [1, 2]) == (0.0, 0, 0.0)           # nunca abaixo de 5x


def test_certainty_tiers():
    assert gd.certainty(0.3) == (0.85, 20)
    assert gd.certainty(0.7) == (0.75, 10)
    assert gd.certainty(1.5) == (0.70, 5)


def test_fib_and_liquidity():
    d = pl.DataFrame({"high": [10.0, 12, 15, 14, 13], "low": [8.0, 9, 11, 12, 11]})
    f = gd.fib_levels(d, "ALTA")
    assert f["swing"] == "subida" and abs(f["ret 50.0%"] - 11.5) < 1e-9 and abs(f["ext 161.8%"] - (8 + 1.618 * 7)) < 1e-9
    liq = gd.liquidity([(None, 100.0, "1h"), (None, 100.05, "1h"), (None, 103.0, "1h")], adr=1.0)
    assert liq == [(100.025, 2)]


class _FakeClient:
    def instrument_id(self, s):
        return 18

    def candles(self, iid, interval, n):
        t0 = datetime(2026, 4, 1, tzinfo=timezone.utc)
        return [{"fromDate": (t0 + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M:%SZ"), "open": 4000.0, "high": 4010.0,
                 "low": 3990.0, "close": 4005.0} for i in range(n)]


def test_refresh_writes_tables():
    st = Store(":memory:")
    bars = _bars(_uptrend_pullback())
    now = bars["ts"][-1].astimezone(timezone.utc) + timedelta(hours=2)
    res = gd.refresh(st, lambda t: bars, _FakeClient(), now=now)
    assert res["ok"] and res["ratio"] and res["levels"] > 0
    assert st.query("SELECT * FROM gold_state").height >= 10
    lv = st.query("SELECT * FROM gold_levels")
    assert {"suporte", "referência"} <= set(lv["tipo"]) and lv["ouro"].is_not_null().all()
    assert st.query("SELECT * FROM gold_bars").height == 160


def test_check_does_nothing_when_market_closed():
    st = Store(":memory:")
    sat = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
    assert gd.check(st, _FakeClient(), lambda t: _bars(_uptrend_pullback()), now=sat) is None
    assert date(2026, 12, 5).weekday() == 5


def test_excluded_pnl_open_and_closed():
    st = Store(":memory:")
    gd.ensure(st)
    t0 = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)
    st.execute("INSERT INTO gold_trades (trade_id, status, position_id, entry_fill, ref_price, stop_price, exposure, "
               "opened_at) VALUES ('a', 'open', '11', 4000, 4000, 3930, 500000, ?), "
               "('b', 'closed', '12', 4000, 4000, 3930, 500000, ?)", [t0, t0])
    total, ids = gd.excluded_pnl(st, [{"positionID": 11, "unrealizedPnL": {"pnL": 1234.0}}], t0 - timedelta(days=1))
    assert ids == {"11", "12"}
    assert abs(total - (1234.0 + 500000 * (3930 / 4000 - 1))) < 1e-6           # fechada sem preço → stop
