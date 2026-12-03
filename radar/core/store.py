"""Armazenamento em DuckDB. Tudo em UTC.

O esquema é SQL simples (sem extensões DuckDB-específicas nas tabelas) para facilitar a migração para PostgreSQL.
"""

from __future__ import annotations

import json
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable

import duckdb
import polars as pl

from radar.core.signal import Direction, Signal

SCHEMA = """
CREATE TABLE IF NOT EXISTS tickers (
    ticker VARCHAR PRIMARY KEY,
    name VARCHAR,
    cik VARCHAR,
    exchange VARCHAR,
    type VARCHAR,
    active BOOLEAN,
    delisted_utc TIMESTAMPTZ,
    market_cap DOUBLE,
    sic_code VARCHAR,
    sector VARCHAR,
    avg_dollar_volume_20d DOUBLE,
    last_price DOUBLE,
    cap_bucket VARCHAR,
    liquid BOOLEAN,
    updated_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS prices_daily (
    ticker VARCHAR,
    date DATE,
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
    volume DOUBLE, vwap DOUBLE, transactions BIGINT,
    PRIMARY KEY (ticker, date)
);
CREATE TABLE IF NOT EXISTS signals (
    signal_id VARCHAR PRIMARY KEY,
    ticker VARCHAR,
    strategy VARCHAR,
    sub_type VARCHAR,
    event_type VARCHAR,
    direction VARCHAR,
    strength DOUBLE,
    confidence DOUBLE,
    expected_horizon INTEGER,
    event_time TIMESTAMPTZ,
    public_time TIMESTAMPTZ,
    detected_at TIMESTAMPTZ,
    source VARCHAR,
    evidence VARCHAR,
    raw_payload_ref VARCHAR,
    meta VARCHAR
);
CREATE INDEX IF NOT EXISTS idx_signals_ticker ON signals(ticker);
CREATE INDEX IF NOT EXISTS idx_signals_public ON signals(public_time);
CREATE TABLE IF NOT EXISTS scores (
    ticker VARCHAR,
    computed_at TIMESTAMPTZ,
    score DOUBLE,
    direction VARCHAR,
    n_strategies INTEGER,
    components VARCHAR,
    PRIMARY KEY (ticker, computed_at)
);
CREATE TABLE IF NOT EXISTS alerts (
    alert_id VARCHAR PRIMARY KEY,
    ticker VARCHAR,
    sent_at TIMESTAMPTZ,
    channel VARCHAR,
    kind VARCHAR,
    score DOUBLE,
    text VARCHAR,
    signal_ids VARCHAR,
    delivered BOOLEAN
);
CREATE TABLE IF NOT EXISTS source_health (
    source VARCHAR PRIMARY KEY,
    last_run TIMESTAMPTZ,
    last_success TIMESTAMPTZ,
    last_rows INTEGER,
    last_error VARCHAR,
    consecutive_failures INTEGER,
    last_nonempty TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS raw_events (
    source VARCHAR,
    dataset VARCHAR,
    event_key VARCHAR,
    ticker VARCHAR,
    event_date DATE,
    public_date DATE,
    payload VARCHAR,
    ingested_at TIMESTAMPTZ,
    PRIMARY KEY (source, dataset, event_key)
);
-- 13F: compras "com convicção" (posições novas ou reforços grandes), para o ranking de fundos por alpha
CREATE TABLE IF NOT EXISTS f13f_buys (
    fund VARCHAR,
    ticker VARCHAR,
    filed DATE,          -- data pública (entrega)
    period DATE,         -- trimestre reportado
    value DOUBLE,        -- USD comprados (variação)
    change_pct DOUBLE,   -- variação de ações (NULL = posição nova)
    new_position BOOLEAN,
    PRIMARY KEY (fund, ticker, filed, period)
);
CREATE TABLE IF NOT EXISTS f13f_days (       -- dias do histórico já descarregados
    day DATE PRIMARY KEY,
    pages INTEGER,
    rows INTEGER,
    buys INTEGER,
    done_at TIMESTAMPTZ
);
-- módulo D: ranking diário da App Store (EUA)
CREATE TABLE IF NOT EXISTS appstore_ranks (
    day DATE,
    chart VARCHAR,
    rank INTEGER,
    app_id VARCHAR,
    name VARCHAR,
    artist VARCHAR,
    PRIMARY KEY (day, chart, rank)
);
-- paper trading (Alpaca, conta paper)
CREATE TABLE IF NOT EXISTS paper_watchlist (
    strategy VARCHAR,
    ticker VARCHAR,
    signal_date DATE,
    prev_close DOUBLE,
    vol_x DOUBLE,
    adv20 DOUBLE,
    PRIMARY KEY (strategy, ticker)
);
CREATE TABLE IF NOT EXISTS paper_trades (
    trade_id VARCHAR PRIMARY KEY,
    strategy VARCHAR,
    broker VARCHAR,          -- etoro (demo) | alpaca (paper)
    ticker VARCHAR,
    side VARCHAR,
    qty BIGINT,
    amount DOUBLE,           -- USD investidos na posição
    entry_date DATE,
    ref_price DOUBLE,
    prev_close DOUBLE,
    gap DOUBLE,
    entry_order_id VARCHAR,
    position_id VARCHAR,
    entry_fill DOUBLE,
    stop_order_id VARCHAR,
    stop_price DOUBLE,
    exit_due DATE,
    exit_order_id VARCHAR,
    exit_ref_price DOUBLE,
    exit_fill DOUBLE,
    exit_date DATE,
    status VARCHAR,          -- open | closing | closed | stopped | not_filled
    pnl DOUBLE,
    ret DOUBLE,
    note VARCHAR,
    updated_at TIMESTAMPTZ
);
-- gastos de fontes pagas (radar/core/budget.py): kind 'call' = pedido pago; 'warn80'/'cap' = avisos do mês
CREATE TABLE IF NOT EXISTS api_spend (
    source VARCHAR,
    ts TIMESTAMPTZ,
    kind VARCHAR,
    cost_usd DOUBLE,
    units DOUBLE,
    note VARCHAR
);
-- módulo A (social): contagens de menções por fonte, palavra-chave e período (hora ou dia)
CREATE TABLE IF NOT EXISTS social_counts (
    source VARCHAR,
    keyword VARCHAR,
    ts TIMESTAMPTZ,        -- início do período (UTC)
    granularity VARCHAR,   -- 'hour' | 'day'
    count DOUBLE,
    authors DOUBLE,        -- autores únicos (quando a fonte os dá; deteção de bots)
    PRIMARY KEY (source, keyword, ts, granularity)
);
CREATE TABLE IF NOT EXISTS fund_alpha (      -- ranking atual dos fundos (recalculado todos os dias)
    fund VARCHAR PRIMARY KEY,
    as_of DATE,
    n_buys INTEGER,
    n_periods INTEGER,
    alpha_60 DOUBLE,
    alpha_90 DOUBLE,
    hit_90 DOUBLE,
    shrunk_alpha DOUBLE,
    weight DOUBLE,
    rank INTEGER
);
"""


