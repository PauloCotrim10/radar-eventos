"""Momentum de ações (12-1 meses), top 20 — abre só com o SPY em ALTA (bússola R2) — conta eToro DEMO / VIRTUAL.

Aprovado pelo utilizador em 2026-12-03 ("Sim, implementa em paper"), depois da fase 0b com a bússola SPY.
Backtest walk-forward (dez/2024–nov/2026, fora da amostra, dados limpos de saltos falsos): ~50%/ano, drawdown −46%
(no Monte Carlo até −69%). É a parte de ALTO risco da carteira: metade do capital, sem alavancagem.

1. BÚSSOLA (R2, no fecho da sessão anterior): SPY > MM200 e MM50 > MM200 → ALTA; SPY < MM200 e MM50 < MM200 → BAIXA;
   o resto LATERAL. ALTA → (re)abre / rebalanceia de 21 em 21 sessões; LATERAL → mantém o que tem, não abre nada;
   BAIXA → fecha tudo (é só long: em BAIXA a bússola manda shorts, e os shorts perderam no backtest).
2. ESCOLHA (dados diários até ao fecho anterior): ações ordinárias com fecho ≥ $10, volume médio de 20 sessões
   ≥ $30M, ≥ 253 sessões; momentum = fecho de há 21 sessões / fecho de há 252 − 1, > 0. Excluídas as que tiveram um
   salto > 50% num dia no último ano (mudanças de ticker / ajustes errados nos dados; ex.: BNY, LIFE).
   As 20 maiores que existem e abrem na eToro.
3. EXECUÇÃO (dia útil 9:40 NY): fecha as que saíram do top; abre as novas com 1/20 de 50% do capital cada, 1×
   (CFD 1× ou ação real). Stop de catástrofe a −50% (a eToro exige stop; o backtest não tinha stop).
   As que continuam no top não são redimensionadas.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import polars as pl

from radar.core.logging import get_logger
from radar.paper.brokers import nyse_open
from radar.trading import diag
from radar.trading.etoro_util import MIN_ORDER, tradable
from radar.trading.rsi_long import account, quote_ok

log = get_logger("trading.momentum")
NY = ZoneInfo("America/New_York")
LABEL = "eToro DEMO / VIRTUAL"
STRATEGY = "Momentum ações"

TOP_N, LOOKBACK, SKIP, REBAL_SESSIONS = 20, 252, 21, 21
MIN_PRICE, MIN_ADV, MAX_JUMP = 10.0, 30e6, 0.5
CAPITAL_PCT, STOP_PCT = 0.50, 0.50
RUN_TIME = time(9, 40)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS mom_trades (
    trade_id VARCHAR PRIMARY KEY, ticker VARCHAR, rebalance DATE, status VARCHAR, instrument_id BIGINT,
    amount DOUBLE, leverage INTEGER, settlement VARCHAR, ref_price DOUBLE, stop_price DOUBLE, mom DOUBLE,
    entry_order_id VARCHAR, position_id VARCHAR, entry_fill DOUBLE, exit_date DATE, exit_price DOUBLE,
    note VARCHAR, updated_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS mom_rebalances (
    session DATE PRIMARY KEY, regime VARCHAR, picks VARCHAR, opened INTEGER, closed INTEGER, created_at TIMESTAMPTZ
);
"""

STATS_SQL = """
WITH d AS (
    SELECT p.ticker, p.date, p.close, p.volume FROM prices_daily p
    WHERE p.date >= ? AND p.date < ? AND p.close > 0
      AND p.ticker IN (SELECT ticker FROM tickers WHERE type IN ('CS', 'ADRC'))
), w AS (
    SELECT ticker, date, close, close * volume AS dv,
           row_number() OVER (PARTITION BY ticker ORDER BY date DESC) AS rn,
           close / lag(close) OVER (PARTITION BY ticker ORDER BY date) - 1 AS r
    FROM d
)
SELECT ticker, max(date) AS last, count(*) AS n,
       max(CASE WHEN rn = 1 THEN close END) AS close,
       max(CASE WHEN rn = ? THEN close END) AS c_skip,
       max(CASE WHEN rn = ? THEN close END) AS c_look,
       avg(CASE WHEN rn <= 20 THEN dv END) AS adv20,
       max(CASE WHEN rn <= ? THEN abs(r) END) AS max_jump
FROM w GROUP BY ticker
"""


def ensure(store) -> None:
    store.execute(SCHEMA_SQL)


def _upd(store, tid: str, **kw) -> None:
    kw["updated_at"] = datetime.now(timezone.utc)
    store.execute(f"UPDATE mom_trades SET {', '.join(f'{k} = ?' for k in kw)} WHERE trade_id = ?", [*kw.values(), tid])


