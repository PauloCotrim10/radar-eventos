"""Dia 6 — calibração dos pesos por estratégia:direção e uso no score."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import polars as pl

from radar.backtest.calibrate import calibrate, multiplier
from radar.core.scoring import ScoringConfig, calibration_key, score_ticker
from radar.core.signal import Direction, Signal

NOW = datetime(2026, 11, 27, 15, tzinfo=timezone.utc)


def test_multiplier_rule():
    assert multiplier(50, 9.0, 0.01, 0.01) == 1.0       # poucos dados
    assert multiplier(1000, 3.4, 0.008, 0.006) == 1.34
    assert multiplier(1000, 9.0, 0.01, 0.01) == 1.5      # t limitado a 5
    assert multiplier(1000, -9.0, -0.01, -0.01) == 0.5
    assert multiplier(1000, 2.0, 0.01, -0.002) == 1.1    # treino/teste discordam → metade


def test_calibrate_groups_and_splits():
    rows = [{"strat": "insiders", "direction": "bull", "entry_date": date(2023 + (i % 3), 6, 1),
             "diff_20": 0.01 + (0.002 if i % 2 else -0.002)} for i in range(300)]
    out = calibrate(pl.DataFrame(rows))
    assert out[0]["key"] == "insiders:bull" and out[0]["multiplier"] == 1.5 and out[0]["n"] == 300


def _sig(strategy, sub=None, d=Direction.BULL, strength=60.0):
    return Signal(ticker="ACME", strategy=strategy, sub_type=sub, event_type="x", direction=d, strength=strength,
                  confidence=1.0, expected_horizon=20, event_time=NOW - timedelta(hours=1),
                  public_time=NOW - timedelta(hours=1), source="t")


def test_calibration_key_and_score_effect():
    assert calibration_key(_sig("money_flow", "sched_13g")) == "money_flow:sched_13dg:bull"
    assert calibration_key(_sig("sec_8k", "item_1.01", Direction.BEAR)) == "sec_8k:bear"
    base = ScoringConfig._from_raw({"strategies": {"earnings_pead": {"weight": 1.0}}})
    s = [_sig("earnings_pead")]
    plain = score_ticker("ACME", s, base, NOW).score
    base.signal_weights = {"earnings_pead:bull": 1.34}
    assert abs(score_ticker("ACME", s, base, NOW).score - plain * 1.34) < 0.1


def test_repo_calibration_file_is_loaded(settings):
    cfg = ScoringConfig.from_settings(settings.raw)
    assert cfg.signal_weights and all(0.5 <= v <= 1.5 for v in cfg.signal_weights.values())
