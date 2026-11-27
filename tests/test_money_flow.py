"""Módulo J (money flow): parsers SEC/FINRA e detetores puros."""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl

from radar.core.signal import Direction
from radar.sources.finra import parse_regsho, settlement_candidates
from radar.sources.sec_edgar import pair_filings, parse_current_atom, parse_form_index
from radar.strategies.money_flow import (
    MoneyFlowModule, accumulation_events, accumulation_metrics, accumulation_score, etf_flow_events,
    f13f_events, sched_13dg_events, short_interest_events, short_volume_events,
)

META = {
    "ACME": {"liquid": True, "cap_bucket": "small", "market_cap": 1e9, "cik": "0000001111"},
    "BIG": {"liquid": True, "cap_bucket": "large", "market_cap": 5e11, "cik": "0000002222"},
    "ILLQ": {"liquid": False, "cap_bucket": "micro", "market_cap": 5e7},
}

FORM_IDX = """Description:           Daily Index of EDGAR Dissemination Feed by Form Type
Form Type   Company Name                                                  CIK         Date Filed  File Name
---------------------------------------------------------------------------------------------------------------
10-K             SOME CORP                                                     9999999     20261125    edgar/data/9999999/0000-26-1.txt
SCHEDULE 13D     ACME INC                                                      1111        20261125    edgar/data/1111/0000950170-26-000001.txt
SCHEDULE 13D     ACTIVIST CAPITAL LP                                           3333        20261125    edgar/data/1111/0000950170-26-000001.txt
SC 13G/A         BIG CORP                                                      2222        20261125    edgar/data/2222/0000950170-26-000002.txt
SC 13G/A         VANGUARD GROUP INC                                            4444        20261125    edgar/data/2222/0000950170-26-000002.txt
"""

ATOM = """<?xml version="1.0" encoding="ISO-8859-1" ?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>SCHEDULE 13D - ACME INC (0000001111) (Subject)</title>
<link rel="alternate" type="text/html" href="https://www.sec.gov/Archives/edgar/data/1111/000095017026000009/0000950170-26-000009-index.htm"/>
<updated>2026-11-26T10:15:00-05:00</updated></entry>
<entry><title>SCHEDULE 13D - ACTIVIST CAPITAL LP (0000003333) (Filed by)</title>
<link rel="alternate" type="text/html" href="https://www.sec.gov/Archives/edgar/data/3333/000095017026000009/0000950170-26-000009-index.htm"/>
<updated>2026-11-26T10:15:00-05:00</updated></entry>
<entry><title>8-K - OTHER (0000005555) (Filer)</title>
<link href="https://www.sec.gov/x"/><updated>2026-11-26T10:00:00-05:00</updated></entry>
</feed>"""


def test_parse_form_index_filters_13dg_and_normalizes():
    df = parse_form_index(FORM_IDX)
    assert df.height == 4
    assert set(df["form"]) == {"SCHEDULE 13D", "SCHEDULE 13G/A"}
    assert "0000001111" in df["cik"].to_list()


def test_pair_filings_from_index():
    p = pair_filings(parse_form_index(FORM_IDX), {"0000001111", "0000002222"})
    rows = {r["subject_cik"]: r for r in p.to_dicts()}
    assert rows["0000001111"]["filer"] == "ACTIVIST CAPITAL LP"
    assert rows["0000002222"]["filer"] == "VANGUARD GROUP INC"


def test_parse_current_atom_and_pair():
    df = parse_current_atom(ATOM)
    assert df.height == 3  # o feed já vem filtrado por form na query; aqui a entrada sem "Subject" cai no pair
    p = pair_filings(df, {"0000001111"})
    assert p.height == 1
    r = p.row(0, named=True)
    assert r["form"] == "SCHEDULE 13D" and r["filer"] == "ACTIVIST CAPITAL LP"


def test_sched_signals_strength_and_event_types():
    p = pair_filings(parse_form_index(FORM_IDX), {"0000001111", "0000002222"})
    ev = sched_13dg_events(p, {"0000001111": "ACME", "0000002222": "BIG"})
    mod = MoneyFlowModule({"sub_signals": {"sched_13d_13g": {"enabled": True, "weight_13g_factor": 0.4}}}, META)
    sigs = {s.ticker: s for s in mod.sched_signals(ev)}
    assert sigs["ACME"].event_type == "new_13d_small_mid" and sigs["ACME"].strength == 80
    assert sigs["ACME"].sub_type == "sched_13d" and sigs["ACME"].direction == Direction.BULL
    assert sigs["BIG"].sub_type == "sched_13g" and sigs["BIG"].strength == 14  # 70*0.4*0.5 (emenda)


def test_parse_regsho():
    text = "Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market\n" \
           "20261125|ACME|400|0|1000|B,Q,N\n20261125|BIG|100|0|1000|B,Q,N\n2\n"
    df = parse_regsho(text)
    assert df.height == 2 and df.filter(pl.col("ticker") == "ACME")["short_ratio"][0] == 0.4
    assert df["date"][0] == date(2026, 11, 25)


