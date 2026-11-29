"""Execução na conta eToro DEMO da regra "RSI semanal < 20 → long" (decisão do utilizador, 2026-11-29).

DEMO / VIRTUAL — NÃO É DINHEIRO REAL. Só usa o cliente `EtoroDemo` (recusa qualquer caminho sem /demo/).

Decisões do utilizador: abrir sozinho, alavancagem 2x, stop −10% (gerido pela eToro com stopLossRate), risco 0,5% do
capital por trade, alerta no Telegram. Exceção à política geral (config/trading_policy.yaml → exceptions.rsi_weekly_long).

Ciclo:
1. scan (sexta 23:50 / sábado 10:00 Lisboa): candidatos da última semana completa → `rsi_trades` estado `pending`
   (IDs determinísticos: um sinal por ticker e semana; tickers com suspeita de cisão ficam de fora).
2. enter (dias úteis 9:35 NY): para cada `pending` com a sessão de entrada já chegada — elegível para long CFD 2x,
   cotação de hoje, sem posição aberta no mesmo ticker, máx. MAX_OPEN posições → ordem `buy` 2x com stop −10%.
3. reconcile (10:05–15:05 e 16:15 NY): confirma execuções/rejeições; posição desaparecida = stop executado.
4. exit (dias úteis 9:40 NY): fecha a mercado quando o RSI semanal voltou a ≥ 50 ou passaram 26 semanas.
"""

from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta, timezone

import polars as pl

from radar.core.logging import get_logger
from radar.paper.brokers import NYSE_HOLIDAYS, nyse_open
from radar.technical import rsi_weekly as rw

