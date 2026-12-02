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
        self.closes, self.closed, self.stops = closes, [], []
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

    def update_stop(self, pid, rate, request_id=None, trailing=False):
        self.stops.append((pid, rate, trailing))
        self.pos[0]["stopLossRate"] = rate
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
    r1 = cv.review(st, c, now=NOW, notify=msgs.append, auto_close=True, tighten=False)
    assert r1["strategy"][0] == "Tendência" and r1["ticker"][0] == "XYZ" and not c.closed
    cv.review(st, c, now=NOW + timedelta(hours=4), count_day=False, auto_close=True, tighten=False)
    assert not c.closed
    cv.review(st, c, now=NOW + timedelta(days=1), notify=msgs.append, auto_close=True, tighten=False)
    assert c.closed == [11] and msgs and "fechei XYZ" in msgs[0]
    assert st.query("SELECT status FROM tf_trades")["status"][0] == "closed"
    assert st.query("SELECT * FROM position_closes").height == 1


def test_review_never_closes_young_positions():
    st = _store()
    c = FakeClient(DOWN, NOW - timedelta(days=1))
    for d in range(2):
        cv.review(st, c, now=NOW + timedelta(days=d), auto_close=True, tighten=False)
    assert not c.closed


def test_daily_trend_filter_for_247():
    from radar.trading.trend_follow import daily_trend_ok
    assert daily_trend_ok(UP)[0]
    ok, why = daily_trend_ok(DOWN)
    assert not ok and "MM20" in why
    assert daily_trend_ok(UP[:10])[0]          # sem histórico: não bloqueia


def test_low_conviction_tightens_stop_instead_of_closing():
    st = _store()
    c = FakeClient(DOWN, NOW - timedelta(days=10))
    c.pos[0]["stopLossRate"] = 90.0                            # stop a ~11% do preço (101)
    msgs = []
    for d in range(3):                                         # 3 dias fracos: nunca fecha (auto_close desligado)
        r = cv.review(st, c, now=NOW + timedelta(days=d), notify=msgs.append)
    assert not c.closed
    assert len(c.stops) == 1                                   # aperta uma vez; depois "já apertado"
    pid, rate, trailing = c.stops[0]
    assert pid == 11 and trailing and 101 * 0.95 <= rate <= 101 * 0.98
    assert "já apertado" in r["action"][0] and "2.ª oportunidade" in msgs[0]


def test_tightened_stop_never_loosens():
    assert cv.tightened_stop("long", 100, 99, 0.03) is None    # stop atual já mais perto
    assert cv.tightened_stop("long", 100, 90, 0.03) == 97.0
    assert cv.tightened_stop("short", 100, 110, 0.03) == 103.0
    assert cv.tightened_stop("short", 100, 101, 0.03) is None
    assert cv.tight_distance(UP) == 0.02 and cv.tight_distance(None) == 0.035



def test_breakeven_all_at_plus_5pct():
    cv._BEST.clear()
    st = _store()
    c = FakeClient(UP, NOW - timedelta(days=2))
    p = c.pos[0]
    p.update({"openRate": 100.0, "stopLossRate": 90.0, "unrealizedPnL": {"closeRate": 103.9}})
    assert cv.breakeven_all(st, c, now=NOW) == []                     # +3,9%: ainda não (regra: +4%)
    p["unrealizedPnL"]["closeRate"] = 104.2
    msgs = []
    assert cv.breakeven_all(st, c, now=NOW, notify=msgs.append) == ["XYZ"]
    assert c.stops == [(11, 100.0, True)] and "break-even" in msgs[0]
    assert cv.breakeven_all(st, c, now=NOW, trail={"enabled": False}) == []   # já em break-even: não repete
    p.update({"isBuy": False, "openRate": 100.0, "stopLossRate": 110.0, "unrealizedPnL": {"closeRate": 94.0}})
    assert cv.breakeven_all(st, c, now=NOW) == ["XYZ"] and c.stops[-1] == (11, 100.0, True)   # short



