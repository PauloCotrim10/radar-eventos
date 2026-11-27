from datetime import datetime, timedelta, timezone

from radar.core.scoring import ScoringConfig, decay, score_ticker
from radar.core.signal import Direction, Signal


def sig(strategy, direction="bull", strength=80, conf=0.8, age_days=1, horizon=30, now=None, **kw):
    now = now or datetime(2026, 11, 25, tzinfo=timezone.utc)
    t = now - timedelta(days=age_days)
    return Signal(ticker=kw.pop("ticker", "ABC"), strategy=strategy, event_type=kw.pop("event_type", "x"),
                  direction=Direction(direction), strength=strength, confidence=conf, expected_horizon=horizon,
                  event_time=t, public_time=t, source="test", **kw)


CFG = ScoringConfig(strategy_weights={"insiders": 1.0, "contracts": 1.0, "congress": 0.5, "money_flow": 0.8},
                    half_life_days=5, confluence_bonus=0.15,
                    pair_bonus={frozenset({"money_flow", "insiders"}): 0.2},
                    priority_combos=[[("insiders", "insider_cluster"), ("money_flow", "sched_13d")]])
NOW = datetime(2026, 11, 25, tzinfo=timezone.utc)


def test_signal_id_is_deterministic_and_dedups_sources():
    a = sig("insiders", ticker="abc")
    b = sig("insiders", ticker="ABC")
    assert a.ticker == "ABC" and a.signal_id == b.signal_id


def test_public_time_never_before_event_time():
    t = datetime(2026, 1, 10, tzinfo=timezone.utc)
    s = Signal(ticker="X", strategy="s", event_type="e", direction="bull", strength=10, confidence=0.5,
               expected_horizon=5, event_time=t, public_time=t - timedelta(days=3), source="t")
    assert s.public_time == s.event_time


def test_naive_datetimes_become_utc():
    s = Signal(ticker="X", strategy="s", event_type="e", direction="bear", strength=10, confidence=0.5,
               expected_horizon=5, event_time=datetime(2026, 1, 1), public_time=datetime(2026, 1, 2), source="t")
    assert s.public_time.tzinfo is not None


def test_decay():
    assert decay(0, 5, 30) == 1
    assert abs(decay(5, 5, 30) - 0.5) < 1e-9
    assert decay(31, 5, 30) == 0
    assert decay(-1, 5, 30) == 0


def test_single_strategy_score():
    ts = score_ticker("ABC", [sig("insiders", age_days=0)], CFG, NOW)
    assert ts.score == 64.0 and ts.direction == Direction.BULL and ts.n_strategies == 1


def test_overlapping_signals_same_strategy_not_summed():
    one = score_ticker("ABC", [sig("insiders", age_days=0)], CFG, NOW)
    three = score_ticker("ABC", [sig("insiders", age_days=0, event_type=f"e{i}") for i in range(3)], CFG, NOW)
    assert three.score == one.score


def test_confluence_raises_score():
    one = score_ticker("ABC", [sig("insiders", age_days=0)], CFG, NOW)
    two = score_ticker("ABC", [sig("insiders", age_days=0), sig("contracts", age_days=0, strength=50)], CFG, NOW)
    assert two.score > one.score and two.n_strategies == 2


def test_pair_bonus_applies():
    base = score_ticker("ABC", [sig("insiders", age_days=0), sig("contracts", age_days=0, strength=40)], CFG, NOW)
    pair = score_ticker("ABC", [sig("insiders", age_days=0), sig("money_flow", age_days=0, strength=50)], CFG, NOW)
    assert pair.score > base.score


def test_opposing_strategy_reduces_score():
    base = score_ticker("ABC", [sig("insiders", age_days=0)], CFG, NOW)
    opp = score_ticker("ABC", [sig("insiders", age_days=0), sig("congress", "bear", 60, 0.5, 0)], CFG, NOW)
    assert opp.score < base.score and opp.direction == Direction.BULL


def test_low_liquidity_penalty():
    liquid = score_ticker("ABC", [sig("insiders", age_days=0)], CFG, NOW, liquid=True)
    illiquid = score_ticker("ABC", [sig("insiders", age_days=0)], CFG, NOW, liquid=False)
    assert illiquid.score == liquid.score * 0.5


def test_future_signals_are_ignored():
    future = sig("insiders", age_days=-2)
    assert score_ticker("ABC", [future], CFG, NOW).score == 0


def test_disabled_strategy_ignored():
    assert score_ticker("ABC", [sig("social", age_days=0)], CFG, NOW).score == 0


def test_priority_combo():
    sigs = [sig("insiders", event_type="insider_cluster", age_days=0),
            sig("money_flow", sub_type="sched_13d", event_type="activist_stake", age_days=0)]
    assert score_ticker("ABC", sigs, CFG, NOW).priority_combo


def test_scoring_config_from_yaml(settings):
    cfg = ScoringConfig.from_settings(settings.raw)
    assert "insiders" in cfg.strategy_weights
    raw = {**settings.raw, "strategies": {**settings.raw["strategies"], "structural": {"enabled": False, "weight": 0.7}}}
    assert "structural" not in ScoringConfig.from_settings(raw).strategy_weights  # desligada → fora
    assert frozenset({"money_flow", "insiders"}) in cfg.pair_bonus
    assert cfg.priority_combos and cfg.priority_combos[0][0] == ("insiders", "insider_cluster")


def test_store_roundtrip_and_dedup(store):
    a, b = sig("insiders", ticker="AAA"), sig("contracts", ticker="BBB")
    assert len(store.save_signals([a, b])) == 2
    assert store.save_signals([a]) == []  # já conhecido
    loaded = store.load_signals(ticker="AAA")
    assert len(loaded) == 1 and loaded[0].signal_id == a.signal_id and loaded[0].direction == Direction.BULL


def test_source_health(store):
    store.record_health("quiver:insiders", ok=False, error="boom")
    store.record_health("quiver:insiders", ok=False, error="boom")
    r = store.query("SELECT * FROM source_health").row(0, named=True)
    assert r["consecutive_failures"] == 2
    store.record_health("quiver:insiders", ok=True, rows=5)
    r = store.query("SELECT * FROM source_health").row(0, named=True)
    assert r["consecutive_failures"] == 0 and r["last_nonempty"] is not None


def test_store_sequential_queries_duckdb2(store):
    """Regressão: no DuckDB 2.0 um resultado por consumir bloqueia o pedido seguinte."""
    import polars as pl
    from datetime import date
    from radar.core.prices import last_close, trailing_return
    store.upsert_df("prices_daily", pl.DataFrame({
        "ticker": ["A", "A"], "date": [date(2026, 1, 2), date(2026, 2, 2)], "open": [1.0, 1.0], "high": [1.0, 1.0],
        "low": [1.0, 1.0], "close": [10.0, 8.0], "volume": [1.0, 1.0], "vwap": [1.0, 1.0], "transactions": [1, 1]}))
    assert abs(trailing_return(store, "A", date(2026, 2, 10)) + 0.2) < 1e-9
    assert last_close(store, "A")[1] == 8.0
    store.record_health("x", ok=True, rows=1)
    assert store.save_signals([sig("insiders", ticker="A")])


def test_secrets_repr_hides_values():
    from radar.core.config import Secrets
    s = Secrets(quiver_api_key="supersecretkey123")
    assert "supersecretkey123" not in repr(s)
