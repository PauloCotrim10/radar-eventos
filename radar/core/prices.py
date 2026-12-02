"""Preços diários (Massive grouped daily) e utilidades de retorno."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from radar.core.logging import get_logger
from radar.core.store import Store
from radar.sources.massive import MassiveSource

log = get_logger("prices")


def weekdays(start: date, end: date):
    d = start
    while d <= end:
        if d.weekday() < 5:
            yield d
        d += timedelta(days=1)


def backfill_prices(store: Store, massive: MassiveSource, start: date, end: date | None = None,
                    only_missing: bool = True) -> int:
    """Um pedido por dia útil; feriados devolvem vazio (e ficam em cache, não se repetem)."""
    end = end or date.today() - timedelta(days=1)
    have = store.price_dates() if only_missing else set()
    days = [d for d in weekdays(start, end) if d not in have]
    total = 0
    for i, d in enumerate(days, 1):
        df = massive.grouped_daily(d)
        if not df.is_empty():
            total += store.upsert_df("prices_daily", df)
        if i % 100 == 0:
            log.info("prices_progress", done=i, of=len(days), rows=total, last=str(d))
    log.info("prices_backfill_done", days=len(days), rows=total)
    return total


def last_closed_session(now: datetime | None = None) -> date:
    """Último dia útil cuja sessão de NY já fechou (16:15 NY, margem para o fecho e o leilão)."""
    from zoneinfo import ZoneInfo

    from radar.paper.brokers import NYSE_HOLIDAYS
    ny = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("America/New_York"))
    d = ny.date() if ny.time() >= time(16, 15) else ny.date() - timedelta(days=1)
    while d.weekday() >= 5 or d in NYSE_HOLIDAYS:
        d -= timedelta(days=1)
    return d


def trailing_return(store: Store, ticker: str, on: date, days: int = 60) -> float | None:
    """Retorno do fecho de ~`days` dias antes até ao último fecho ANTES de `on` (sem look-ahead)."""
    r = store.one("""
        WITH p AS (SELECT date, close FROM prices_daily WHERE ticker = ? AND date < ? AND date >= ?)
        SELECT (SELECT close FROM p ORDER BY date DESC LIMIT 1) / (SELECT close FROM p ORDER BY date LIMIT 1) - 1
    """, [ticker, on, on - timedelta(days=days)])
    return float(r[0]) if r and r[0] is not None else None


def last_return(store: Store, ticker: str) -> float | None:
    """Retorno do último fecho face ao anterior (None se não houver dois fechos)."""
    r = store.query("SELECT close FROM prices_daily WHERE ticker = ? ORDER BY date DESC LIMIT 2", [ticker.upper()])
    if r.height < 2 or not r["close"][1]:
        return None
    return float(r["close"][0] / r["close"][1] - 1)


def last_close(store: Store, ticker: str) -> tuple[date, float] | None:
    r = store.one("SELECT date, close FROM prices_daily WHERE ticker = ? ORDER BY date DESC LIMIT 1", [ticker])
    return (r[0], float(r[1])) if r else None
