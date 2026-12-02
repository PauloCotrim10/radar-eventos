from datetime import datetime, timedelta, timezone

import polars as pl

from radar.core.store import Store
from radar.trading import conviction as cv

NOW = datetime(2026, 12, 10, 21, 20, tzinfo=timezone.utc)
UP = [100 + i for i in range(80)]                 # subida limpa
DOWN = [180 - i for i in range(80)]               # queda limpa


def test_score_long_in_uptrend_is_high_and_downtrend_low():
    hi = cv.score("long", 170, 179, 165, 0.10, UP, UP[-40:])
    lo = cv.score("long", 110, 101, 100, 0.10, DOWN, DOWN[-40:])
    assert hi["conviction"] >= 75 and hi["why"] == "tudo a favor"
    assert lo["conviction"] <= 10 and "MM20" in lo["why"]


def test_score_short_mirrors_long():
    s = cv.score("short", 110, 101, 120, 0.15, DOWN, DOWN[-40:])
    assert s["conviction"] >= 80


def test_score_without_data_is_neutral():
    s = cv.score("long", 100, 100, 90, 0.10, None, None)
    assert 40 <= s["conviction"] <= 60


def test_target_reference():
    assert cv.target_for("Tendência", "long", 100, None) == 130.0
    assert cv.target_for("Short de gaps", "short", 120, 100.0) == 100.0


class FakeClient:
    def __init__(self, closes, opened):
        self.closes, self.closed = closes, []
        self.pos = [{"positionID": 11, "instrumentID": 5, "isBuy": True, "openRate": 110.0, "amount": 1000.0,
                     "leverage": 2, "stopLossRate": 100.0, "openDateTime": opened.isoformat().replace("+00:00", "Z"),
                     "unrealizedPnL": {"pnL": -150.0, "closeRate": 101.0}}]

    def portfolio(self):
        return {"positions": [p for p in self.pos if p["positionID"] not in self.closed]}

    def candles(self, iid, interval, count):
        return [{"fromDate": f"2026-01-01T{i:05d}", "close": c} for i, c in enumerate(self.closes)]

    def close_position(self, pid, iid):
        self.closed.append(pid)
        return {}


def _store():
    st = Store(":memory:")
    st.execute("CREATE TABLE tf_trades (trade_id VARCHAR PRIMARY KEY, ticker VARCHAR, origin VARCHAR, status VARCHAR, "
               "position_id VARCHAR, note VARCHAR, updated_at TIMESTAMPTZ)")
    st.upsert_df("tf_trades", pl.DataFrame([{"trade_id": "tf|X|d", "ticker": "XYZ", "origin": "stock", "status": "open",
                                             "position_id": "11", "note": None, "updated_at": NOW}]))
    return st


def test_review_closes_only_after_confirm_days_and_min_age():
    st = _store()
    c = FakeClient(DOWN, NOW - timedelta(days=10))
    msgs = []
    r1 = cv.review(st, c, now=NOW, notify=msgs.append)
    assert r1["strategy"][0] == "Tendência" and r1["ticker"][0] == "XYZ" and not c.closed
    cv.review(st, c, now=NOW + timedelta(hours=4), count_day=False)          # atualização: não conta dia
    assert not c.closed
    cv.review(st, c, now=NOW + timedelta(days=1), notify=msgs.append)        # 2.º dia fraco → fecha
    assert c.closed == [11] and msgs and "fechei XYZ" in msgs[0]
    assert st.query("SELECT status FROM tf_trades")["status"][0] == "closed"
    assert st.query("SELECT * FROM position_closes").height == 1


def test_review_never_closes_young_positions():
    st = _store()
    c = FakeClient(DOWN, NOW - timedelta(days=1))
    for d in range(2):
        cv.review(st, c, now=NOW + timedelta(days=d))
    assert not c.closed


def test_daily_trend_filter_for_247():
    from radar.trading.trend_follow import daily_trend_ok
    assert daily_trend_ok(UP)[0]
    ok, why = daily_trend_ok(DOWN)
    assert not ok and "MM20" in why
    assert daily_trend_ok(UP[:10])[0]          # sem histórico: não bloqueia
