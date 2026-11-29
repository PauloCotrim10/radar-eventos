"""Rank global: camadas por ação, sem contar a dobrar subtipos do mesmo documento nem o ranking de eventos."""

from __future__ import annotations

from datetime import date, datetime, timezone

import polars as pl

from radar import global_rank as gr

NOW = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)


def test_layers_and_rank():
    sig = pl.DataFrame({
        "ticker": ["AAA", "AAA", "AAA", "AAA", "BBB", "OLD"],
        "strategy": ["money_flow", "money_flow", "insiders", "congress", "insiders", "insiders"],
        "sub_type": ["f13f_top", "f13f_consensus", None, None, None, None],
        "direction": ["bull", "bull", "bull", "bear", "bear", "bull"],
        "public_time": [datetime(2026, 11, 25, tzinfo=timezone.utc)] * 5 + [datetime(2026, 9, 1, tzinfo=timezone.utc)]})
    ranking = pl.DataFrame({"ticker": ["AAA"], "score": [80.0], "direction": ["bull"], "n_strategies": [2]})
    rsi = pl.DataFrame({"ticker": ["AAA"], "arm_week": [date(2026, 11, 27)], "rsi_w": [18.0],
                        "close": [5.0], "expires": [date(2027, 1, 22)]})
    consol = pl.DataFrame({"session": [date(2026, 11, 30)] * 2, "ticker": ["CCC", "DV"], "close": [10.0, 13.6],
                           "range20": [0.02, 0.007], "range60": [0.10, 0.025], "pinned": [False, True]})
    watch = pl.DataFrame({"ticker": ["DV"], "signal_date": [date(2026, 11, 27)], "vol_x": [4.0]})
    pos = gr.open_positions_from(None, pl.DataFrame({"ticker": ["CCC"], "direction": ["short"], "status": ["open"]}), None)
    lay = gr.layers(sig, ranking, rsi, consol, watch, pos, now=NOW, days=14)
    aaa = lay.filter(pl.col("ticker") == "AAA")
    assert set(aaa["layer"]) == {"eventos: 13F", "eventos: insiders", "eventos: Congresso", "ranking de eventos",
                                 "RSI semanal < 24"}                         # 13F topo+consenso = 1 camada
    assert "OLD" not in set(lay["ticker"])                                   # sinal velho fora da janela
    r = gr.rank(lay)
    top = r.row(0, named=True)
    assert top["ticker"] == "AAA" and top["camadas"] == 4                    # ranking de eventos não conta como camada
    assert top["pontos"] == 10 + 10 - 10 + 8 + 20 and top["direcao"] == "alta"
    dv = r.filter(pl.col("ticker") == "DV").row(0, named=True)
    assert dv["camadas"] == 2 and dv["pontos"] == 4 - 8 and dv["direcao"] == "baixa"
    ccc = r.filter(pl.col("ticker") == "CCC").row(0, named=True)
    assert ccc["camadas"] == 2 and ccc["pontos"] == 12 - 5                   # posição short conta no seu sentido
