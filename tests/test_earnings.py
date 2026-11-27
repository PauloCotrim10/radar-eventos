"""Dia 2 — módulo E (resultados / PEAD)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import polars as pl

from radar.core.signal import Direction
from radar.sources.finnhub import CAL_SCHEMA
from radar.strategies.earnings import EarningsModule, earnings_events, reaction_day

META = {t: {"liquid": True, "cap_bucket": "small", "market_cap": 1e9} for t in ("BEAT", "MISS", "MEH", "NOVOL")}


def _prices(day_moves: dict[str, tuple[float, float]], start=date(2026, 10, 1), n=40) -> pl.DataFrame:
    """Sessões seg–sex; no último dia cada ticker tem (retorno, múltiplo de volume)."""
    days = [start + timedelta(days=i) for i in range(n * 2) if (start + timedelta(days=i)).weekday() < 5][:n]
    rows = []
    for t in ["SPY", *day_moves]:
        px = 100.0
        for i, d in enumerate(days):
            last = i == len(days) - 1
            ret, vx = day_moves.get(t, (0.01, 1.0)) if last else (0.0, 1.0)
            if t == "SPY" and last:
                ret, vx = 0.01, 1.0
            px *= 1 + ret
            rows.append({"ticker": t, "date": d, "close": px, "volume": 1e6 * vx})
    return pl.DataFrame(rows), days


def _cal(rows):
    return pl.DataFrame(rows, schema=CAL_SCHEMA)


def test_reaction_day_amc_vs_bmo():
    days = [date(2026, 11, 24), date(2026, 11, 25), date(2026, 11, 27)]
    assert reaction_day(date(2026, 11, 25), "amc", days) == date(2026, 11, 27)  # 26 é feriado
    assert reaction_day(date(2026, 11, 25), "bmo", days) == date(2026, 11, 25)
    assert reaction_day(date(2026, 11, 27), "amc", days) is None  # ainda não houve sessão de reação


def test_earnings_events_need_surprise_and_confirmation():
    prices, days = _prices({"BEAT": (0.09, 3.0), "MISS": (-0.08, 2.5), "MEH": (0.09, 3.0), "NOVOL": (0.09, 1.1)})
    last = days[-1]
    cal = _cal([
        {"symbol": "BEAT", "date": str(last), "hour": "bmo", "epsActual": 1.30, "epsEstimate": 1.00,
         "revenueActual": 110.0, "revenueEstimate": 100.0, "quarter": 3, "year": 2026},
        {"symbol": "MISS", "date": str(days[-2]), "hour": "amc", "epsActual": 0.50, "epsEstimate": 0.80,
         "revenueActual": None, "revenueEstimate": None, "quarter": 3, "year": 2026},
        {"symbol": "MEH", "date": str(last), "hour": "bmo", "epsActual": 1.01, "epsEstimate": 1.00,
         "revenueActual": 100.5, "revenueEstimate": 100.0, "quarter": 3, "year": 2026},   # sem surpresa
        {"symbol": "NOVOL", "date": str(last), "hour": "bmo", "epsActual": 2.0, "epsEstimate": 1.0,
         "revenueActual": None, "revenueEstimate": None, "quarter": 3, "year": 2026},     # volume normal
        {"symbol": "OTC", "date": str(last), "hour": "bmo", "epsActual": 2.0, "epsEstimate": 1.0,
         "revenueActual": None, "revenueEstimate": None, "quarter": 3, "year": 2026},     # fora do universo
    ])
    ev = earnings_events(cal, prices, META)
    got = {r["ticker"]: r for r in ev.iter_rows(named=True)}
    assert set(got) == {"BEAT", "MISS"}
    assert got["BEAT"]["sign"] == 1 and abs(got["BEAT"]["abn"] - 0.08) < 1e-9 and got["BEAT"]["vol_x"] == 3.0
    assert got["MISS"]["sign"] == -1 and got["MISS"]["reaction_day"] == last  # amc → sessão seguinte


def test_eps_and_revenue_disagree_is_skipped():
    prices, days = _prices({"BEAT": (0.09, 3.0)})
    cal = _cal([{"symbol": "BEAT", "date": str(days[-1]), "hour": "bmo", "epsActual": 1.5, "epsEstimate": 1.0,
                 "revenueActual": 90.0, "revenueEstimate": 100.0, "quarter": 3, "year": 2026}])
    assert earnings_events(cal, prices, META).is_empty()


class FakeFinnhub:
    def __init__(self, cal):
        self.cal = cal

    def earnings_calendar(self, start, end):
        return self.cal


def test_module_signal():
    prices, days = _prices({"BEAT": (0.09, 3.0)})
    cal = _cal([{"symbol": "BEAT", "date": str(days[-1]), "hour": "bmo", "epsActual": 1.30, "epsEstimate": 1.00,
                 "revenueActual": 110.0, "revenueEstimate": 100.0, "quarter": 3, "year": 2026}])
    mod = EarningsModule(FakeFinnhub(cal), {}, META, prices_loader=lambda tickers, start: prices, today=days[-1])
    [s] = mod.run()
    assert s.event_type == "earnings_surprise" and s.direction == Direction.BULL and s.strategy == "earnings_pead"
    assert s.strength == 96.0  # 40 + 30 (EPS +30%) + 16 (anormal 8%) + 10 (small cap)
    assert s.public_time == datetime(days[-1].year, days[-1].month, days[-1].day, 21, tzinfo=timezone.utc)
    assert s.meta["dedup_key"] == "2026Q3" and s.confidence == 0.5
