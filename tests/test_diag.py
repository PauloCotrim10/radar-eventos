"""Diagnóstico das estratégias: ranking com motivos e última decisão por ticker."""

from __future__ import annotations

import json

import polars as pl

from radar.core.store import Store
from radar.trading import diag


def test_rank_reasons_and_checks():
    df = pl.DataFrame({"ticker": ["A", "B", "C"], "x": [5.0, 0.5, 2.0], "on": [True, True, False]})
    df = df.with_columns(armed=pl.col("on"), reason=diag.first_fail(
        [(pl.col("x") >= 1, "x pequeno"), (pl.col("on"), "não armado")], "ok"))
    assert df["reason"].to_list() == ["ok", "x pequeno", "não armado"]
    st = Store(":memory:")
    assert diag.save_rank(st, "s", df, ["x"]) == 3
    assert diag.save_rank(st, "s", df.head(1), ["x"]) == 1                  # substitui o ranking anterior
    r = st.query("SELECT * FROM strategy_rank")
    assert r.height == 1 and json.loads(r["metrics"][0]) == {"x": 5.0}
    diag.log_check(st, "s", "A", "à espera", "4h abaixo da MM11")
    diag.log_check(st, "s", "A", "ENTROU", "long")                          # fica só a última decisão
    assert st.query("SELECT decision FROM strategy_checks")["decision"].to_list() == ["ENTROU"]