MIGRATIONS = [("paper_trades.broker", "VARCHAR"), ("paper_trades.amount", "DOUBLE"),
              ("paper_trades.position_id", "VARCHAR"), ("paper_trades.exit_ref_price", "DOUBLE")]


class Store:
    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        self._lock = threading.RLock()
        self.con = duckdb.connect(self.path)
        self.con.execute("SET TimeZone='UTC'").fetchall()
        self.con.execute(SCHEMA)
        for col, typ in MIGRATIONS:  # colunas acrescentadas depois de as tabelas existirem
            self.con.execute(f"ALTER TABLE {col.split('.')[0]} ADD COLUMN IF NOT EXISTS {col.split('.')[1]} {typ}").fetchall()

    def close(self) -> None:
        self.con.close()

    # --------------------------------------------------------------- genérico
    def query(self, sql: str, params: list | None = None) -> pl.DataFrame:
        with self._lock:
            return pl.from_arrow(self.con.execute(sql, params or []).to_arrow_table())

    def execute(self, sql: str, params: list | None = None) -> None:
        with self._lock:
            self.con.execute(sql, params or []).fetchall()

    def one(self, sql: str, params: list | None = None) -> tuple | None:
        """Primeira linha. Lê tudo (DuckDB 2.0 recusa novos pedidos com resultados por consumir)."""
        with self._lock:
            rows = self.con.execute(sql, params or []).fetchall()
        return rows[0] if rows else None

    def upsert_df(self, table: str, df: pl.DataFrame) -> int:
        if df.is_empty():
            return 0
        with self._lock:
            self.con.register("_upsert_df", df.to_arrow())
            cols = ", ".join(f'"{c}"' for c in df.columns)
            self.con.execute(f"INSERT OR REPLACE INTO {table} ({cols}) SELECT {cols} FROM _upsert_df").fetchall()
            self.con.unregister("_upsert_df")
        return df.height

    # --------------------------------------------------------------- sinais
    def save_signals(self, signals: Iterable[Signal]) -> list[str]:
        """Grava só sinais novos e devolve os seus IDs (os já conhecidos mantêm a 1.ª deteção)."""
        rows = [
            {
                "signal_id": s.signal_id, "ticker": s.ticker, "strategy": s.strategy, "sub_type": s.sub_type,
                "event_type": s.event_type, "direction": s.direction.value, "strength": s.strength,
                "confidence": s.confidence, "expected_horizon": s.expected_horizon,
                "event_time": s.event_time, "public_time": s.public_time, "detected_at": s.detected_at,
                "source": s.source, "evidence": json.dumps(s.evidence), "raw_payload_ref": s.raw_payload_ref,
                "meta": json.dumps(s.meta, default=str),
            }
            for s in signals
        ]
        if not rows:
            return []
        rows = list({r["signal_id"]: r for r in rows}.values())
        ids = [r["signal_id"] for r in rows]
        with self._lock:
            existing = {r[0] for r in self.con.execute(
                "SELECT signal_id FROM signals WHERE signal_id IN (SELECT unnest(?))", [ids]).fetchall()}
        new_rows = [r for r in rows if r["signal_id"] not in existing]
        if new_rows:
            self.upsert_df("signals", pl.DataFrame(new_rows, infer_schema_length=None))
        return [r["signal_id"] for r in new_rows]

    def load_signals(self, since: datetime | None = None, until: datetime | None = None,
                     ticker: str | None = None, strategy: str | None = None) -> list[Signal]:
        sql, params = "SELECT * FROM signals WHERE 1=1", []
        if since:
            sql += " AND public_time >= ?"; params.append(since)
        if until:
            sql += " AND public_time <= ?"; params.append(until)
        if ticker:
            sql += " AND ticker = ?"; params.append(ticker.upper())
        if strategy:
            sql += " AND strategy = ?"; params.append(strategy)
        df = self.query(sql + " ORDER BY public_time", params)
        out = []
        for r in df.iter_rows(named=True):
            r["evidence"] = json.loads(r["evidence"] or "[]")
            r["meta"] = json.loads(r["meta"] or "{}")
            r["direction"] = Direction(r["direction"])
            out.append(Signal(**r))
        return out

    # --------------------------------------------------------------- preços
    def last_price_date(self) -> date | None:
        r = self.one("SELECT max(date) FROM prices_daily")
        return r[0] if r else None

    def price_dates(self) -> set[date]:
        with self._lock:          # 2026-12-03: sem o cadeado colidia com outros jobs ("connection is busy")
            return {r[0] for r in self.con.execute("SELECT DISTINCT date FROM prices_daily").fetchall()}

    # --------------------------------------------------------------- saúde das fontes
    def record_health(self, source: str, ok: bool, rows: int = 0, error: str | None = None) -> None:
        now = datetime.now(timezone.utc)
        with self._lock:
            cur = self.one("SELECT consecutive_failures, last_success, last_nonempty FROM source_health "
                           "WHERE source = ?", [source])
            fails = 0 if ok else ((cur[0] if cur else 0) + 1)
            last_success = now if ok else (cur[1] if cur else None)
            last_nonempty = now if (ok and rows > 0) else (cur[2] if cur else None)
            self.execute(
                "INSERT OR REPLACE INTO source_health VALUES (?, ?, ?, ?, ?, ?, ?)",
                [source, now, last_success, rows, None if ok else (error or "")[:500], fails, last_nonempty],
            )