# ------------------------------------------------------------------------------------------ bússola R2 (pura)
def trend_r2(closes: list[float]) -> str:
    """ALTA: fecho > MM200 e MM50 > MM200 · BAIXA: fecho < MM200 e MM50 < MM200 · senão LATERAL · < 200 fechos → '?'."""
    if not closes or len(closes) < 200:
        return "?"
    c, m50, m200 = closes[-1], sum(closes[-50:]) / 50, sum(closes[-200:]) / 200
    if c > m200 and m50 > m200:
        return "ALTA"
    if c < m200 and m50 < m200:
        return "BAIXA"
    return "LATERAL"


# ------------------------------------------------------------------------------------------ escolha
def load_stats(store, asof: date) -> pl.DataFrame:
    """Estatísticas por ação com os preços diários ANTES de `asof` (até ao fecho da sessão anterior)."""
    return store.query(STATS_SQL, [asof - timedelta(days=420), asof, SKIP + 1, LOOKBACK + 1, LOOKBACK])


def rank(stats: pl.DataFrame) -> pl.DataFrame:
    """Ordena pelo momentum 12-1 meses com os filtros de liquidez e de dados (puro; testável)."""
    if stats.is_empty():
        return stats.with_columns(mom=pl.lit(None, pl.Float64))
    last = stats["last"].max()
    return (stats.filter((pl.col("last") == last) & (pl.col("n") >= LOOKBACK + 1) & (pl.col("close") >= MIN_PRICE)
                         & (pl.col("adv20") >= MIN_ADV) & (pl.col("max_jump").fill_null(0) <= MAX_JUMP))
            .with_columns(mom=pl.col("c_skip") / pl.col("c_look") - 1)
            .filter(pl.col("mom") > 0).sort("mom", descending=True))


def picks(ranked: pl.DataFrame, ok: set[str], n: int = TOP_N) -> pl.DataFrame:
    return ranked.filter(pl.col("ticker").is_in(list(ok))).head(n)


def sessions_since(store, d0: date | None, today: date) -> int:
    """Sessões do SPY na base desde d0 (exclusive) até antes de hoje, + a de hoje."""
    if d0 is None:
        return 10 ** 6
    n = store.one("SELECT count(*) FROM prices_daily WHERE ticker = 'SPY' AND date > ? AND date < ?", [d0, today])[0]
    return int(n or 0) + 1


# ------------------------------------------------------------------------------------------ execução
def _close(store, client, r: dict, why: str, today: date, notify=None) -> bool:
    try:
        client.close_position(int(r["position_id"]), int(r["instrument_id"]))
    except Exception as exc:  # noqa: BLE001
        diag.log_check(store, "momentum", r["ticker"], "fecho falhou", str(exc)[:200])
        return False
    try:
        q = client.rates([int(r["instrument_id"])]).get(int(r["instrument_id"])) or {}
        px = float(q.get("bid") or 0) or None
    except Exception:  # noqa: BLE001
        px = None
    _upd(store, r["trade_id"], status="closed", exit_date=today, exit_price=px, note=why)
    diag.log_check(store, "momentum", r["ticker"], "SAIU", why)
    return True


