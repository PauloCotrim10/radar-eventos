from datetime import date, timedelta

import polars as pl

from radar.trading import market_regime as mr
from radar.trading import trend_follow as tf

UP = [600 + i for i in range(80)]          # SPY em subida limpa
DOWN = [700 - i for i in range(80)]
FLAT = [700 - i for i in range(60)] + [640.0] * 20   # queda e depois parado: MM20 ainda a descer → LATERAL


def test_long_needs_uptrend_and_positive_day_of_half_percent():
    assert mr.evaluate(UP, UP[-1] * 1.006).allows("long")[0]                 # ALTA e +0,6%
    ok, why = mr.evaluate(UP, UP[-1] * 1.002).allows("long")                 # ALTA mas só +0,2%: rali fraco
    assert not ok and "+0.5%" in why
    ok, why = mr.evaluate(FLAT, FLAT[-1] * 1.01).allows("long")              # +1% mas mercado LATERAL
    assert not ok and "ALTA" in why
    assert not mr.evaluate(DOWN, DOWN[-1] * 1.01).allows("long")[0]


def test_short_mirror():
    assert mr.evaluate(DOWN, DOWN[-1] * 0.99).allows("short")[0]             # BAIXA e −1%
    assert not mr.evaluate(DOWN, DOWN[-1] * 0.997).allows("short")[0]        # só −0,3%
    assert not mr.evaluate(UP, UP[-1] * 0.99).allows("short")[0]             # mercado em ALTA


def test_missing_data_blocks_and_disabled_allows():
    assert not mr.evaluate([], 700).allows("long")[0]
    assert not mr.evaluate(UP, None).allows("long")[0]
    assert mr.evaluate(UP, UP[-1] * 0.98, {"enabled": False}).allows("long")[0]
    assert mr.evaluate(FLAT, FLAT[-1] * 1.006, {"require_trend": False}).allows("long")[0]


def _daily(ticker, closes):
    d0 = date(2026, 8, 1)
    return [{"ticker": ticker, "date": d0 + timedelta(days=i), "open": c, "high": c * 1.01, "low": c * 0.99,
             "close": c, "volume": 1e6} for i, c in enumerate(closes)]


def test_candidates_require_stock_daily_uptrend():
    up = [50 + i * 0.5 for i in range(70)]
    up[-1] = up[-11] * 1.15                                                   # impulso: +15% desde o mínimo de 10
    bounce = [100 - i for i in range(70)]
    bounce[-1] = bounce[-2] * 1.15                                            # ressalto dentro de uma queda diária
    d = pl.DataFrame(_daily("UPP", up) + _daily("BNC", bounce))
    tf.REQUIRE_STOCK_TREND = True
    assert tf.candidates(d)["ticker"].to_list() == ["UPP"]
    tf.REQUIRE_STOCK_TREND = False
    assert set(tf.candidates(d)["ticker"]) == {"UPP", "BNC"}
    tf.REQUIRE_STOCK_TREND = True


def test_dead_zone_blocks_and_closed_market_bypasses():
    """Regra do utilizador 2026-12-02: SPY entre −0,5% e +0,5% → lateral, nenhum trade; mercado fechado → bypass."""
    for chg in (0.004, 0.0, -0.004):
        r = mr.evaluate(UP, UP[-1] * (1 + chg), {"require_trend": False})
        assert not r.allows("long")[0] and not r.allows("short")[0]
        assert "lateral" in r.allows("long")[1]
    r = mr.evaluate(UP, UP[-1] * 0.994, {"require_trend": False})        # −0,6% → só shorts
    assert r.allows("short")[0] and not r.allows("long")[0]
    r = mr.evaluate(UP, UP[-1] * 1.01)
    r = mr.evaluate(UP, UP[-1] * 1.001)                                   # lateral, mas mercado fechado
    r.closed = True
    assert r.allows("long")[0] and "bypass" in r.allows("long")[1]        # fora de horas: a regra não se aplica


def test_247_check_respects_market():
    from radar.core.store import Store
    st = Store(":memory:")
    blocked = mr.evaluate(UP, UP[-1] * 1.001)
    assert tf.check_247(st, client=None, symbols=["BTC"], bars_fn=None, market=blocked) == []
