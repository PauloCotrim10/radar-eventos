"""Modo shadow: nunca envia ordens, é determinístico e idempotente, e gera intenções com a política de risco."""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import polars as pl

from radar.core.store import Store
from radar.trading import shadow as sh


def _bdays(n, start=date(2025, 1, 2)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _prices(n=320):
    ds, rows = _bdays(n), []
    for k, t in enumerate(["AAA", "BBB", "CCC", "SPY"]):
        for i, d in enumerate(ds):
            c = 100 * (1 + 0.002 * i) + 3 * math.sin(i / (4 + k)) + k
            rows.append({"ticker": t, "date": d, "open": c * 0.999, "high": c * 1.01, "low": c * 0.99, "close": c,
                         "volume": 1e6, "vwap": c, "transactions": 100})
    return pl.DataFrame(rows), ds


def _setup(tmp_path: Path):
    st = Store(":memory:")
    px, ds = _prices()
    st.upsert_df("prices_daily", px)
    (tmp_path / "technical").mkdir()
    pl.DataFrame({"universe": ["sp500"] * 3, "ticker": ["AAA", "BBB", "CCC"], "start_date": [date(2020, 1, 1)] * 3,
                  "end_date": [None] * 3, "source": ["t"] * 3},
                 schema={"universe": pl.Utf8, "ticker": pl.Utf8, "start_date": pl.Date, "end_date": pl.Date,
                         "source": pl.Utf8}).write_parquet(tmp_path / "technical" / "sp500_membership.parquet")
    return st, ds


def test_shadow_never_imports_broker():
    src = Path(sh.__file__).read_text(encoding="utf-8")
    assert not any(ln.strip().startswith(("import", "from")) and ("etoro" in ln.lower() or "alpaca" in ln.lower())
                   for ln in src.splitlines())


def test_shadow_waits_until_start_and_is_deterministic(tmp_path):
    st, ds = _setup(tmp_path)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert sh.run(st, tmp_path, start=ds[-1] + timedelta(days=30), now=now)["status"] == "waiting"
    a = sh.run(st, tmp_path, start=ds[260], now=now)
    b = sh.run(st, tmp_path, start=ds[260], now=now)
    assert a["status"] == "ok" and a["equity"] == b["equity"]
    curve = st.query("SELECT * FROM shadow_curve ORDER BY date")
    assert curve["date"][0] == ds[260] and curve["date"][-1] == ds[-1]
    n1 = st.one("SELECT count(*) FROM shadow_intents")[0]
    sh.run(st, tmp_path, start=ds[260], now=now)
    assert st.one("SELECT count(*) FROM shadow_intents")[0] == n1          # mesma intenção não duplica
    assert st.one("SELECT count(*) FROM shadow_intents WHERE sent")[0] == 0


def test_intent_sizing_uses_policy():
    from radar.technical import backtest as bt
    from radar.technical.policy import load
    d = date(2026, 3, 2)
    f = pl.DataFrame({"ticker": ["AAA"], "date": [d], "open": [100.0], "high": [101.0], "low": [99.0], "close": [100.0],
                      **{c: [100.0] for c in bt.EXIT_COLS}})
    sig = pl.DataFrame({"ticker": ["AAA"], "date": [d], "strategy_id": ["TA029_10W_MA_BOUNCE+STATE"], "version": ["0"],
                        "family": ["TrendPullback"], "score": [1.0], "stop": [95.0], "target": [None], "exit_below": [None],
                        "exit_above": [None], "max_hold": [20]},
                       schema_overrides={"target": pl.Float64, "exit_below": pl.Utf8, "exit_above": pl.Utf8,
                                         "max_hold": pl.Int32})
    book = bt.Book(88450.0, 88450.0)
    out = sh.next_intents(book, f, sig, d, load(), bt.Costs(bps_per_side=0, fee_per_order=0), date(2026, 3, 3))
    assert len(out) == 1 and out[0]["qty"] == 44 and out[0]["side"] == "buy"
    assert out[0]["risk_usd"] <= 88450 * 0.0025 + 1e-6 and out[0]["notional"] <= 88450 * 0.05
    assert sh.intent_id(d, "AAA", "X", "h") == sh.intent_id(d, "AAA", "X", "h") != sh.intent_id(d, "AAA", "X", "h2")
    txt = sh.telegram_text({"status": "ok", "equity": 88000, "return": -0.005, "open": 1, "closed": 2,
                            "intents": [{**out[0], "for_open": date(2026, 3, 3)}]})
    assert "NÃO É DINHEIRO REAL" in txt and "não enviadas" in txt
