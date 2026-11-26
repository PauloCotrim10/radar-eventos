"""Universo de tickers: referência Massive (ativos + deslistados) + liquidez calculada dos preços.

O CIK vem na própria referência da Massive (campo `cik`), por isso não precisamos da SEC para o mapear.
Market cap e setor (SIC) vêm de `ticker_details`, pedido só para os tickers líquidos (poupa pedidos).
"""

from __future__ import annotations

from datetime import datetime, timezone

import polars as pl

from radar.core.logging import get_logger
from radar.core.store import Store
from radar.sources.massive import MassiveSource

log = get_logger("universe")

EXCHANGES = {"XNYS", "XNAS", "XASE", "ARCX", "BATS"}
TYPES = {"CS", "ADRC", "ETF"}  # ações comuns, ADRs e ETFs (benchmarks)

# SIC → setor largo (primeiros 2 dígitos)
SIC_SECTORS = [
    (1, 9, "Agricultura"), (10, 14, "Mineração/Energia"), (15, 17, "Construção"),
    (20, 39, "Indústria"), (40, 49, "Transportes/Utilities/Telecom"), (50, 51, "Grossista"),
    (52, 59, "Retalho"), (60, 67, "Financeiro"), (70, 89, "Serviços/Tecnologia"), (91, 99, "Público"),
]


def sic_to_sector(sic: str | None) -> str | None:
    if not sic or not str(sic)[:2].isdigit():
        return None
    two = int(str(sic)[:2])
    for lo, hi, name in SIC_SECTORS:
        if lo <= two <= hi:
            return name
    return None


def cap_bucket(market_cap: float | None, buckets: dict[str, list]) -> str | None:
    if not market_cap:
        return None
    for name, (lo, hi) in buckets.items():
        if market_cap >= (lo or 0) and (hi is None or market_cap < hi):
            return name
    return None


def refresh_reference(store: Store, massive: MassiveSource) -> int:
    now = datetime.now(timezone.utc)
    rows = []
    for active in (True, False):
        for t in massive.iter_tickers(active=active):
            if t.get("type") not in TYPES:
                continue
            if active and t.get("primary_exchange") not in EXCHANGES:
                continue
            rows.append({
                "ticker": t["ticker"], "name": t.get("name"), "cik": t.get("cik"),
                "exchange": t.get("primary_exchange"), "type": t.get("type"), "active": bool(t.get("active")),
                "delisted_utc": t.get("delisted_utc"), "updated_at": now,
            })
    schema = {"ticker": pl.Utf8, "name": pl.Utf8, "cik": pl.Utf8, "exchange": pl.Utf8, "type": pl.Utf8,
              "active": pl.Boolean, "delisted_utc": pl.Utf8, "updated_at": pl.Datetime("us", "UTC")}
    df = pl.DataFrame(rows, schema=schema).unique("ticker", keep="first", maintain_order=True)  # ativos prevalecem
    df = df.with_columns(pl.col("delisted_utc").str.slice(0, 19).str.to_datetime(strict=False)
                         .dt.replace_time_zone("UTC"))
    with store._lock:
        store.con.register("_ref_df", df.to_arrow())
        store.con.execute("""
            INSERT INTO tickers (ticker, name, cik, exchange, type, active, delisted_utc, updated_at)
            SELECT ticker, name, cik, exchange, type, active, delisted_utc, updated_at FROM _ref_df
            ON CONFLICT (ticker) DO UPDATE SET name = excluded.name, cik = excluded.cik,
                exchange = excluded.exchange, type = excluded.type, active = excluded.active,
                delisted_utc = excluded.delisted_utc, updated_at = excluded.updated_at
        """).fetchall()
        store.con.unregister("_ref_df")
    log.info("universe_reference", tickers=df.height, active=int(df["active"].sum()))
    return df.height


def refresh_liquidity(store: Store, min_dollar_volume: float, min_price: float) -> int:
    """Volume médio em dólares (20 sessões) e último preço, a partir de prices_daily."""
    store.execute("""
        WITH last20 AS (
            SELECT ticker, date, close, volume,
                   row_number() OVER (PARTITION BY ticker ORDER BY date DESC) AS rn
            FROM prices_daily
        ), agg AS (
            SELECT ticker, avg(close * volume) AS adv, max_by(close, date) AS last_close
            FROM last20 WHERE rn <= 20 GROUP BY ticker
        )
        UPDATE tickers SET avg_dollar_volume_20d = agg.adv, last_price = agg.last_close,
               liquid = (agg.adv >= ? AND agg.last_close >= ?)
        FROM agg WHERE tickers.ticker = agg.ticker
    """, [min_dollar_volume, min_price])
    n = store.query("SELECT count(*) AS n FROM tickers WHERE liquid").item()
    log.info("universe_liquidity", liquid=n)
    return n


def refresh_details(store: Store, massive: MassiveSource, buckets: dict[str, list], limit: int | None = None) -> int:
    """Market cap + SIC para tickers ativos e líquidos (cache de 7 dias por ticker)."""
    todo = store.query("""SELECT ticker FROM tickers WHERE active AND liquid AND type IN ('CS','ADRC')
                          ORDER BY avg_dollar_volume_20d DESC""")["ticker"].to_list()
    if limit:
        todo = todo[:limit]
    rows = []
    for i, t in enumerate(todo, 1):
        try:
            d = massive.ticker_details(t)
        except Exception as exc:  # noqa: BLE001
            log.warning("details_failed", ticker=t, error=str(exc)[:120])
            continue
        mc = d.get("market_cap")
        rows.append({"ticker": t, "market_cap": mc, "sic_code": d.get("sic_code"),
                     "sector": sic_to_sector(d.get("sic_code")), "cap_bucket": cap_bucket(mc, buckets)})
        if i % 250 == 0:
            log.info("details_progress", done=i, total=len(todo))
    if rows:
        df = pl.DataFrame(rows, schema_overrides={"market_cap": pl.Float64})
        with store._lock:
            store.con.register("_det", df.to_arrow())
            store.con.execute("""UPDATE tickers SET market_cap = d.market_cap, sic_code = d.sic_code,
                                 sector = d.sector, cap_bucket = d.cap_bucket
                                 FROM _det d WHERE tickers.ticker = d.ticker""").fetchall()
            store.con.unregister("_det")
    return len(rows)


def ticker_meta(store: Store) -> dict[str, dict]:
    df = store.query("SELECT ticker, liquid, cap_bucket, market_cap, sector, last_price, "
                     "avg_dollar_volume_20d, cik FROM tickers")
    return {r["ticker"]: r for r in df.iter_rows(named=True)}
