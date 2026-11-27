"""Ranking de fundos 13F por alpha histórico (fund_alpha.py) e pesos no sinal f13f."""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl
import pytest

from radar.strategies.fund_alpha import (
    backfill_step,
    buy_alphas,
    compute_ranking,
    conviction_buys,
    fund_ranking,
    load_weights,
)
from radar.strategies.money_flow import MoneyFlowModule, f13f_events

D0 = date(2024, 1, 1)


def chg(fund, ticker, filed, change, pct, shares=100.0, held=1000.0, period="2023-12-31"):
    return {"Date": f"{filed}T16:00:00.000", "ReportPeriod": f"{period}T00:00:00.000", "Ticker": ticker,
            "Fund": fund, "Change": change, "Change_Share": shares, "Change_Pct": pct, "Held": held,
            "Held_Normalized": held, "Close": 10.0}


# ------------------------------------------------------------------------------------------ compras
def test_conviction_buys_filters_new_and_big_increases():
    rows = [
        chg("A", "acme", D0, 500_000, None),                      # posição nova (Change_Pct nulo)
        chg("A", "BIG", D0, 500_000, 0.8),                        # reforço de 80%
        chg("A", "MID", D0, 500_000, 0.1),                        # reforço pequeno → fora
        chg("A", "SOLD", D0, -500_000, -1.0),                     # venda → fora
        chg("A", "TINY", D0, 50_000, None),                       # abaixo de 100k → fora
        chg("A", "SPY", D0, 900_000, None),                       # ETF (não é ação) → fora
        chg("B", "NEWB", D0, 200_000, 2.0, shares=500, held=500),  # ações detidas == compradas → nova
        chg("A", "ACME", D0, 500_000, None),                      # duplicado
    ]
    b = conviction_buys(pl.DataFrame(rows, infer_schema_length=None),
                        {"ACME", "BIG", "MID", "SOLD", "TINY", "NEWB"})
    got = {(r["fund"], r["ticker"]): r for r in b.iter_rows(named=True)}
    assert set(got) == {("A", "ACME"), ("A", "BIG"), ("B", "NEWB")}
    assert got[("A", "ACME")]["new_position"] and not got[("A", "BIG")]["new_position"]
    assert got[("B", "NEWB")]["new_position"]
    assert got[("A", "ACME")]["filed"] == D0 and got[("A", "ACME")]["period"] == date(2023, 12, 31)
    assert conviction_buys(pl.DataFrame()).is_empty()


# ------------------------------------------------------------------------------------------ alpha
def _series(ticker, start, n, daily, jump_on=None, jump=0.0):
    rows, px = [], 100.0
    for i in range(n):
        d = start + timedelta(days=i)
        px *= 1 + daily
        close = px * (1 + jump) if d == jump_on else px
        rows.append({"ticker": ticker, "date": d, "close": close})
    return rows


def _buys(rows):
    return pl.DataFrame(rows, schema={"fund": pl.Utf8, "ticker": pl.Utf8, "filed": pl.Date, "period": pl.Date,
                                      "value": pl.Float64, "change_pct": pl.Float64, "new_position": pl.Boolean})


def test_buy_alphas_vs_benchmark_and_no_lookahead():
    n = 200
    prices = pl.DataFrame(
        _series("SPY", D0, n, 0.0005)
        + _series("WIN", D0, n, 0.002, jump_on=D0 + timedelta(days=10), jump=0.5)  # salto NO dia da entrega
        + _series("LOSE", D0, n, -0.001))
    buys = _buys([
        {"fund": "A", "ticker": "WIN", "filed": D0 + timedelta(days=10), "period": date(2023, 12, 31),
         "value": 1e6, "change_pct": None, "new_position": True},
        {"fund": "A", "ticker": "WIN", "filed": D0 + timedelta(days=30), "period": date(2023, 12, 31),  # emenda
         "value": 1e6, "change_pct": None, "new_position": True},
        {"fund": "B", "ticker": "LOSE", "filed": D0 + timedelta(days=10), "period": date(2023, 12, 31),
         "value": 1e6, "change_pct": None, "new_position": True},
        {"fund": "B", "ticker": "LOSE", "filed": D0 + timedelta(days=150), "period": date(2024, 3, 31),  # incompleta
         "value": 1e6, "change_pct": None, "new_position": True},
    ])
    first_dropped = buy_alphas(buys, prices, "SPY", (60, 90))
    assert first_dropped.select("fund", "period").rows() == [("B", date(2024, 3, 31))]  # 1.º trimestre sem base
    a = buy_alphas(buys, prices, "SPY", (60, 90), drop_first_period=False)
    assert a.height == 3  # a emenda (mesmo fundo/ticker/trimestre) não conta duas vezes
    win = a.filter(pl.col("ticker") == "WIN").row(0, named=True)
    assert win["entry_date"] == D0 + timedelta(days=11)  # entra no fecho DEPOIS da entrega: o salto não conta
    expect = (1.002 ** 60 - 1) - (1.0005 ** 60 - 1)
    assert win["alpha_60"] == pytest.approx(expect, rel=1e-9)
    lose = a.filter((pl.col("ticker") == "LOSE") & (pl.col("period") == date(2023, 12, 31))).row(0, named=True)
    assert lose["alpha_90"] < 0
    late = a.filter(pl.col("period") == date(2024, 3, 31)).row(0, named=True)
    assert late["alpha_90"] is None  # horizonte ainda não acabou nos dados