def step(store, client, regime: str, ranked_fn, now: datetime | None = None, notify=None) -> dict:
    """Um passo diário. regime: R2 do SPY no fecho anterior. ranked_fn() → ranking (só chamado se houver rebalance)."""
    now = now or datetime.now(timezone.utc)
    ensure(store)
    if not nyse_open(now):
        return {}
    today = now.astimezone(NY).date()
    held = store.query("SELECT * FROM mom_trades WHERE status IN ('submitted', 'open')")
    if regime == "BAIXA":
        n = sum(_close(store, client, r, "SPY em BAIXA (R2: < MM200 e MM50 < MM200)", today)
                for r in held.iter_rows(named=True) if r["position_id"])
        if n and notify:
            notify(f"🧭 <b>{LABEL}</b> — {STRATEGY}: SPY em BAIXA (MM50 < MM200) → {n} posição(ões) fechada(s).")
        diag.log_check(store, "momentum", "SPY", "bússola: BAIXA", f"{n} fechadas; nada novo")
        return {"closed": n}
    if regime != "ALTA":
        diag.log_check(store, "momentum", "SPY", f"bússola: {regime}", "mantém o que tem; não abre nada novo")
        return {}
    last = store.one("SELECT max(session) FROM mom_rebalances")[0]
    since = sessions_since(store, last, today)
    if not held.is_empty() and since < REBAL_SESSIONS:
        return {}
    if last == today:
        return {}
    ranked = ranked_fn()
    ways = tradable(client, ranked.head(TOP_N * 3)["ticker"].to_list(), preferred=1)
    ok = {t for t, w in ways.items() if "long" in w}
    target = picks(ranked, ok)
    tset = set(target["ticker"])
    closed = 0
    for r in held.iter_rows(named=True):
        if r["ticker"] not in tset and r["position_id"]:
            closed += _close(store, client, r, "saiu do top 20 do momentum", today)
    keep = {r["ticker"] for r in held.iter_rows(named=True)} & tset
    eq, cash = account(client)
    per = round(CAPITAL_PCT * eq / TOP_N, 2)
    opened = []
    for r in target.iter_rows(named=True):
        t = r["ticker"]
        if t in keep:
            continue
        lev, settle = ways.get(t, {}).get("long", (1, "cfd"))
        if lev != 1:
            diag.log_check(store, "momentum", t, "fora", "sem 1× na eToro")
            continue
        if per < MIN_ORDER or per > cash:
            diag.log_check(store, "momentum", t, "bloqueada", f"caixa ${cash:,.0f} < ${per:,.0f} por posição")
            continue
        iid = client.instrument_id(t)
        px = quote_ok(client.rates([iid]).get(iid) or {}, now)
        if not px:
            diag.log_check(store, "momentum", t, "à espera", "cotação velha ou spread > 0,5%")
            continue
        stop = round(px * (1 - STOP_PCT), 4)
        tid = f"mom|{t}|{today}"
        row = {"trade_id": tid, "ticker": t, "rebalance": today, "instrument_id": iid, "amount": per, "leverage": 1,
               "settlement": settle, "ref_price": px, "stop_price": stop, "mom": r["mom"],
               "updated_at": datetime.now(timezone.utc)}
        try:
            res = client.open_position(iid, "long", per, 1, stop, request_id=tid, trailing=False, settlement=settle) or {}
        except Exception as exc:  # noqa: BLE001
            store.upsert_df("mom_trades", pl.DataFrame([row | {"status": "rejected", "note": str(exc)[:200]}]))
            diag.log_check(store, "momentum", t, "recusada", str(exc)[:200])
            continue
        store.upsert_df("mom_trades", pl.DataFrame([row | {
            "status": "submitted", "entry_order_id": str(res.get("orderId")) if res.get("orderId") else None}]))
        cash -= per
        opened.append(t)
        diag.log_check(store, "momentum", t, "ENTROU", f"long ~{px:.2f}, 1x, momentum {r['mom']:+.0%}")
    store.upsert_df("mom_rebalances", pl.DataFrame([{
        "session": today, "regime": regime, "picks": ",".join(target["ticker"].to_list()), "opened": len(opened),
        "closed": int(closed), "created_at": datetime.now(timezone.utc)}]))
    if notify:
        top = ", ".join(f"{x['ticker']} {x['mom']:+.0%}" for x in target.head(10).iter_rows(named=True))
        notify(f"🧭 <b>{LABEL}</b> — {STRATEGY} rebalanceado (SPY em ALTA, MM50 > MM200): {len(opened)} abertas "
               f"(${per:,.0f} cada, 1×), {int(closed)} fechadas, {len(keep)} mantidas. Top: {top}.")
    return {"opened": len(opened), "closed": int(closed), "kept": len(keep)}


def reconcile(store, client, notify=None) -> None:
    ensure(store)
    for r in store.query("SELECT * FROM mom_trades WHERE status = 'submitted'").iter_rows(named=True):
        if not r["entry_order_id"]:
            _upd(store, r["trade_id"], status="rejected", note="ordem sem ID")
            continue
        o = client.order_lookup(r["entry_order_id"]) or {}
        sid = (o.get("status") or {}).get("id")
        if sid in (3, 5):
            ex = (o.get("positionExecutions") or [{}])[0]
            od = ex.get("openingData") or {}
            _upd(store, r["trade_id"], status="open", position_id=str(ex.get("positionId")),
                 entry_fill=float(od.get("avgPrice") or 0) or r["ref_price"])
        elif sid in (4, 7, 8, 10):
            _upd(store, r["trade_id"], status="rejected", note=(o.get("status") or {}).get("errorMessage") or "rejeitada")
    live = {str(p.get("positionID")) for p in (client.portfolio().get("positions") or [])}
    for r in store.query("SELECT * FROM mom_trades WHERE status = 'open'").iter_rows(named=True):
        if r["position_id"] and r["position_id"] not in live:
            _upd(store, r["trade_id"], status="closed", exit_date=date.today(), note="fechada na eToro (stop ou à mão)")
            if notify:
                notify(f"⚪ <b>{LABEL}</b> — {r['ticker']} ({STRATEGY}) fechada na eToro.")
