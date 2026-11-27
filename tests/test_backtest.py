"""Dia 3 — motor do backtest (dados sintéticos)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import polars as pl
import pytest

from radar.backtest import data, engine, signals

D0 = date(2024, 1, 1)


def sessions(n, start=D0):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def px_frame(series: dict[str, list[float]], days, volume=1e6):
    rows = [{"ticker": t, "date": days[i], "close": c, "volume": volume}
            for t, closes in series.items() for i, c in enumerate(closes)]
    return engine.prepare_prices(pl.DataFrame(rows))


def sig(ticker, when: datetime, direction="bull", strategy="insiders", strength=60.0, sid=None):
    return {"sid": sid or f"{ticker}{when.isoformat()}{strategy}", "ticker": ticker, "strategy": strategy,
            "sub_type": None, "event_type": "x", "direction": direction, "strength": strength, "confidence": 0.5,
            "public_time": when}


def sigs(rows):
    return pl.DataFrame(rows, schema=signals.SIG_SCHEMA)


def utc(d: date, h=0, m=0):
    return datetime(d.year, d.month, d.day, h, m, tzinfo=timezone.utc)


def test_entry_min_date_rules():
    d = date(2024, 3, 5)  # NY em EST: 15:30 NY = 20:30 UTC
    s = engine.entry_min_date(sigs([sig("A", utc(d, 14, 0)), sig("A", utc(d, 20, 45)), sig("A", utc(d, 0, 0))]))
    assert s["min_date"].to_list() == [d, d + timedelta(days=1), d + timedelta(days=1)]


def test_event_returns_costs_benchmarks_delisted_and_incomplete():
    days = sessions(40)
    up = [100 * 1.01 ** i for i in range(40)]
    spy = [100.0] * 40
    dead = [50.0] * 25  # deslistada ao fim de 25 sessões
    px = px_frame({"UP": up, "SPY": spy, "IWM": spy, "DEAD": dead}, days, volume=1e6)
    ev = engine.event_returns(sigs([
        sig("UP", utc(days[21], 15)),                    # entra no fecho de days[21] (idx 21)
        sig("UP", utc(days[21], 15), direction="bear", sid="b"),
        sig("DEAD", utc(days[21], 15)),
        sig("UP", utc(days[30], 15), sid="late"),        # 20 sessões ainda não passaram
    ]), px, {"UP": "small"}, horizons=(5, 20))
    up_bull = ev.filter((pl.col("ticker") == "UP") & (pl.col("direction") == "bull") & (pl.col("sid") != "late")).row(0, named=True)
    assert up_bull["entry_date"] == days[21]
    assert up_bull["ret_5"] == pytest.approx(1.01 ** 5 - 1)
    assert up_bull["liq"] == "L" and up_bull["cost"] == 0.001  # ~$100M/dia → 10 pb
    assert up_bull["abn_spy_5"] == pytest.approx(1.01 ** 5 - 1 - 0.001)  # SPY plano
    assert up_bull["abn_hedge_5"] == up_bull["abn_spy_5"]  # liquidez L → coberto com SPY
    bear = ev.filter(pl.col("sid") == "b").row(0, named=True)
    assert bear["abn_spy_5"] == pytest.approx(-(1.01 ** 5 - 1) - 0.001 - 0.01 * 5 / 252)  # + empréstimo (L: 1%/ano)
    dead_r = ev.filter(pl.col("ticker") == "DEAD").row(0, named=True)
    assert dead_r["exit_date_20"] == days[24] and dead_r["ret_20"] == 0  # sai no último preço
    late = ev.filter(pl.col("sid") == "late").row(0, named=True)
    assert late["ret_5"] is not None and late["ret_20"] is None  # horizonte por acabar


def test_unadjusted_price_filter_and_short_minimum():
    days = sessions(40)
    # PENNY: preço real $0,50; reverse split 1:100 no dia 30 → os preços ajustados ANTES aparecem como $50
    rows = [{"ticker": "PENNY", "date": d, "close": 50.0, "volume": 1e6} for d in days] + \
           [{"ticker": t, "date": d, "close": c, "volume": 1e6} for t, c in (("SPY", 100.0), ("MID4", 4.0)) for d in days]
    splits = pl.DataFrame({"ticker": ["PENNY"], "execution_date": [days[30]], "split_from": [100.0], "split_to": [1.0]})
    px = engine.prepare_prices(pl.DataFrame(rows), splits)
    raw = dict(zip(px.filter(pl.col("ticker") == "PENNY")["date"], px.filter(pl.col("ticker") == "PENNY")["raw_close"]))
    assert raw[days[29]] == pytest.approx(0.5) and raw[days[30]] == pytest.approx(50.0)
    ev = engine.event_returns(sigs([sig("PENNY", utc(days[25], 15)), sig("PENNY", utc(days[33], 15), sid="post"),
                                    sig("MID4", utc(days[25], 15), sid="m_bull"),
                                    sig("MID4", utc(days[25], 15), direction="bear", sid="m_bear")]), px, horizons=(1,))
    assert set(ev["sid"]) == {"post", "m_bull"}  # cêntimos excluídos; venda a descoberto só ≥ $5


def test_liquidity_point_in_time_filter():
    days = sessions(30)
    px = px_frame({"THIN": [10.0] * 30, "SPY": [100.0] * 30}, days, volume=1_000)  # $10k/dia
    assert engine.event_returns(sigs([sig("THIN", utc(days[25], 15))]), px).is_empty()


def test_walk_forward_uses_only_past_trades():
    rows = []
    for y, good in ((2022, 0.02), (2023, 0.02), (2024, -0.01)):
        for i in range(40):
            d = date(y, 2, 1) + timedelta(days=i)
            rows.append({"entry_date": d, "exit_date_20": d + timedelta(days=28), "strength": 30.0 if i % 2 else 80.0,
                         "abn_spy_20": good + (0.01 if i % 2 == 0 else -0.03) + (i % 5) * 0.001})
    ev = pl.DataFrame(rows)
    oos, chosen = engine.walk_forward(ev, 20, thresholds=(0, 70), min_train=20)
    assert [c["year"] for c in chosen] == [2023, 2024]
    assert all(c["threshold"] == 70 for c in chosen)  # no treino só os fortes ganham
    assert oos["entry_date"].dt.year().min() == 2023 and (oos["strength"] >= 70).all()


def test_confluence_needs_other_strategy_before():
    t0 = utc(date(2024, 5, 1), 15)
    allsig = sigs([sig("A", t0, strategy="insiders", sid="i"), sig("A", t0 - timedelta(days=10), strategy="sec_8k", sid="k"),
                   sig("A", t0 + timedelta(days=2), strategy="congress", sid="c"),
                   sig("A", t0 - timedelta(days=5), strategy="insiders", direction="bear", sid="x")])
    ev = engine.add_confluence(allsig, allsig)
    c = dict(zip(ev["sid"], ev["confluence"]))
    assert c["i"] and not c["k"] and c["c"]  # 'c' tem insiders e 8-K antes; 'k' não tem nada antes
    assert ev.filter(pl.col("sid") == "i")["confluence_with"][0].to_list() == ["sec_8k"]


def test_random_like_same_date_and_direction():
    days = sessions(30)
    px = px_frame({t: [10.0 + i * 0.1 for i in range(30)] for t in ("A", "B", "C", "SPY")}, days, volume=1e6)
    ev = pl.DataFrame({"entry_date": [days[25]] * 50, "direction": ["bear"] * 50,
                       "public_time": [utc(days[25], 14)] * 50, "strategy": ["x"] * 50, "ticker": ["A"] * 50})
    r = engine.random_like(ev, px, seed=1)
    assert r.height == 50 and set(r["ticker"]) <= {"A", "B", "C"} and (r["direction"] == "bear").all()
    assert len(set(r["ticker"])) > 1
    m = engine.random_like(ev, px, seed=1, allowed={"A", "B", "C"}, match={"A": "small", "B": "small", "C": "large"})
    assert set(m["ticker"]) == {"A", "B"}  # mesma classe de market cap que o ticker do sinal (A = small)
    assert engine.edge_t(pl.Series([0.02, 0.03, 0.025]), pl.Series([0.0, 0.01, -0.01])) > 2


def test_approve_rules():
    good = {"n": 100, "mean": 0.02, "mean_iwm": 0.015, "t": 3.0}
    ok, why = engine.approve(good, {"n": 40, "mean": 0.01}, 0.01, {"max_dd": 0.08})
    assert ok and not why
    ok, why = engine.approve({**good, "t": 1.0}, {"n": 40, "mean": -0.01}, -0.001, {"max_dd": 0.3})
    assert not ok and len(why) == 4


def test_cohort_curve_drawdown():
    ev = pl.DataFrame({"entry_date": [date(2024, m, 1) for m in (1, 2, 3, 4)], "abn_spy_20": [0.10, -0.20, 0.05, 0.0]})
    c = engine.cohort_curve(ev, 20)
    assert c["months"] == 4 and c["max_dd"] == pytest.approx(0.20)


def test_congress_bulk_mapping_and_submissions_parse():
    bulk = pl.DataFrame([{"Ticker": "VZ", "TickerType": "ST", "Traded": "2026-11-19", "Transaction": "Purchase",
                          "Trade_Size_USD": "50001.0", "Name": "Jane Doe", "Filed": "2026-11-20"}])
    live = data.congress_bulk_to_live(bulk)
    assert {"ReportDate", "TransactionDate", "Representative", "Amount"} <= set(live.columns)
    s = signals.congress(live, {}, {})
    assert s.height == 1 and s["direction"][0] == "bull"
    js = {"cik": 1111, "name": "Acme", "filings": {"recent": {
        "form": ["10-Q", "8-K"], "accessionNumber": ["a", "0001-26-000001"], "items": ["", "1.01,9.01"],
        "acceptanceDateTime": ["x", "2026-11-25T16:30:12.000Z"]}}}
    rows = data.parse_submissions(js, "ACME")
    assert len(rows) == 1 and rows[0]["items"] == ["1.01", "9.01"] and rows[0]["cik"] == "0000001111"


def test_liquidity_bucket_and_matched_random_by_liq():
    days = sessions(30)
    px = px_frame({"BIG": [100.0] * 30, "MID": [20.0] * 30, "SPY": [100.0] * 30}, days, volume=1e6)  # $100M e $20M
    ev = pl.DataFrame({"entry_date": [days[25]] * 20, "direction": ["bull"] * 20, "public_time": [utc(days[25], 14)] * 20,
                       "liq": ["M"] * 20, "ticker": ["X"] * 20, "sid": [str(i) for i in range(20)]})
    r = engine.random_like(ev, px, seed=2, allowed={"BIG", "MID"}, match="liq")
    assert set(r["ticker"]) == {"MID"} and "sid" in r.columns


def test_rule_expr_and_search_space():
    from radar.backtest import tuning
    df = pl.DataFrame({"strat": ["insiders"] * 3, "direction": ["bull"] * 3, "event_type": ["insider_buy"] * 3,
                       "liq": ["L", "S", "M"], "confluence": [False] * 3,
                       "meta": ['{"ceo_cfo": true, "total_value": 300000}', '{"ceo_cfo": false, "total_value": 900000}',
                                '{"ceo_cfo": true, "total_value": 50000, "dip_60d": null}']})
    rule = {"strat": "insiders", "direction": "bull", "meta": [("ceo_cfo", "==", True), ("total_value", ">=", 100_000)]}
    assert df.filter(tuning.rule_expr(rule))["liq"].to_list() == ["L"]
    assert df.filter(tuning.rule_expr({**rule, "meta": [("dip_60d", "<=", -0.2)]})).is_empty()  # null → falso
    space = tuning.search_space()
    assert len({r["id"] for r in space}) == len(space) and len(space) > 300


def test_portfolio_months_cash_and_spy():
    from radar.backtest import tuning
    days = sessions(130)
    px = px_frame({"SPY": [100 * 1.001 ** i for i in range(130)]}, days)
    trades = pl.DataFrame({"ticker": ["A", "B"], "entry_date": [days[5], days[70]], "direction": ["bull", "bull"],
                           "strength": [60.0, 60.0], "net_20": [0.10, -0.05]})
    p = tuning.portfolio(trades, px, start=days[0])
    assert p["trades"] == 2 and p["total"] == pytest.approx(1.10 * 0.95 - 1)
    assert p["months"] >= 5 and p["spy_total"] > 0  # meses sem trades contam (caixa) e o SPY sobe sempre


def test_accumulation_history_matches_live_detector():
    from radar.strategies.money_flow import accumulation_metrics, accumulation_score
    days = sessions(40)
    rows, px = [], 10.0
    for i, d in enumerate(days):
        px *= 1.01
        hi, lo = px * 1.01, px * 0.99
        rows.append({"ticker": "ACME", "date": d, "open": px, "high": hi, "low": lo, "close": hi - 0.001,
                     "volume": 1e6 * (3.0 if i == len(days) - 1 else 1.0), "vwap": px})
    prices = pl.DataFrame(rows)
    hist = signals.accumulation(prices.drop("open"), {"ACME": "small"}, min_adv=1e6)
    live = accumulation_score(accumulation_metrics(prices, 20))
    assert hist.height == 1 and hist["direction"][0] == "bull"
    assert hist["strength"][0] == pytest.approx(min(100, abs(live["acc_score"][0]) + 10), abs=2)