def test_buy_alphas_requires_benchmark():
    prices = pl.DataFrame(_series("WIN", D0, 100, 0.001))
    buys = _buys([{"fund": "A", "ticker": "WIN", "filed": D0, "period": D0, "value": 1e6, "change_pct": None,
                   "new_position": True}])
    with pytest.raises(ValueError):
        buy_alphas(buys, prices, "SPY")


# ------------------------------------------------------------------------------------------ ranking
def _alphas(fund, n, alpha, periods=4, end=date(2024, 6, 1)):
    return [{"fund": fund, "ticker": f"T{i}", "period": date(2023, 3 * (i % periods) + 1, 1), "alpha_60": alpha,
             "alpha_90": alpha, "end_90": end} for i in range(n)]


def test_fund_ranking_shrinkage_weights_and_as_of():
    a = pl.DataFrame(
        _alphas("GOOD", 20, 0.10) + _alphas("BAD", 20, -0.06) + _alphas("FEW", 5, 0.50)
        + _alphas("ONEQ", 30, 0.10, periods=1)
        + _alphas("LATER", 30, 0.10, end=date(2025, 1, 1)))  # horizonte acaba depois de as_of → ignorado
    rk = fund_ranking(a, as_of=date(2024, 12, 31), min_buys=10, min_periods=3, prior_buys=20, alpha_scale=0.05)
    r = {x["fund"]: x for x in rk.iter_rows(named=True)}
    assert "LATER" not in r
    assert r["GOOD"]["shrunk_alpha"] == pytest.approx(0.10 * 20 / 40)
    assert r["GOOD"]["weight"] == 2.0          # 1 + 0.05/0.05 = 2 (no limite)
    assert r["BAD"]["weight"] == 0.5           # 1 − 0.03/0.05 = 0.4 → limitado a 0.5
    assert r["FEW"]["weight"] == 1.0 and r["ONEQ"]["weight"] == 1.0  # pouco histórico → neutro
    assert r["GOOD"]["rank"] == 1 and r["BAD"]["rank"] == rk.height
    assert r["GOOD"]["hit_90"] == 1.0 and r["BAD"]["hit_90"] == 0.0


# ------------------------------------------------------------------------------------------ sinal f13f
META = {"ACME": {"liquid": True, "cap_bucket": "small", "market_cap": 1e9}}


def _live(funds_changes):
    return pl.DataFrame([{"Ticker": "ACME", "Date": "2026-11-20", "Change": c, "Change_Pct": 0.5,
                          "ReportPeriod": "2026-09-30", "Fund": f} for f, c in funds_changes])


def test_f13f_events_weighted_by_fund_ranking():
    two_good = _live([("G1", 1e6), ("G2", 1e6), ("X", -1e5)])  # 2 compradores, 1 vendedor: net 1 sem pesos
    assert f13f_events(two_good, META, 3).is_empty()
    ev = f13f_events(two_good, META, 3, {"G1": 2.0, "G2": 2.0, "X": 1.0})
    r = ev.row(0, named=True)
    assert r["net_weighted"] == 3.0 and r["net_funds"] == 1 and r["top_funds"] == ["G1", "G2"]
    bad = _live([(f"B{i}", 1e6) for i in range(4)])  # 4 fundos fracos: 4 × 0.5 = 2 < 3
    assert not f13f_events(bad, META, 3).is_empty()
    assert f13f_events(bad, META, 3, {f"B{i}": 0.5 for i in range(4)}).is_empty()


