"""Disjuntores (drawdown 10/15%, perda diária 3%, semanal 6%) e kill switch — 2026-12-03."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import polars as pl

from radar.core.store import Store
from radar.trading import risk_guard as rg

NOW = datetime(2026, 12, 9, 17, 0, tzinfo=timezone.utc)          # quarta 12:00 NY


def _log(points):
    return pl.DataFrame({"ts": [NOW - timedelta(hours=h) for h, _ in points], "equity": [float(e) for _, e in points]})


def test_evaluate_thresholds():
    assert rg.evaluate(_log([(200, 100), (1, 100)]), NOW).allow
    st = rg.evaluate(_log([(200, 100), (100, 110), (1, 98)]), NOW)          # −10,9% desde o máximo
    assert not st.allow and "drawdown" in st.why and not st.cut
    assert rg.evaluate(_log([(200, 100), (100, 120), (1, 100)]), NOW).cut    # −16,7%
    # retoma só abaixo de 5% de drawdown depois de pausado
    assert not rg.evaluate(_log([(200, 100), (1, 94)]), NOW, paused_dd=True).allow
    assert rg.evaluate(_log([(200, 100), (1, 96)]), NOW, paused_dd=True).allow
    day = rg.evaluate(_log([(150, 100), (3, 104), (1, 100.5)]), NOW)        # −3,4% hoje, sem drawdown grande
    assert not day.allow and "hoje" in day.why
    week = rg.evaluate(_log([(80, 100), (50, 104), (1, 97.5)]), NOW)       # −6,25% desde segunda
    assert not week.allow


def test_to_cut_closes_worst_losers_until_half_margin():
    pos = [{"positionID": i, "amount": 1000, "unrealizedPnL": {"pnL": pnl}} for i, pnl in enumerate([-50, 30, -200, -10])]
    assert [p["positionID"] for p in rg.to_cut(pos)] == [2, 0]


class Fake:
    def __init__(self, credit):
        self.credit, self.closed = credit, []
        self.pos = [{"positionID": 1, "instrumentID": 5, "amount": 10_000, "unrealizedPnL": {"pnL": -500}}]

    def portfolio(self):
        return {"credit": self.credit, "positions": self.pos, "unrealizedPnL": -500}

    def close_position(self, pid, iid):
        self.closed.append(pid)


def test_step_and_kill_switch(tmp_path):
    st, c, msgs = Store(":memory:"), Fake(90_500), []
    s = rg.step(st, c, tmp_path, {"start": "2026-12-01"}, now=NOW - timedelta(days=2), notify=msgs.append)
    assert s.allow and rg.entries_allowed(st, tmp_path)[0]
    c.credit = 78_000                                                        # 100k → 87,5k = −12,5%
    s = rg.step(st, c, tmp_path, {"start": "2026-12-01"}, now=NOW, notify=msgs.append)
    assert not s.allow and not rg.entries_allowed(st, tmp_path)[0] and "PARADAS" in msgs[-1]
    rg.kill_on(tmp_path, close_all=True)
    assert "KILL" in rg.entries_allowed(st, tmp_path)[1]
    rg.step(st, c, tmp_path, {"start": "2026-12-01"}, now=NOW + timedelta(minutes=15), notify=msgs.append)
    assert c.closed == [1]
    rg.step(st, c, tmp_path, {"start": "2026-12-01"}, now=NOW + timedelta(minutes=30))
    assert c.closed == [1]                                                   # o fecho total só corre uma vez
    assert rg.kill_off(tmp_path) and rg.kill_status(tmp_path) is None


class FakeGold(Fake):
    def portfolio(self):
        return {"credit": self.credit, "positions": self.pos,
                "unrealizedPnL": sum(float(x["unrealizedPnL"]["pnL"]) for x in self.pos)}


def test_gold_excluded_from_breakers(tmp_path):
    """2026-12-07: "Ouro fora dos disjuntores" — a perda do Ouro não conta e a posição do Ouro nunca é cortada."""
    st, c = Store(":memory:"), FakeGold(65_000)
    c.pos = [{"positionID": 1, "instrumentID": 5, "amount": 10_000, "unrealizedPnL": {"pnL": 0}},
             {"positionID": 9, "instrumentID": 18, "amount": 25_000, "unrealizedPnL": {"pnL": 0}}]   # capital 100k
    gold = lambda pos: sum(float(x["unrealizedPnL"]["pnL"]) for x in pos if x["positionID"] == 9)  # noqa: E731
    rg.step(st, c, tmp_path, {"start": "2026-12-01"}, now=NOW - timedelta(days=2), excluded_pnl=gold, exclude_ids={"9"})
    c.pos[1]["unrealizedPnL"]["pnL"] = -20_000                                   # o Ouro perde 20k (−20%)
    s = rg.step(st, c, tmp_path, {"start": "2026-12-01"}, now=NOW, excluded_pnl=gold, exclude_ids={"9"})
    assert s.allow and abs(s.dd) < 1e-9 and c.closed == []                     # sem o Ouro nada mudou
    s = rg.step(st, c, tmp_path, {"start": "2026-12-01"}, now=NOW + timedelta(minutes=15))
    assert not s.allow and s.cut and 9 in c.closed                             # sem exclusão cortaria o Ouro


def test_demo_report_gate_and_results(tmp_path):
    from datetime import date

    from radar.trading import demo_report as dr
    from radar.trading import divergence as dv
    from radar.trading import momentum as mo
    st = Store(":memory:")
    dv.ensure(st); mo.ensure(st); rg.ensure(st)
    rows = [{"trade_id": f"d{i}", "ticker": "GLD", "status": "closed", "ref_price": 100.0, "stop_price": 98.0,
             "exit_price": 106.0 if i % 2 else None, "opened_at": NOW, "exit_date": date(2026, 12, 9)} for i in range(4)]
    st.upsert_df("div_trades", pl.DataFrame(rows))
    s = dr.summary(dr.trades(st))
    r = s.row(0, named=True)
    assert r["fechados"] == 4 and r["aproximados"] == 2 and abs(r["exp_R"] - 1.0) < 1e-9   # (+3R −1R)/2
    assert not dr.gate(2, 40)[0] and not dr.gate(6, 10)[0] and dr.gate(5, 30)[0]
    txt = dr.run(st, tmp_path, date(2026, 12, 3))
    assert "Divergência RSI 1h" in txt and "continuar em demo" in txt
