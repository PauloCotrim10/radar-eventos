"""Diagnóstico das estratégias ("debug tool" pedido pelo utilizador, 2026-12-01): o que está na calha, armado ou não,
e PORQUÊ — para o utilizador rever e corrigir.

- `strategy_rank`: depois de cada lista (fecho / arranque), o ranking dos candidatos de cada estratégia com o motivo
  de estar armado ou de ter ficado de fora (a 1.ª condição que falhou) e as métricas usadas.
- `strategy_checks`: em cada verificação durante a sessão, a última decisão por ticker ("entrou", "4h abaixo da MM11",
  "contra a tendência", "sem cotação fresca", "sem caixa", "recusada pela eToro"…).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import polars as pl

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS strategy_rank (
    strategy VARCHAR, ticker VARCHAR, rank INTEGER, armed BOOLEAN, reason VARCHAR, metrics VARCHAR,
    updated_at TIMESTAMPTZ, PRIMARY KEY (strategy, ticker)
);
CREATE TABLE IF NOT EXISTS strategy_checks (
    strategy VARCHAR, ticker VARCHAR, ts TIMESTAMPTZ, decision VARCHAR, reason VARCHAR,
    PRIMARY KEY (strategy, ticker)
);
"""


def ensure(store) -> None:
    store.execute(SCHEMA_SQL)


def _fmt(v):
    if isinstance(v, float):
        return round(v, 4)
    return v if isinstance(v, (int, str, bool)) or v is None else str(v)


def save_rank(store, strategy: str, df: pl.DataFrame, metric_cols: list[str]) -> int:
    """df: ticker, armed (bool), reason (str) + métricas. Substitui o ranking anterior da estratégia."""
    ensure(store)
    store.execute("DELETE FROM strategy_rank WHERE strategy = ?", [strategy])
    if df.is_empty():
        return 0
    now = datetime.now(timezone.utc)
    rows = [{"strategy": strategy, "ticker": r["ticker"], "rank": i + 1, "armed": bool(r["armed"]), "reason": r["reason"],
             "metrics": json.dumps({k: _fmt(r.get(k)) for k in metric_cols if k in r}, ensure_ascii=False),
             "updated_at": now} for i, r in enumerate(df.iter_rows(named=True))]
    store.upsert_df("strategy_rank", pl.DataFrame(rows))
    return len(rows)


def log_check(store, strategy: str, ticker: str, decision: str, reason: str = "") -> None:
    try:
        ensure(store)
        store.upsert_df("strategy_checks", pl.DataFrame([{"strategy": strategy, "ticker": ticker,
                                                          "ts": datetime.now(timezone.utc), "decision": decision,
                                                          "reason": reason[:300]}]))
    except Exception:  # noqa: BLE001 — o diagnóstico nunca pode parar uma estratégia
        pass


def first_fail(checks: list[tuple[pl.Expr, str]], ok_text: str) -> pl.Expr:
    """Expressão com o motivo: a primeira condição falhada (por ordem), ou ok_text se passarem todas."""
    e = pl.lit(ok_text)
    for cond, why in reversed(checks):
        e = pl.when(~cond.fill_null(False)).then(pl.lit(why)).otherwise(e)
    return e