def test_settlement_candidates_mid_and_month_end_business_days():
    c = settlement_candidates(date(2026, 11, 26), n=4)
    assert c[0] == date(2026, 11, 13)  # 15/11/2026 é domingo -> sexta 13
    assert date(2026, 10, 30) in c     # 31/10/2026 é sábado -> sexta 30
    assert all(d.weekday() < 5 for d in c) and c == sorted(c, reverse=True)


def _prices(ticker: str, n: int = 30, up: bool = True, spike: float = 3.0) -> pl.DataFrame:
    rows, px = [], 10.0
    for i in range(n):
        last = i == n - 1
        px *= 1.01 if up else 0.99
        vol = 1_000_000 * (spike if last else 1.0)
        hi, lo = px * 1.01, px * 0.99
        close = hi - 0.001 if up else lo + 0.001  # fecha junto ao máximo (acumulação) ou ao mínimo
        rows.append({"ticker": ticker, "date": date(2026, 10, 1) + timedelta(days=i), "open": px,
                     "high": hi, "low": lo, "close": close, "volume": vol, "vwap": px})
    return pl.DataFrame(rows)


def test_accumulation_score_sign_and_events():
    prices = pl.concat([_prices("ACME", up=True), _prices("BIG", up=False), _prices("ILLQ", up=True)])
    scored = accumulation_score(accumulation_metrics(prices, 20))
    s = dict(zip(scored["ticker"], scored["acc_score"]))
    assert s["ACME"] > 50 and s["BIG"] < -50
    ev = accumulation_events(scored, META, min_score=50)
    assert set(ev["ticker"]) == {"ACME", "BIG"}  # ILLQ não é líquido
    row = scored.filter(pl.col("ticker") == "ACME").row(0, named=True)
    assert row["vol_x"] == 3.0 and row["cmf"] > 0.9


def test_f13f_events_net_funds():
    rows = [{"Ticker": "acme", "Date": "2026-11-20", "Change": 1000, "Change_Pct": 0.5, "ReportPeriod": "2026-09-30",
             "Fund": f"F{i}"} for i in range(4)]
    rows.append({"Ticker": "ACME", "Date": "2026-11-20", "Change": -10, "Change_Pct": -0.1,
                 "ReportPeriod": "2026-09-30", "Fund": "S"})
    ev = f13f_events(pl.DataFrame(rows), META, min_funds=3)
    r = ev.row(0, named=True)
    assert r["ticker"] == "ACME" and r["buyers"] == 4 and r["sellers"] == 1 and r["net_funds"] == 3
    assert f13f_events(pl.DataFrame(rows), META, min_funds=4).is_empty()


def test_short_interest_and_volume_events():
    si = pl.DataFrame({"symbolCode": ["ACME", "BIG", "ILLQ"], "changePercent": [40.0, 5.0, 80.0],
                       "daysToCoverQuantity": [6.0, 3.0, 9.0]})
    assert short_interest_events(si, META, 25, 2)["ticker"].to_list() == ["ACME"]
    days = [date(2026, 8, 1) + timedelta(days=i) for i in range(40)]
    ratios = [0.40 + (0.01 if i % 2 else -0.01) for i in range(39)] + [0.80]
    sv = pl.DataFrame({"ticker": ["ACME"] * 40, "date": days, "short_ratio": ratios})
    ev = short_volume_events(sv, META, z=2.5, lookback=60)
    assert ev.height == 1 and ev["z"][0] > 2.5


def test_etf_flow_events():
    sh = pl.DataFrame({"ticker": ["XLK", "XLK", "XLE", "XLE"],
                       "date": [date(2026, 10, 1), date(2026, 11, 1)] * 2,
                       "shares": [100.0, 110.0, 100.0, 100.5], "close": [200.0, 210.0, 90.0, 91.0]})
    ev = etf_flow_events(sh, 0.02)
    assert ev["ticker"].to_list() == ["XLK"] and abs(ev["flow_pct"][0] - 0.10) < 1e-9
    assert ev["flow_usd"][0] == 10 * 210
    split = pl.DataFrame({"ticker": ["ITA", "ITA"], "date": [date(2026, 10, 1), date(2026, 11, 1)],
                          "shares": [100.0, 300.0], "close": [180.0, 60.0]})
    assert etf_flow_events(split, 0.02).is_empty()  # desdobramento 3:1 não é fluxo


def test_run_sub_applies_weight_and_isolates_failures():
    params = {"sub_signals": {"volume_accumulation": {"enabled": True, "weight": 0.5, "min_score": 50},
                              "sched_13d_13g": {"enabled": True}}}
    prices = _prices("ACME", up=True)
    mod = MoneyFlowModule(params, META, prices_loader=lambda days: prices)
    sigs = mod.run_sub("volume_accumulation")
    assert sigs and all(s.meta["sub_weight"] == 0.5 and s.strength <= 50 for s in sigs)
    assert all(s.strategy == "money_flow" and s.sub_type == "volume_accumulation" for s in sigs)
    out = mod.run()  # 13D sem SEC configurada falha sozinho; o resto continua
    assert {s.sub_type for s in out} == {"volume_accumulation"}
