"""Camada técnica: universo point-in-time, causalidade das features, plugins (golden), política e backtest."""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl
import pytest
import yaml

from radar.technical import backtest as bt
from radar.technical import plugins as pg
from radar.technical import universe as un
from radar.technical.features import add_features, pivots, weekly_bars
from radar.technical.policy import PolicyError, load


def bdays(n, start=date(2024, 1, 1)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def bars(ticker, closes, start=date(2024, 1, 1), spread=0.01, vol=1e6):
    ds = bdays(len(closes), start)
    return pl.DataFrame([{"ticker": ticker, "date": d, "open": c, "high": c * (1 + spread), "low": c * (1 - spread),
                          "close": c, "volume": vol} for d, c in zip(ds, closes)])


# ------------------------------------------------------------------------------------------ universo
HTML = """<table id="changes"><tr><th>Effective Date</th><th>Added</th><th>x</th><th>Removed</th><th>y</th><th>Reason</th></tr>
<tr><td rowspan="2">March 18, 2024</td><td>NEW</td><td>New Co<sup>[1]</sup></td><td>OLD</td><td>Old Co</td><td>cap</td></tr>
<tr><td>NEW2</td><td>New 2</td><td></td><td></td><td>spin</td></tr>
<tr><td>June 3, 2025</td><td></td><td></td><td>NEW2</td><td>N2</td><td>acq</td></tr></table>"""


def test_universe_changes_rowspan_and_membership():
    ch = un.parse_changes(HTML)
    assert ch.height == 3 and ch["date"].to_list()[1] == date(2024, 3, 18) and ch["added"][1] == "NEW2"
    m = un.build_membership(["AAA", "NEW"], ch, date(2023, 1, 2), date(2026, 1, 1))
    assert un.members_on(m, date(2024, 3, 15)) == ["AAA", "OLD"]
    assert un.members_on(m, date(2024, 3, 18)) == ["AAA", "NEW", "NEW2"]
    assert un.members_on(m, date(2025, 6, 3)) == ["AAA", "NEW"]
    assert un.alias_to_prices(pl.DataFrame({"ticker": ["BRK.B"]}), {"BRKB"})["ticker"][0] == "BRKB"


# ------------------------------------------------------------------------------------------ causalidade
def test_features_do_not_use_future_bars():
    import math
    closes = [100 + 10 * math.sin(i / 7) + i * 0.1 for i in range(320)]
    full = pivots(add_features(bars("X", closes)))
    cut = pivots(add_features(bars("X", closes[:250])))
    cols = ["sma50", "sma200", "ema21", "atr14", "rsi2", "prior_high20", "mom_12_1", "range30", "piv_low", "piv_high"]
    a = full.head(250).select(cols)
    b = cut.select(cols)
    assert a.equals(b)        # cortar o futuro não muda nada no passado
    # prior_high20 não inclui a barra atual
    r = full.row(100, named=True)
    assert r["prior_high20"] == pytest.approx(full.slice(80, 20)["high"].max())


def test_weekly_bars_only_complete_weeks():
    d = bars("X", [10.0] * 12, start=date(2024, 1, 1))          # 2024-01-01 (seg) → 2024-01-16 (ter)
    cal = bdays(15, date(2024, 1, 1))                            # calendário: semana de 15/01 acaba a 19/01
    w = weekly_bars(d, cal)
    assert w["week_end"].to_list() == [date(2024, 1, 5), date(2024, 1, 12)]   # semana em curso fica de fora


# ------------------------------------------------------------------------------------------ plugins (golden)
def test_high_20d_golden():
    closes = [100.0] * 60 + [110.0]
    f = add_features(bars("X", closes)).with_columns(in_universe=pl.lit(True))
    s = pg.ta007_high_20d(f)
    assert s.height == 1 and s["date"][0] == bdays(61)[-1]
    r = s.row(0, named=True)
    assert r["stop"] == pytest.approx(110 - 2 * f["atr14"][-1]) and r["exit_below"] == "sma20"


def test_rsi2_needs_long_trend_and_regime_filter():
    up = [50 + i * 0.5 for i in range(230)] + [164.0, 158.0, 150.0]
    f = add_features(bars("X", up)).with_columns(in_universe=pl.lit(True))
    s = pg.ta046_rsi2(f)
    assert s.height >= 1 and s["date"].max() == bdays(233)[-1]
    reg = pl.DataFrame({"date": s["date"], "bull": [False] * s.height, "high_vol": [True] * s.height})
    assert pg.ta099_regime_filter(s, reg).is_empty()            # baixa + vol alta → caixa


# ------------------------------------------------------------------------------------------ política
def test_policy_sizing_and_guards(tmp_path):
    p = load()
    assert p.raw["execution"]["demo_order_writes"] is False and not p.risk["short_selling_enabled"]
    # 0,25% de 100 000 = $250 de risco; stop a $5 → 50 ações; teto 5% = $5 000 → 50 ações a $100
    assert p.size(100_000, 100, 95) == 50
    assert p.size(100_000, 100, 99) == 50          # pelo risco seriam 250 → limitado a 5%
    assert p.size(100_000, 100, 100) == 0 and p.size(100_000, 100, 101) == 0
    assert p.risk_multiplier(0.05) == 1.0 and p.risk_multiplier(0.07) == 0.5 and p.risk_multiplier(0.09) is None
    raw = yaml.safe_load(open("config/trading_policy.yaml", encoding="utf-8"))
    for k, v in (("environment", "real"),):
        bad = dict(raw, **{k: v})
        (tmp_path / "p.yaml").write_text(yaml.safe_dump(bad), encoding="utf-8")
        with pytest.raises(PolicyError):
            load(tmp_path / "p.yaml")
    bad = dict(raw, execution=dict(raw["execution"], real_trading_allowed=True))
    (tmp_path / "p.yaml").write_text(yaml.safe_dump(bad), encoding="utf-8")
    with pytest.raises(PolicyError):
        load(tmp_path / "p.yaml")


# ------------------------------------------------------------------------------------------ backtest
def _feat(closes, lows=None):
    df = bars("X", closes)
    if lows:
        df = df.with_columns(pl.Series("low", lows))
    return add_features(df).with_columns(in_universe=pl.lit(True))


def _sig(d, stop, target=None, max_hold=5):
    return pl.DataFrame([{"ticker": "X", "date": d, "strategy_id": "T", "version": "0", "family": "MeanReversion",
                          "score": 1.0, "stop": stop, "target": target, "exit_below": None, "exit_above": None,
                          "max_hold": max_hold}], schema=dict(zip(pg.SIGNAL_COLS, [pl.Utf8, pl.Date, pl.Utf8, pl.Utf8,
                          pl.Utf8, pl.Float64, pl.Float64, pl.Float64, pl.Utf8, pl.Utf8, pl.Int32])))


def test_trade_enters_next_open_and_stop_is_worst_case():
    closes = [100.0] * 10
    lows = [99.0] * 10
    lows[6] = 90.0                                   # dia 6 toca o stop
    f = _feat(closes, lows)
    ds = bdays(10)
    o = bt.trade_outcomes(f, _sig(ds[3], stop=95.0, target=200.0), bt.Costs(bps_per_side=0, fee_per_order=0))
    r = o.row(0, named=True)
    assert r["entry_date"] == ds[4] and r["reason"] == "stop" and r["exit_date"] == ds[6]
    assert r["r"] == pytest.approx(-1.0)
    # gap abaixo do stop na abertura de entrada → não entra
    assert bt.trade_outcomes(f, _sig(ds[3], stop=101.0)).is_empty()


def test_portfolio_respects_policy_and_no_same_bar_entry():
    f = _feat([100.0] * 30)
    ds = bdays(30)
    trades, curve = bt.simulate_portfolio(f, _sig(ds[5], stop=95.0, max_hold=3), load(),
                                          bt.Costs(bps_per_side=0, fee_per_order=0))
    t = trades.row(0, named=True)
    assert t["entry_date"] == ds[6] and t["reason"] == "time" and t["exit_date"] == ds[9]
    assert t["shares"] == 44                         # 5% de 88 450 / $100 → 44 (risco $221 / $5 = 44)
    assert curve["positions"].max() == 1


def test_deflated_sharpe_penalises_trials():
    one = bt.deflated_sharpe(0.1, 250, 1)
    many = bt.deflated_sharpe(0.1, 250, 100)
    assert one > many


# ------------------------------------------------------------------------------------------ event-driven
def test_event_public_day_and_trigger():
    from datetime import datetime, timezone

    from radar.technical import events as evm
    ds = bdays(80)
    ev = pl.DataFrame({"ticker": ["X", "X"], "public_time": [
        datetime(ds[59].year, ds[59].month, ds[59].day, 14, 0, tzinfo=timezone.utc),    # antes do fecho → mesmo dia
        datetime(ds[59].year, ds[59].month, ds[59].day, 22, 0, tzinfo=timezone.utc)]})  # depois → dia seguinte
    got = evm.public_day(ev, ds)["date"].to_list()
    assert got == [ds[59], ds[60]]
    closes = [100.0] * 62 + [101.0, 102.0, 106.0] + [106.0] * 15          # rompe no índice 64 (> máx. 5 anteriores)
    f = add_features(bars("X", closes)).with_columns(in_universe=pl.lit(True))
    e = pl.DataFrame({"ticker": ["X"], "date": [ds[60]], "strength": [55.0], "event_id": ["EV_F13F_CONSENSUS"]})
    s = evm.generate(f, e)
    plain = s.filter(pl.col("strategy_id") == "EV_F13F_CONSENSUS")
    trig = s.filter(pl.col("strategy_id") == "EV_F13F_CONSENSUS+TRIG")
    assert plain["date"].to_list() == [ds[60]]
    assert trig["date"].to_list() == [ds[64]]      # 1.º fecho acima da SMA50 e da máxima (high = fecho +1%) das 5 anteriores
    assert (s["stop"] < 106).all() and set(s["family"]) == {"Event"}


def test_broad_universe_control_keeps_bucket():
    from radar.technical.run_events_broad import random_control_bucket
    d = date(2024, 5, 1)
    f = pl.DataFrame({"ticker": ["A", "B", "C"], "date": [d] * 3, "close": [10.0, 20.0, 40.0],
                      "bucket": ["L", "L", "S"], "in_universe": [True, True, True]})
    s = _sig(d, stop=9.0).with_columns(ticker=pl.lit("A"))
    for seed in range(10):
        c = random_control_bucket(f, s, seed)
        assert c["ticker"][0] in ("A", "B")                          # nunca o C (outro escalão)
        k = {"A": 1.0, "B": 2.0}[c["ticker"][0]]
        assert c["stop"][0] == pytest.approx(9.0 * k)                 # mesma distância relativa do stop


# ------------------------------------------------------------------------------------------ estado de mercado
def _noisy(n, drift, seed=1, vol=0.01):
    import random
    rng, c, out = random.Random(seed), 100.0, []
    for _ in range(n):
        c *= 1 + drift + rng.gauss(0, vol)
        out.append(c)
    return out


def test_state_detects_up_down_range_and_scale():
    from radar.technical.state import add_state
    up = add_state(bars("U", _noisy(300, 0.004))).row(-1, named=True)
    dn = add_state(bars("D", _noisy(300, -0.004))).row(-1, named=True)
    flat = add_state(bars("F", [100 + (i % 4) * 0.2 for i in range(300)], spread=0.002)).row(-1, named=True)
    assert up["state_l"] == "UP" and up["state_m"] == "UP" and up["dom_state"] == "UP"
    assert dn["state_l"] == "DOWN" and dn["dom_state"] == "DOWN"
    assert flat["state_s"] == "RANGE" and flat["dom_state"] == "RANGE"
    # escala certa: alta longa e forte, mas os últimos 20 dias de lado → domina a escala longa, curta em RANGE
    closes = _noisy(280, 0.004) + [None] * 0
    tail = [closes[-1] * (1 + (0.001 if i % 2 else -0.001)) for i in range(20)]
    mix = add_state(bars("M", closes + tail)).row(-1, named=True)
    assert mix["state_l"] == "UP" and mix["state_s"] in ("RANGE", "TRANSITION") and mix["dom_scale"] == "l"


def test_state_is_causal_and_filters_signals():
    from radar.technical.state import add_state, filter_by_state, with_prev_state
    closes = _noisy(320, 0.002, seed=3)
    full = add_state(bars("X", closes)).head(260).select("state_s", "state_m", "state_l", "dom_scale")
    cut = add_state(bars("X", closes[:260])).select("state_s", "state_m", "state_l", "dom_scale")
    assert full.equals(cut)
    f = with_prev_state(add_state(bars("X", closes)))
    d_up = f.filter(pl.col("state_l") == "UP")["date"][0]
    d_no = f.filter(pl.col("state_l") != "UP")["date"][-1]
    s = pl.concat([_sig(d_up, 1.0), _sig(d_no, 1.0)]).with_columns(strategy_id=pl.lit("TA029_10W_MA_BOUNCE"))
    out = filter_by_state(s, f)
    assert out["date"].to_list() == [d_up] and out["strategy_id"][0] == "TA029_10W_MA_BOUNCE+STATE"