def test_run_f13f_uses_module_weights():
    class Q:
        def sec13f_changes(self):
            return _live([("G1", 1e6), ("G2", 1e6), ("X", -1e5)])
    params = {"sub_signals": {"f13f": {"enabled": True, "weight": 1.0, "min_net_funds": 3,
                                       "fund_ranking": {"enabled": True}}}}
    mod = MoneyFlowModule(params, META, quiver=Q())
    assert mod.run_sub("f13f") == []
    mod.fund_weights = {"G1": 2.0, "G2": 2.0}
    sigs = mod.run_sub("f13f")
    assert len(sigs) == 1 and sigs[0].meta["fund_weighted"] and sigs[0].meta["top_funds"] == ["G1", "G2"]
    assert sigs[0].strength == 20 + 30 + min(20, (2e6 - 1e5) / 1e9 * 2000) + 10


# ------------------------------------------------------------------------------------------ backfill + base
class PagedQuiver:
    SEC13F_PAGE_SIZE = 2

    def __init__(self, by_day):
        self.by_day, self.calls = by_day, []

    def sec13f_changes_day(self, day, page=1):
        self.calls.append((day, page))
        rows = self.by_day.get(day, [])[(page - 1) * 2: page * 2]
        return pl.DataFrame(rows, infer_schema_length=None) if rows else pl.DataFrame()


def test_backfill_step_pages_budget_and_resume(store):
    d1, d2 = D0, D0 + timedelta(days=1)
    q = PagedQuiver({
        d1: [chg("A", "ACME", d1, 5e5, None), chg("B", "ACME", d1, 5e5, None), chg("C", "ACME", d1, 5e5, 0.9)],
        d2: [chg("A", "BIG", d2, 5e5, None)],
    })
    tickers = {"ACME", "BIG"}
    r1 = backfill_step(store, q, d1, tickers, max_pages=1, today=d1 + timedelta(days=5))
    assert r1["days"] == 1 and r1["pages"] == 2 and r1["buys"] == 3  # o dia começado é acabado (2 páginas)
    r2 = backfill_step(store, q, d1, tickers, max_pages=100, today=d1 + timedelta(days=5))
    assert r2["buys"] == 1 and (d1, 1) not in q.calls[2:]  # não repete o dia 1
    assert r2["remaining_days"] == 0
    assert store.one("SELECT count(*) FROM f13f_buys")[0] == 4
    assert store.one("SELECT count(*) FROM f13f_days")[0] == 4  # d1..today-2 (dias sem entregas também ficam feitos)
    r3 = backfill_step(store, q, d1, tickers, max_pages=100, today=d1 + timedelta(days=5))
    assert r3["days"] == 0 and r3["pages"] == 3  # nada por fazer: só relê os 3 dias recentes (ainda abertos)


def test_compute_ranking_end_to_end(store):
    n = 400
    prices = pl.DataFrame(_series("SPY", D0, n, 0.0) + _series("UP", D0, n, 0.002) + _series("DN", D0, n, -0.002))
    store.upsert_df("prices_daily", prices.with_columns(open=pl.col("close"), high=pl.col("close"),
                                                        low=pl.col("close"), volume=pl.lit(1e6), vwap=pl.col("close")))
    rows = []
    for q in range(4):
        for i in range(3):
            filed = D0 + timedelta(days=q * 60 + i)
            period = D0 + timedelta(days=q * 60 - 30)
            rows.append({"fund": "SMART", "ticker": "UP", "filed": filed, "period": period, "value": 1e6,
                         "change_pct": None, "new_position": True})
            rows.append({"fund": "DUMB", "ticker": "DN", "filed": filed, "period": period, "value": 1e6,
                         "change_pct": None, "new_position": True})
    # tickers diferentes por linha não são precisos: (fundo, ticker, trimestre) único → 1 compra por trimestre
    store.upsert_df("f13f_buys", _buys(rows))
    rk = compute_ranking(store, as_of=D0 + timedelta(days=n), min_buys=3, min_periods=3, prior_buys=1)
    assert rk["fund"].to_list() == ["SMART", "DUMB"]
    w = load_weights(store)
    assert w["SMART"] == 2.0 and w["DUMB"] == 0.5