def test_breakeven_when_peak_touched_between_checks():
    """Caso do petróleo (2026-12-02): entrada 83,12, máximo de 1h 87,36 (+5,1%), preço agora 86,55 (+4,1%)."""
    cv._BEST.clear()
    st = _store()
    c = FakeClient(UP, NOW - timedelta(days=1))
    opened = (NOW - timedelta(days=1)).strftime("%Y-%m-%dT%H")
    c.pos[0].update({"openRate": 83.12, "stopLossRate": 79.08, "unrealizedPnL": {"closeRate": 86.55},
                     "openDateTime": opened + ":05:00Z"})
    c.candles = lambda iid, interval, count: [
        {"fromDate": f"{opened}:00:00Z", "high": 84.0, "low": 83.0, "close": 83.9},
        {"fromDate": NOW.strftime("%Y-%m-%dT%H") + ":00:00Z", "high": 87.36, "low": 86.0, "close": 86.6}]
    assert cv.breakeven_all(st, c, now=NOW) == ["XYZ"] and c.stops[-1] == (11, 83.12, True)
    c.pos[0]["unrealizedPnL"]["closeRate"] = 86.0
    c.pos[0]["stopLossRate"] = 79.0
    cv._BEST.clear()
    c.pos[0]["unrealizedPnL"]["closeRate"] = 85.5
    c.candles = lambda iid, interval, count: [{"fromDate": f"{opened}:00:00Z", "high": 86.3, "low": 83.0}]
    n = len(c.stops)
    assert cv.breakeven_all(st, c, now=NOW) == [] and len(c.stops) == n          # +3,8% no máximo: não mexe


def test_profit_trail_stop_locks_half_of_best_gain():
    """Petróleo: entrada 83,12, máximo 87,36, preço 86,23 → tranca ≥ 50% do ganho (85,24), não fica na entrada."""
    new = cv.profit_trail_stop(1, 83.12, 87.36, 86.23, None)
    assert 85.2 <= new < 86.23 * 0.996
    assert cv.profit_trail_stop(1, 100, 104, 103, None) >= 102             # tranca metade do ganho, acima da entrada
    assert cv.profit_trail_stop(1, 100, 120, 105, None) <= 105 * 0.995     # nunca acima do preço (eToro recusa)
    sh = cv.profit_trail_stop(-1, 100, 90, 92, None)                      # short: espelho
    assert 92 * 1.005 <= sh <= 95


def test_breakeven_all_trails_profit_after_breakeven():
    cv._BEST.clear(); cv._TRAIL_NOTIFIED.clear()
    st = _store()
    c = FakeClient(UP, NOW - timedelta(days=1))
    opened = (NOW - timedelta(days=1)).strftime("%Y-%m-%dT%H")
    c.pos[0].update({"openRate": 83.12, "stopLossRate": 84.0, "unrealizedPnL": {"closeRate": 86.23},
                     "openDateTime": opened + ":05:00Z"})
    c.candles = lambda iid, interval, count: [
        {"fromDate": NOW.strftime("%Y-%m-%dT%H") + ":00:00Z", "high": 87.36, "low": 86.0, "close": 86.6}]
    msgs = []
    assert cv.breakeven_all(st, c, now=NOW, notify=msgs.append) == ["XYZ"]
    pid, rate, trailing = c.stops[-1]
    assert trailing and rate >= 85.2 and "trailing de lucro" in msgs[0]
    n = len(c.stops)
    assert cv.breakeven_all(st, c, now=NOW, notify=msgs.append) == [] and len(c.stops) == n   # sem melhoria: não mexe
    c.pos[0]["unrealizedPnL"]["closeRate"] = 90.0                           # novo máximo → stop sobe
    assert cv.breakeven_all(st, c, now=NOW, notify=msgs.append) == ["XYZ"] and c.stops[-1][1] > rate
    assert len(msgs) == 1                                                   # só avisa uma vez no Telegram
