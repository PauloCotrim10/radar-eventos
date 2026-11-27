"""Dias 8–34 — decisão go / no-go e recalibração ao vivo dos pesos."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import polars as pl

from radar import gonogo as gg
from radar.backtest.calibrate import live_adjustments, write_live_yaml

NOW = datetime(2026, 12, 29, 19, tzinfo=timezone.utc)


def _trades(strat, n, mean, start=date(2026, 3, 1), noise=0.01):
    return [{"strat": strat, "direction": "bull", "entry_date": start + timedelta(days=i % 250),
             "abn_iwm_20": mean + (noise if i % 2 else -noise)} for i in range(n)]


def test_decide_rules():
    ok = gg.decide("x", {"n": 100, "mean": 0.01, "se": 0.002}, {"n": 20, "mean": 0.008, "se": 0.004}, 0.08)
    assert ok["go"] and ok["coherent"]
    few = gg.decide("x", {"n": 5, "mean": 0.01, "se": 0.01}, {"n": 3, "mean": 0.02, "se": 0.01}, 0.05)
    assert not few["go"] and any("trades" in w for w in few["reasons"])
    bad = gg.decide("x", {"n": 100, "mean": 0.01, "se": 0.001}, {"n": 40, "mean": -0.02, "se": 0.002}, 0.2)
    assert not bad["go"] and {"ao vivo não bate o IWM", "ao vivo incoerente com o backtest"} <= set(bad["reasons"])
    assert any("drawdown" in w for w in bad["reasons"])
    tiny = gg.decide("x", {"n": 3000, "mean": 0.0002, "se": 0.002, "t": 0.1}, {"n": 77, "mean": 0.0002, "se": 0.01}, 0.08)
    assert not tiny["go"] and any("indistinguível" in w for w in tiny["reasons"])  # +0,02% não chega


def test_evaluate_signal_strategies_uses_recent_backtest_and_live():
    bt = pl.DataFrame(_trades("good", 200, 0.01) + _trades("bad", 200, -0.01)
                      + _trades("good", 50, -0.5, start=date(2024, 1, 1)))  # antigo: fora dos 12 meses
    live = pl.DataFrame(_trades("good", 15, 0.012, start=date(2026, 12, 1)))
    rows = {r["key"]: r for r in gg.evaluate_signal_strategies(bt, live, NOW)}
    assert rows["good:bull"]["go"] and rows["good:bull"]["bt_n"] == 200 and rows["good:bull"]["live_n"] == 15
    assert not rows["bad:bull"]["go"]
    md = gg.report_md(list(rows.values()), NOW, final=True)
    assert "Decisão final" in md and "✅ GO" in md and "good:bull" in md


def test_evaluate_paper():
    t = pl.DataFrame({"ret": [0.05, -0.02, 0.04] * 4, "exit_date": [date(2026, 12, d + 1) for d in range(12)]})
    r = gg.evaluate_paper(t, 0.0385, 0.008)
    assert r["live_n"] == 12 and r["max_dd"] is not None and r["max_dd"] < 0.15
    assert not r["go"] and any("trades" in w for w in r["reasons"])  # 12 < 30


def test_live_adjustments_and_scoring_merge(tmp_path, monkeypatch):
    live = pl.DataFrame(_trades("earnings_pead", 60, 0.02) + _trades("congress", 10, -0.05))
    rows = {r["key"]: r for r in live_adjustments(live)}
    assert rows["earnings_pead:bull"]["adjust"] == 1.2  # t enorme → limite +4 → ×1,2
    assert rows["congress:bull"]["adjust"] == 1.0       # n < 30
    import radar.core.config as cfgmod
    from radar.core.scoring import ScoringConfig
    monkeypatch.setattr(cfgmod, "ROOT", tmp_path)
    (tmp_path / "calibration.yaml").write_text("signal_weights:\n  earnings_pead:bull: 1.3\n", encoding="utf-8")
    write_live_yaml(list(rows.values()), tmp_path / "calibration_live.yaml")
    sc = ScoringConfig.from_settings({"strategies": {"earnings_pead": {"weight": 1.0}}, "scoring": {}})
    assert sc.signal_weights["earnings_pead:bull"] == 1.56  # 1,3 × 1,2