log = get_logger("trading.rsi_long")
LEVERAGE, STOP_PCT, RISK_PCT, MAX_OPEN = 2, 0.10, 0.005, 10
LABEL = "eToro DEMO / VIRTUAL"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS rsi_trades (
    trade_id VARCHAR PRIMARY KEY,      -- hash(ticker, semana do sinal)
    ticker VARCHAR, signal_week DATE, rsi_w DOUBLE, signal_close DOUBLE, for_open DATE,
    status VARCHAR,                    -- pending | submitted | open | stopped | closing | closed | rejected | skipped
    instrument_id BIGINT, amount DOUBLE, leverage INTEGER, ref_price DOUBLE, stop_price DOUBLE,
    entry_order_id VARCHAR, position_id VARCHAR, entry_fill DOUBLE, entry_date DATE,
    exit_order_id VARCHAR, exit_ref_price DOUBLE, exit_date DATE, pnl DOUBLE, ret DOUBLE,
    note VARCHAR, updated_at TIMESTAMPTZ
);
"""


def ensure(store) -> None:
    store.execute(SCHEMA_SQL)


def trade_id(ticker: str, week: date) -> str:
    return hashlib.sha256(f"rsi_long|{ticker}|{week}".encode()).hexdigest()[:16]


def next_session(d: date) -> date:
    n = d + timedelta(days=1)
    while n.weekday() >= 5 or n in NYSE_HOLIDAYS:
        n += timedelta(days=1)
    return n


def _upd(store, tid: str, **kw) -> None:
    kw["updated_at"] = datetime.now(timezone.utc)
    sets = ", ".join(f"{k} = ?" for k in kw)
    store.execute(f"UPDATE rsi_trades SET {sets} WHERE trade_id = ?", [*kw.values(), tid])


def queue(store, candidates: pl.DataFrame) -> list[dict]:
    """Grava os candidatos (sem suspeita de cisão) como `pending` para a sessão seguinte ao fim da semana."""
    ensure(store)
    rows = []
    for r in candidates.iter_rows(named=True):
        if r.get("suspect"):
            continue
        tid = trade_id(r["ticker"], r["week_end"])
        if store.one("SELECT 1 FROM rsi_trades WHERE trade_id = ?", [tid]):
            continue
        rows.append({"trade_id": tid, "ticker": r["ticker"], "signal_week": r["week_end"], "rsi_w": float(r["rsi_w"]),
                     "signal_close": float(r["close"]), "for_open": next_session(r["week_end"]), "status": "pending",
                     "leverage": LEVERAGE, "updated_at": datetime.now(timezone.utc)})
    if rows:
        store.upsert_df("rsi_trades", pl.DataFrame(rows))
    return rows


def long_allowed(client, symbols: list[str]) -> set[str]:
    ok = set()
    for s, e in client.eligibility(symbols).items():
        if not e.get("allowOpenPosition"):
            continue
        for lc in e.get("leverageConfigs") or []:
            if str(lc.get("direction", "")).lower() == "long" and str(lc.get("settlementType", "")).lower() == "cfd" \
                    and LEVERAGE in (lc.get("leverageValues") or []):
                ok.add(s)
    return ok


def equity(client) -> float:
    p = client.portfolio()
    return float(p.get("credit") or 0) + sum(float(x.get("amount") or 0) for x in p.get("positions") or []) \
        + float(p.get("unrealizedPnL") or 0)


def enter(store, client, now: datetime | None = None, notify=None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    ensure(store)
    if not nyse_open(now):
        return []
    from zoneinfo import ZoneInfo
    today = now.astimezone(ZoneInfo("America/New_York")).date()
    pend = store.query("SELECT * FROM rsi_trades WHERE status = 'pending' AND for_open <= ? ORDER BY rsi_w", [today])
    if pend.is_empty():
        return []
    n_open = store.one("SELECT count(*) FROM rsi_trades WHERE status IN ('submitted', 'open', 'closing')")[0]
    held = set(store.query("SELECT ticker FROM rsi_trades WHERE status IN ('submitted', 'open', 'closing')")["ticker"])
    eq = equity(client)
    allowed = long_allowed(client, pend["ticker"].to_list())
    done = []
    for r in pend.iter_rows(named=True):
        t, tid = r["ticker"], r["trade_id"]
        if t in held:
            _upd(store, tid, status="skipped", note="já há posição aberta neste ticker (sem reforço)")
            continue
        if n_open >= MAX_OPEN:
            _upd(store, tid, status="skipped", note=f"máximo de {MAX_OPEN} posições abertas")
            continue
        if t not in allowed:
            _upd(store, tid, status="skipped", note="eToro: sem long CFD 2x para este instrumento")
            continue
        iid = client.instrument_id(t)
        q = (client.rates([iid]).get(iid) or {}) if iid else {}
        px = q.get("ask") or q.get("lastExecution")
        if not iid or not px or str(q.get("date", ""))[:10] != today.isoformat():
            _upd(store, tid, note="sem cotação de hoje; tenta na próxima sessão")
            continue
        px = float(px)
        stop = round(px * (1 - STOP_PCT), 4)
        amount = round(eq * RISK_PCT / (LEVERAGE * STOP_PCT), 2)     # margem: perda no stop = 0,5% do capital
        res = client.open_long(iid, amount, LEVERAGE, stop, request_id=tid) or {}
        oid = res.get("orderId")
        _upd(store, tid, status="submitted", instrument_id=iid, amount=amount, ref_price=px, stop_price=stop,
             entry_order_id=str(oid) if oid else None, entry_date=today, note=None)
        n_open += 1
        held.add(t)
        msg = (f"🟢 <b>{LABEL}</b> — LONG {t} 2x: margem ${amount:,.0f} (exposição ${amount * LEVERAGE:,.0f}) "
               f"@ ~${px:.2f}, stop ${stop:.2f} (−10%; perda máx. ≈ ${amount * LEVERAGE * STOP_PCT:,.0f}). "
               f"RSI semanal {r['rsi_w']:.1f}.")
        if notify:
            notify(msg)
        done.append({"ticker": t, "amount": amount, "ref_price": px, "stop": stop, "order_id": oid})
    return done


def reconcile(store, client, notify=None) -> None:
    ensure(store)
    for r in store.query("SELECT * FROM rsi_trades WHERE status = 'submitted'").iter_rows(named=True):
        if not r["entry_order_id"]:
            _upd(store, r["trade_id"], status="rejected", note="ordem sem ID na resposta")
            continue
        o = client.order_lookup(r["entry_order_id"]) or {}
        sid = (o.get("status") or {}).get("id")
        if sid in (3, 5):
            ex = (o.get("positionExecutions") or [{}])[0]
            od = ex.get("openingData") or {}
            _upd(store, r["trade_id"], status="open", position_id=str(ex.get("positionId")),
                 entry_fill=float(od.get("avgPrice") or 0) or r["ref_price"])
        elif sid in (4, 7, 8, 10):
            note = (o.get("status") or {}).get("errorMessage") or "rejeitada"
            _upd(store, r["trade_id"], status="rejected", note=note)
            if notify:
                notify(f"⚠️ <b>{LABEL}</b> — ordem LONG {r['ticker']} rejeitada: {note}")
    positions = {str(p.get("positionID")) for p in (client.portfolio().get("positions") or [])}
    for r in store.query("SELECT * FROM rsi_trades WHERE status IN ('open', 'closing')").iter_rows(named=True):
        if r["position_id"] and r["position_id"] not in positions:
            stopped = r["status"] == "open"
            px = r["stop_price"] if stopped else (r["exit_ref_price"] or r["stop_price"])
            ret = (px / r["entry_fill"] - 1) * LEVERAGE if r["entry_fill"] else None
            _upd(store, r["trade_id"], status="stopped" if stopped else "closed", exit_date=date.today(),
                 exit_ref_price=px, ret=ret, pnl=(r["amount"] or 0) * ret if ret is not None else None)
            if notify:
                notify(f"{'🔴' if stopped else '⚪'} <b>{LABEL}</b> — {r['ticker']} "
                       f"{'stop executado' if stopped else 'fechada'} @ ~${px:.2f}"
                       + (f" ({ret:+.1%} sobre a margem)" if ret is not None else ""))


def exit_due(store, client, weekly_rsi: dict[str, float], now: datetime | None = None, notify=None) -> list[str]:
    """Fecha quando o RSI semanal (última semana completa) voltou a ≥ 50 ou passaram 26 semanas."""
    now = now or datetime.now(timezone.utc)
    ensure(store)
    if not nyse_open(now):
        return []
    out = []
    for r in store.query("SELECT * FROM rsi_trades WHERE status = 'open'").iter_rows(named=True):
        rsi = weekly_rsi.get(r["ticker"])
        old = r["entry_date"] and (now.date() - r["entry_date"]).days > rw.MAX_WEEKS * 7
        if not ((rsi is not None and rsi >= rw.EXIT_RSI) or old):
            continue
        q = client.rates([r["instrument_id"]]).get(r["instrument_id"]) or {}
        px = q.get("bid") or q.get("lastExecution")
        res = client.close_position(int(r["position_id"]), int(r["instrument_id"])) or {}
        oid = (res.get("orderForClose") or {}).get("orderID")
        _upd(store, r["trade_id"], status="closing", exit_order_id=str(oid) if oid else None,
             exit_ref_price=float(px) if px else None, note="RSI ≥ 50" if not old else "26 semanas")
        out.append(r["ticker"])
        if notify:
            notify(f"⚪ <b>{LABEL}</b> — a fechar {r['ticker']} ({'RSI semanal ≥ 50' if not old else '26 semanas'})")
    return out
