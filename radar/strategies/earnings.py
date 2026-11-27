"""Módulo E — resultados e deriva pós-resultados (PEAD).

Sinal quando há surpresa forte nos resultados (EPS e/ou receita vs estimativa, Finnhub) E o mercado
confirma no dia de reação: retorno anormal vs SPY no mesmo sentido e volume anormal (Massive, preços diários).

Dia de reação: resultados "amc" (depois do fecho) → sessão seguinte; "bmo"/"dmh"/sem hora → a própria data.
`public_time` = fecho do dia de reação (é quando se sabe que o mercado confirmou); horizonte 60 dias.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Callable

import polars as pl

from radar.core.signal import Direction, Signal
from radar.strategies.base import StrategyModule, to_utc


def _surprise(actual, estimate, floor: float) -> float | None:
    if actual is None or estimate is None:
        return None
    return (actual - estimate) / max(abs(estimate), floor)


def reaction_day(report: date, hour: str | None, trading_days: list[date]) -> date | None:
    """Primeira sessão em que o mercado pôde reagir (lista de sessões ordenada)."""
    after = (hour or "").lower() == "amc"
    for d in trading_days:
        if (d > report) if after else (d >= report):
            return d
    return None


def reaction_metrics(prices: pl.DataFrame, ticker: str, day: date, benchmark: str = "SPY",
                     window: int = 20) -> dict | None:
    """Retorno do dia, retorno anormal vs benchmark e volume / média dos `window` dias anteriores."""
    p = prices.filter(pl.col("ticker") == ticker).sort("date")
    b = prices.filter(pl.col("ticker") == benchmark).sort("date")
    before = p.filter(pl.col("date") < day)
    today = p.filter(pl.col("date") == day)
    bb, bt = b.filter(pl.col("date") < day), b.filter(pl.col("date") == day)
    if today.is_empty() or before.is_empty() or bt.is_empty() or bb.is_empty():
        return None
    ret = float(today["close"][0] / before["close"][-1] - 1)
    bret = float(bt["close"][0] / bb["close"][-1] - 1)
    avg_vol = before.tail(window)["volume"].mean()
    return {"ret": ret, "abn": ret - bret, "vol_x": float(today["volume"][0] / avg_vol) if avg_vol else None}


def earnings_events(cal: pl.DataFrame, prices: pl.DataFrame, meta: dict[str, dict], min_eps_surprise: float = 0.10,
                    min_rev_surprise: float = 0.03, min_abnormal: float = 0.03, min_volume_x: float = 1.5,
                    benchmark: str = "SPY") -> pl.DataFrame:
    if cal.is_empty() or prices.is_empty():
        return pl.DataFrame()
    days = sorted(prices.filter(pl.col("ticker") == benchmark)["date"].unique().to_list())
    rows = []
    for r in cal.iter_rows(named=True):
        t = (r["symbol"] or "").upper()
        if not meta.get(t, {}).get("liquid") or not meta.get(t, {}).get("cap_bucket"):
            continue
        eps_s = _surprise(r["epsActual"], r["epsEstimate"], 0.01)
        rev_s = _surprise(r["revenueActual"], r["revenueEstimate"], 1.0)
        if eps_s is None and rev_s is None:
            continue  # ainda sem valores reais
        sign = 0
        if eps_s is not None and abs(eps_s) >= min_eps_surprise:
            sign = 1 if eps_s > 0 else -1
        if rev_s is not None and abs(rev_s) >= min_rev_surprise:
            rs = 1 if rev_s > 0 else -1
            if sign and rs != sign:
                continue  # EPS e receita em sentidos opostos: sem leitura clara
            sign = sign or rs
        if not sign:
            continue
        report = date.fromisoformat(str(r["date"])[:10])
        rday = reaction_day(report, r["hour"], days)
        if rday is None:
            continue
        m = reaction_metrics(prices, t, rday, benchmark)
        if not m or m["vol_x"] is None:
            continue
        if sign * m["abn"] < min_abnormal or m["vol_x"] < min_volume_x:
            continue  # o mercado não confirmou a surpresa
        rows.append({"ticker": t, "report_date": report, "hour": r["hour"], "reaction_day": rday,
                     "eps_surprise": eps_s, "rev_surprise": rev_s, "sign": sign, **m,
                     "eps_actual": r["epsActual"], "eps_estimate": r["epsEstimate"],
                     "quarter": r.get("quarter"), "year": r.get("year")})
    return pl.DataFrame(rows) if rows else pl.DataFrame()


class EarningsModule(StrategyModule):
    name = "earnings_pead"
    source = "finnhub+massive"

    def __init__(self, finnhub=None, params=None, ticker_meta=None,
                 prices_loader: Callable[[list[str], date], pl.DataFrame] | None = None, today: date | None = None):
        super().__init__(params, ticker_meta)
        self.finnhub, self.prices_loader, self._today = finnhub, prices_loader, today

    def fetch(self) -> pl.DataFrame:
        today = self._today or date.today()
        return self.finnhub.earnings_calendar(today - timedelta(days=int(self.params.get("lookback_days", 4))), today)

    def detect(self, raw: pl.DataFrame) -> pl.DataFrame:
        if raw.is_empty() or self.prices_loader is None:
            return pl.DataFrame()
        tickers = sorted({s.upper() for s in raw["symbol"].drop_nulls().to_list()})
        start = min(date.fromisoformat(str(d)[:10]) for d in raw["date"].to_list()) - timedelta(days=45)
        prices = self.prices_loader(tickers + [self.params.get("benchmark", "SPY")], start)
        p = self.params
        return earnings_events(raw, prices, self.ticker_meta, float(p.get("min_eps_surprise", 0.10)),
                               float(p.get("min_rev_surprise", 0.03)), float(p.get("min_abnormal_return", 0.03)),
                               float(p.get("min_volume_multiple", 1.5)), p.get("benchmark", "SPY"))

    def to_signals(self, events: pl.DataFrame) -> list[Signal]:
        out = []
        for r in events.iter_rows(named=True):
            bull = r["sign"] > 0
            eps = abs(r["eps_surprise"] or 0)
            strength = min(100.0, 40 + min(30, eps * 100) + min(20, abs(r["abn"]) * 200)
                           + (10 if self.meta(r["ticker"]).get("cap_bucket") in ("micro", "small", "mid") else 0))
            close = to_utc(r["reaction_day"]).replace(hour=21)  # fecho de NY ≈ 21:00 UTC
            out.append(Signal(
                ticker=r["ticker"], strategy=self.name, event_type="earnings_surprise",
                direction=Direction.BULL if bull else Direction.BEAR, strength=round(strength, 1),
                confidence=0.5 if r["eps_surprise"] is not None and r["rev_surprise"] is not None else 0.4,
                expected_horizon=60, event_time=to_utc(r["report_date"]), public_time=close, source="finnhub:earnings",
                evidence=[f"https://finnhub.io/quote/{r['ticker']}", f"https://www.tradingview.com/symbols/{r['ticker']}/"],
                meta={"eps_surprise": None if r["eps_surprise"] is None else round(r["eps_surprise"], 4),
                      "rev_surprise": None if r["rev_surprise"] is None else round(r["rev_surprise"], 4),
                      "abnormal_return": round(r["abn"], 4), "return": round(r["ret"], 4),
                      "volume_x": round(r["vol_x"], 2), "hour": r["hour"], "reaction_day": str(r["reaction_day"]),
                      "eps_actual": r["eps_actual"], "eps_estimate": r["eps_estimate"],
                      "dedup_key": f"{r['year']}Q{r['quarter']}"},
            ))
        return out


def prices_window_loader(store) -> Callable[[list[str], date], pl.DataFrame]:
    def load(tickers: list[str], start: date) -> pl.DataFrame:
        return store.query("SELECT ticker, date, close, volume FROM prices_daily WHERE date >= ? "
                           "AND ticker IN (SELECT unnest(?))", [start, tickers])
    return load
