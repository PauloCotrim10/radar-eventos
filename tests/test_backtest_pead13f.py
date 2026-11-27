"""Backtest — sinais novos: PEAD por reação (8-K Item 2.02) e 13F (top fundos, consenso)."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import polars as pl
import pytest

from radar.backtest import engine, signals, tuning


def sessions(n, start=date(2024, 1, 1)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def px_frame(series: dict[str, list[tuple[float, float]]], days):
    rows = [{"ticker": t, "date": days[i], "close": c, "volume": v}
            for t, vals in series.items() for i, (c, v) in enumerate(vals)]
    return engine.prepare_prices(pl.DataFrame(rows))


def k8(ticker, accepted: str, items, acc):
    return {"form": "8-K", "cik": "0000000001", "company": ticker, "updated": accepted, "accession": acc,
            "items": items, "ticker": ticker, "href": "u"}


def test_earnings_reaction_signal_and_timing():
    days = sessions(30)
    flat = [(100.0, 1e6)] * 30
    beat = [(10.0, 1e6)] * 25 + [(11.5, 5e6)] + [(11.6, 1e6)] * 4   # +15% com 5× volume na sessão 25
    weak = [(10.0, 1e6)] * 25 + [(10.3, 5e6)] + [(10.3, 1e6)] * 4   # +3%: reação fraca
    novol = [(10.0, 1e6)] * 25 + [(11.5, 1e6)] + [(11.5, 1e6)] * 4  # +15% sem volume
    px = px_frame({"SPY": flat, "BEAT": beat, "WEAK": weak, "NOVOL": novol}, days)
    # entregue na noite ANTERIOR à sessão 25 (depois do fecho) → reação = sessão 25
    acc_t = datetime(days[24].year, days[24].month, days[24].day, 21, 30, tzinfo=timezone.utc).isoformat()
    df = pl.DataFrame([k8("BEAT", acc_t, ["2.02", "9.01"], "a1"), k8("WEAK", acc_t, ["2.02"], "a2"),
                       k8("NOVOL", acc_t, ["2.02"], "a3"), k8("BEAT", acc_t, ["1.01"], "a4")])
    s = signals.earnings_reaction(df, px)
    assert s["ticker"].to_list() == ["BEAT"]
    r = s.row(0, named=True)
    assert r["direction"] == "bull" and r["event_type"] == "earnings_surprise_up" and r["sub_type"] == "reaction"
    assert r["strength"] == 80  # 40 + min(40, 0,15 × 400)
    assert r["public_time"] == datetime(days[25].year, days[25].month, days[25].day, 21, tzinfo=timezone.utc)
    m = json.loads(r["meta"])
    assert m["abn"] == pytest.approx(0.15) and m["vol_x"] == pytest.approx(5.75, rel=0.01)
    # o motor entra na sessão SEGUINTE à reação (só a deriva conta)
    ev = engine.event_returns(s, px, horizons=(1,))
    assert ev["entry_date"][0] == days[26]


def test_earnings_reaction_down():
    days = sessions(30)
    px = px_frame({"SPY": [(100.0, 1e6)] * 30,
                   "MISS": [(20.0, 1e6)] * 25 + [(16.0, 4e6)] + [(15.8, 1e6)] * 4}, days)
    acc_t = datetime(days[25].year, days[25].month, days[25].day, 12, 0, tzinfo=timezone.utc).isoformat()  # antes da abertura
    s = signals.earnings_reaction(pl.DataFrame([k8("MISS", acc_t, ["2.02"], "m1")]), px)
    assert s["direction"].to_list() == ["bear"] and s["event_type"][0] == "earnings_surprise_down"


def _buys(rows):
    return pl.DataFrame(rows, schema={"fund": pl.Utf8, "ticker": pl.Utf8, "filed": pl.Date, "period": pl.Date,
                                      "value": pl.Float64, "change_pct": pl.Float64, "new_position": pl.Boolean})


def test_f13f_signals_point_in_time_and_consensus():
    days = sessions(700, start=date(2022, 1, 3))
    up = [(100 * 1.002 ** i, 1e6) for i in range(700)]
    dn = [(100 * 0.999 ** i, 1e6) for i in range(700)]
    series = {"SPY": [(100.0, 1e6)] * 700, "NEW": up}
    series.update({f"UP{j}": up for j in range(4)})
    series.update({f"DN{j}": dn for j in range(4)})
    px = px_frame(series, days)
    rows = []
    q_ends = [date(2021, 12, 31), date(2022, 3, 31), date(2022, 6, 30), date(2022, 9, 30), date(2022, 12, 31),
              date(2023, 3, 31), date(2023, 6, 30)]
    for pe in q_ends:
        filed = pe + timedelta(days=40)
        for j in range(4):  # SMART compra UP0..UP3 em cada trimestre; DUMB compra DN0..DN3
            rows.append({"fund": "SMART", "ticker": f"UP{j}", "filed": filed, "period": pe,
                         "value": 1e6, "change_pct": None, "new_position": True})
            rows.append({"fund": "DUMB", "ticker": f"DN{j}", "filed": filed, "period": pe,
                         "value": 1e6, "change_pct": None, "new_position": True})
    # consenso: 3 fundos a comprar NEW no mesmo trimestre (o 1.º trimestre de cada fundo é ignorado → dois trimestres)
    for f, k in (("A", 0), ("B", 5), ("C", 9)):
        for pe, filed in ((date(2022, 12, 31), date(2023, 2, 1)), (date(2023, 3, 31), date(2023, 5, 1))):
            rows.append({"fund": f, "ticker": "NEW", "filed": filed + timedelta(days=k), "period": pe,
                         "value": 1e6, "change_pct": None, "new_position": True})
    s = signals.f13f_signals(_buys(rows), px, ranking_kw={"min_buys": 3, "min_periods": 3, "prior_buys": 1})
    top = s.filter(pl.col("sub_type") == "f13f_top")
    assert {t[:2] for t in top["ticker"]} == {"UP"}  # só o fundo bom passa a ter peso alto
    # 1.º trimestre ignorado; precisa de 3 trimestres (Q1, Q2, Q3/2022) com 90 dias terminados: a compra de
    # Q3/2022 é entregue a 2022-11-09 → fim do horizonte ~2023-02 → ranking de 2023-04-01 → 1.º sinal a 2023-05-10
    assert top["public_time"].min() == datetime(2023, 5, 10, tzinfo=timezone.utc)
    cons = s.filter(pl.col("sub_type") == "f13f_consensus")
    assert cons["ticker"].to_list() == ["NEW"]  # só o 2.º trimestre (o 1.º de cada fundo é ignorado)
    assert cons["public_time"][0] == datetime(2023, 5, 10, tzinfo=timezone.utc)  # 3.ª entrega (C, +9 dias)
    assert json.loads(cons["meta"][0])["n_funds"] == 3


def test_new_hypotheses_and_bases_are_well_formed():
    ids = [h["id"] for h in tuning.HYPOTHESES]
    assert len(ids) == len(set(ids))
    assert {"pead_up", "pead_down", "f13f_top", "f13f_consensus"} <= set(ids)
    bases = set(tuning.BASES)
    assert ("earnings_pead", "bull") in bases and ("money_flow:f13f_top", "bull") in bases
    df = pl.DataFrame({"strat": ["earnings_pead"] * 2, "direction": ["bull"] * 2, "event_type": ["x"] * 2,
                       "liq": ["L", "S"], "confluence": [False] * 2,
                       "meta": ['{"abs_abn": 0.09}', '{"abs_abn": 0.05}']})
    big = next(h for h in tuning.HYPOTHESES if h["id"] == "pead_up_big")
    assert df.filter(tuning.rule_expr(big))["liq"].to_list() == ["L"]
