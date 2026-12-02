from collections import Counter
from datetime import date, datetime, timezone

import polars as pl

from radar.core.prices import last_closed_session
from radar.core.store import Store
from radar.trading import exposure
from radar.trading import trend_follow as tf


def test_last_closed_session_includes_today_after_close():
    """Bug de 2026-12-02: o job das 23:15 Lisboa (18:15 NY) só ia até ontem → preços sempre 1 dia atrasados."""
    assert last_closed_session(datetime(2026, 12, 1, 23, 15, tzinfo=timezone.utc)) == date(2026, 12, 1)
    assert last_closed_session(datetime(2026, 12, 2, 14, 0, tzinfo=timezone.utc)) == date(2026, 12, 1)   # 9:00 NY
    assert last_closed_session(datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)) == date(2026, 12, 4)   # sábado
    assert last_closed_session(datetime(2026, 11, 26, 23, 0, tzinfo=timezone.utc)) == date(2026, 11, 25)  # Thanksgiving


def test_group_cap_counts_all_strategies():
    st = Store(":memory:")
    tf.ensure(st)
    rows = [{"trade_id": f"tf|{t}|d", "ticker": t, "status": "open"} for t in ("SPX500", "DJ30", "GER40", "BTC", "ZS")]
    st.upsert_df("tf_trades", pl.DataFrame(rows))
    sectors = {"ZS": "Technology", "PANW": "Technology"}
    c = exposure.open_groups(st, sectors)
    assert c["índices"] == 3 and c["cripto"] == 1 and c["setor: Technology"] == 1
    assert not exposure.allows("NSDQ100", c)[0]                      # 4.º índice → bloqueado
    assert exposure.allows("ETH", c)[0]
    assert exposure.allows("PANW", c, sectors)[0]
    assert not exposure.allows("PANW", Counter({"setor: Technology": 3}), sectors)[0]
    assert exposure.allows("XYZ", c, sectors)[0]                     # sem setor conhecido → sem limite


def test_trend_uses_cash_above_reserve_only():
    assert tf.usable_cash(40_000, 100_000) == 10_000                 # reserva 30% do capital
    assert tf.usable_cash(20_000, 100_000) == 0.0
    assert tf.usable_cash(40_000, 100_000, reserve=0) == 40_000
    assert tf.RISK_PCT == 0.005
