"""Divergência de RSI em 1h — só LONG, só com o SPY em ALTA (bússola R1) — conta eToro DEMO / VIRTUAL.

Aprovado pelo utilizador em 2026-12-03 ("Sim, implementa em paper"), depois da fase 0b com a bússola SPY
(Fase0b_Bussola_SPY.xlsx). A técnica é a do utilizador (ouro e prata, 25/11/2026: "novo fundo mas o RSI mais alto").
No backtest walk-forward (dez/2024–nov/2026, fora da amostra): 72 trades, 46% de acerto, +0,71R por trade,
33%/ano a 1% de risco por trade, drawdown −9,5%; 170 de 192 configurações positivas. SEM a bússola perdia dinheiro.
Os shorts (o espelho: topo mais alto com RSI mais baixo) perderam em todas as variantes → não existem aqui.

1. BÚSSOLA (R1, no fecho da sessão anterior): SPY com fecho > MM20 a subir (vs 5 sessões) e > MM50 → ALTA.
   Sem ALTA não abre nada (as posições abertas continuam até ao stop, alvo ou tempo).
2. SINAL (barras de 1h da Massive, sessão de NY — barras que começam entre as 9:00 e as 15:00, como no backtest):
   fundo (pivot) em j = mínimo das k=3 barras de cada lado; fundo anterior p a 3–40 barras; low[j] < low[p] e
   RSI14[j] > RSI14[p] com RSI14[p] < 30. O fundo só fica confirmado no fecho da barra j+3 — o sinal vale quando essa
   é a última barra completa (dados da Massive com ~15 min de atraso).
3. ENTRADA: long a mercado na eToro; stop FIXO 0,5% abaixo do fundo; alvo 3R; saída por tempo ao fim de 30 sessões.
   Tamanho: risco de 1% do capital (exposição = 1% / distância ao stop), exposição total da família ≤ 5× o capital,
   margem por trade ≤ 25% do capital; alavancagem 1×, 2× ou 5× (a menor que caiba). Uma posição por ETF.
"""

from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl

from radar.core.logging import get_logger
from radar.paper.brokers import nyse_open
from radar.trading import diag
from radar.trading.etoro_util import MIN_ORDER
from radar.trading.rsi_long import account, quote_ok

log = get_logger("trading.divergence")
NY = ZoneInfo("America/New_York")
LABEL = "eToro DEMO / VIRTUAL"
STRATEGY = "Divergência RSI 1h"

UNIVERSE = ["GLD", "SLV", "USO", "UNG", "SPY", "QQQ", "IWM", "TLT", "GDX", "XLE", "SMH", "EEM", "FXI", "EWZ",
            "CPER", "UUP", "PPLT", "XLK", "XLF", "XLB"]
K, MAX_GAP, MIN_GAP, RSI_N, RSI_LVL, BUF = 3, 40, 3, 14, 30.0, 0.005    # config do walk-forward (2.º período)
TARGET_R, MAX_SESSIONS, MAX_STOP_DIST = 3.0, 30, 0.25
RISK_PCT, MAX_GROSS, MAX_MARGIN_PCT = 0.01, 5.0, 0.25
LEVERAGES = (1, 2, 5)
DATA_DELAY = timedelta(minutes=16)            # Massive Stocks Starter: agregados com 15 min de atraso
SESSION_HOURS = range(9, 16)                  # barras que começam às 9:00 … 15:00 NY
CHECK_TIMES = [time(9, 35)] + [time(h, 17) for h in range(10, 16)]

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS div_trades (
    trade_id VARCHAR PRIMARY KEY, ticker VARCHAR, pivot_ts TIMESTAMPTZ, confirm_ts TIMESTAMPTZ, status VARCHAR,
    instrument_id BIGINT, amount DOUBLE, leverage INTEGER, exposure DOUBLE, ref_price DOUBLE, stop_price DOUBLE,
    target_price DOUBLE, rsi_prev DOUBLE, rsi_now DOUBLE, entry_order_id VARCHAR, position_id VARCHAR,
    entry_fill DOUBLE, opened_at TIMESTAMPTZ, exit_date DATE, exit_price DOUBLE, note VARCHAR, updated_at TIMESTAMPTZ
);
"""


def ensure(store) -> None:
    store.execute(SCHEMA_SQL)


def _upd(store, tid: str, **kw) -> None:
    kw["updated_at"] = datetime.now(timezone.utc)
    store.execute(f"UPDATE div_trades SET {', '.join(f'{k} = ?' for k in kw)} WHERE trade_id = ?", [*kw.values(), tid])


# ------------------------------------------------------------------------------------------ sinal (puro)
def rsi(c: np.ndarray, n: int = RSI_N) -> np.ndarray:
    """RSI de Wilder — igual ao do backtest (scripts da fase 0b)."""
    d = np.diff(c, prepend=np.nan)
    up, dn = np.clip(d, 0, None), np.clip(-d, 0, None)
    au, ad = np.full_like(c, np.nan), np.full_like(c, np.nan)
    if len(c) <= n + 1:
        return au
    au[n], ad[n] = np.nanmean(up[1:n + 1]), np.nanmean(dn[1:n + 1])
    for i in range(n + 1, len(c)):
        au[i] = (au[i - 1] * (n - 1) + up[i]) / n
        ad[i] = (ad[i - 1] * (n - 1) + dn[i]) / n
    return 100 - 100 / (1 + au / np.where(ad == 0, 1e-12, ad))


def session_bars(hourly: pl.DataFrame, now: datetime) -> pl.DataFrame:
    """Barras de 1h da sessão de NY já completas (e já publicadas pela Massive) até `now`."""
    if hourly is None or hourly.is_empty():
        return pl.DataFrame(schema={"ts": pl.Datetime("ms", str(NY)), "low": pl.Float64, "close": pl.Float64})
    cut = now.astimezone(timezone.utc) - DATA_DELAY - timedelta(hours=1)
    return hourly.filter(pl.col("ts").dt.hour().is_in(list(SESSION_HOURS))
                         & (pl.col("ts").dt.convert_time_zone("UTC") <= cut)).sort("ts")


def last_signal(bars: pl.DataFrame) -> dict | None:
    """Divergência confirmada NA ÚLTIMA barra completa (fundo em j = n−1−K); None se não houver."""
    n = bars.height
    if n < RSI_N + 2 * K + 5:
        return None
    lo, c = bars["low"].to_numpy().astype(float), bars["close"].to_numpy().astype(float)
    r = rsi(c)
    piv = [j for j in range(K, n - K) if lo[j] == lo[j - K:j + K + 1].min()]
    j = n - 1 - K
    if len(piv) < 2 or piv[-1] != j:
        return None
    p = piv[-2]
    if not (MIN_GAP <= j - p <= MAX_GAP) or math.isnan(r[j]) or math.isnan(r[p]):
        return None
    if not (lo[j] < lo[p] and r[j] > r[p] and r[p] < RSI_LVL):
        return None
    ts = bars["ts"].to_list()
    return {"pivot_ts": ts[j], "confirm_ts": ts[n - 1], "low": float(lo[j]), "low_prev": float(lo[p]),
            "rsi_now": float(r[j]), "rsi_prev": float(r[p]), "stop": round(float(lo[j]) * (1 - BUF), 4)}


def size(eq: float, cash: float, entry: float, stop: float, gross_open: float, levs: list[int]) -> tuple[float, int, float]:
    """(margem, alavancagem, exposição): perda no stop = RISK_PCT × capital, com os tetos da família."""
    dist = (entry - stop) / entry
    if dist <= 0 or dist > MAX_STOP_DIST or eq <= 0:
        return 0.0, 0, 0.0
    expo = min(RISK_PCT * eq / dist, MAX_GROSS * eq - gross_open)
    room = min(cash, MAX_MARGIN_PCT * eq)
    levs = sorted(lv for lv in levs if lv in LEVERAGES)
    if expo <= 0 or not levs or room <= 0:
        return 0.0, 0, 0.0
    for lv in levs:
        if expo / lv <= room:
            m = round(expo / lv, 2)
            return (m, lv, m * lv) if m >= MIN_ORDER else (0.0, 0, 0.0)
    lv = levs[-1]
    m = round(room, 2)
    return (m, lv, m * lv) if m >= MIN_ORDER else (0.0, 0, 0.0)


def sessions_between(d0: date, d1: date) -> int:
    """Sessões (dias úteis) desde d0 até d1, sem contar d0."""
    return int(np.busday_count(d0, d1)) if d1 > d0 else 0


# ------------------------------------------------------------------------------------------ eToro
def _long_levs(client, symbols: list[str]) -> dict[str, tuple[list[int], str]]:
    """{ticker: (alavancagens de CFD long permitidas, settlement)} — só tickers que existem e se podem abrir."""
    exists = [s for s in symbols if client.instrument_id(s)]
    out = {}
    for s, e in client.eligibility(exists).items():
        if not e.get("allowOpenPosition"):
            continue
        cfd = sorted({int(v) for c in e.get("leverageConfigs") or []
                      if str(c.get("direction", "")).lower() == "long" and str(c.get("settlementType", "")).lower() == "cfd"
                      for v in c.get("leverageValues") or []})
        if cfd:
            out[s] = (cfd, "cfd")
    return out


def check(store, client, hourly_fn, market_trend: str, now: datetime | None = None, notify=None,
          universe: list[str] | None = None) -> list[dict]:
    """market_trend: tendência R1 do SPY no fecho anterior ('ALTA' | 'BAIXA' | 'LATERAL' | '?')."""
    now = now or datetime.now(timezone.utc)
    ensure(store)
    if not nyse_open(now):
        return []
    if market_trend != "ALTA":
        diag.log_check(store, "divergencia", "SPY", "bússola bloqueia",
                       f"SPY {market_trend} (R1: fecho > MM20 a subir e > MM50) — sem longs novos")
        return []
    busy = set(store.query("SELECT ticker FROM div_trades WHERE status IN ('submitted', 'open')")["ticker"])
    seen = set(store.query("SELECT trade_id FROM div_trades")["trade_id"])
    gross = float(store.one("SELECT coalesce(sum(exposure), 0) FROM div_trades WHERE status IN ('submitted', 'open')")[0])
    sigs = {}
    for t in universe or UNIVERSE:
        if t in busy:
            continue
        try:
            s = last_signal(session_bars(hourly_fn(t), now))
        except Exception as exc:  # noqa: BLE001 — um ETF sem dados não pára os outros
            diag.log_check(store, "divergencia", t, "erro", str(exc)[:150])
            continue
        if s is None:
            continue
        tid = f"div|{t}|{s['pivot_ts']:%Y%m%d%H%M}"
        if tid not in seen:
            sigs[t] = s | {"trade_id": tid}
    if not sigs:
        return []
    ways = _long_levs(client, list(sigs))
    eq, cash = account(client)
    out = []
    for t, s in sigs.items():
        tid = s["trade_id"]
        why = (f"fundo {s['low']:.2f} < {s['low_prev']:.2f} com RSI {s['rsi_now']:.0f} > {s['rsi_prev']:.0f} "
               f"(1h, confirmado {s['confirm_ts']:%d/%m %H:%M} NY)")
        if t not in ways:
            diag.log_check(store, "divergencia", t, "fora", "não existe / sem CFD long na eToro")
            continue
        iid = client.instrument_id(t)
        px = quote_ok(client.rates([iid]).get(iid) or {}, now)
        if not px:
            diag.log_check(store, "divergencia", t, "à espera", f"{why}; cotação velha ou spread > 0,5%")
            continue
        margin, lev, expo = size(eq, cash, px, s["stop"], gross, ways[t][0])
        if not margin:
            diag.log_check(store, "divergencia", t, "bloqueada",
                           f"{why}; preço {px:.2f} já abaixo do stop / stop > 25% / teto de exposição 5× ou caixa")
            continue
        risk = px - s["stop"]
        target = round(px + TARGET_R * risk, 4)
        row = {"trade_id": tid, "ticker": t, "pivot_ts": s["pivot_ts"], "confirm_ts": s["confirm_ts"],
               "instrument_id": iid, "rsi_prev": s["rsi_prev"], "rsi_now": s["rsi_now"], "ref_price": px,
               "stop_price": s["stop"], "target_price": target, "updated_at": datetime.now(timezone.utc)}
        try:
            res = client.open_position(iid, "long", margin, lev, s["stop"], request_id=tid, trailing=False,
                                       settlement=ways[t][1]) or {}
        except Exception as exc:  # noqa: BLE001 — uma ordem recusada não pára as outras
            store.upsert_df("div_trades", pl.DataFrame([row | {"status": "rejected", "note": str(exc)[:200]}]))
            diag.log_check(store, "divergencia", t, "recusada", str(exc)[:200])
            if notify:
                notify(f"⚠️ <b>{LABEL}</b> — LONG {t} ({STRATEGY}) recusado pela eToro: {str(exc)[:150]}")
            continue
        oid = res.get("orderId")
        store.upsert_df("div_trades", pl.DataFrame([row | {
            "status": "submitted", "amount": margin, "leverage": lev, "exposure": expo,
            "entry_order_id": str(oid) if oid else None, "opened_at": now}]))
        gross += expo
        cash -= margin
        diag.log_check(store, "divergencia", t, "ENTROU",
                       f"long ~{px:.2f}, {lev}x, stop {s['stop']:.2f}, alvo {target:.2f} — {why}")
        out.append({"ticker": t, "amount": margin, "lev": lev, "ref_price": px, "stop": s["stop"], "target": target})
        if notify:
            notify(f"📐 <b>{LABEL}</b> — LONG {t} ({STRATEGY}: {why}; SPY em ALTA), {lev}x: margem ${margin:,.0f} "
                   f"(exposição ${expo:,.0f}) @ ~{px:.2f}, stop {s['stop']:.2f} ({(px - s['stop']) / px:.1%}), "
                   f"alvo 3R {target:.2f}, saída ao fim de {MAX_SESSIONS} sessões. Risco ≈ {RISK_PCT:.0%} do capital.")
    return out


def manage(store, client, now: datetime | None = None, notify=None) -> list[str]:
    """Reconcilia ordens e fecha as posições que chegaram ao alvo 3R ou às 30 sessões (o stop está na eToro)."""
    now = now or datetime.now(timezone.utc)
    ensure(store)
    for r in store.query("SELECT * FROM div_trades WHERE status = 'submitted'").iter_rows(named=True):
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
            note = (o.get("status") or {}).get("errorMessage") or "rejeitada"
            _upd(store, r["trade_id"], status="rejected", note=note)
            if notify:
                notify(f"⚠️ <b>{LABEL}</b> — ordem LONG {r['ticker']} ({STRATEGY}) rejeitada: {note}")
    live = {str(p.get("positionID")): p for p in (client.portfolio().get("positions") or [])}
    closed = []
    today = now.astimezone(NY).date()
    for r in store.query("SELECT * FROM div_trades WHERE status = 'open'").iter_rows(named=True):
        pid = r["position_id"]
        if pid and pid not in live:
            _upd(store, r["trade_id"], status="closed", exit_date=today, note="fechada na eToro (stop ou à mão)")
            if notify:
                notify(f"⚪ <b>{LABEL}</b> — {r['ticker']} ({STRATEGY}) fechada na eToro (stop).")
            continue
        if not pid or not nyse_open(now):
            continue
        q = client.rates([int(r["instrument_id"])]).get(int(r["instrument_id"])) or {}
        bid = float(q.get("bid") or 0)
        opened = r["opened_at"].astimezone(NY).date() if r["opened_at"] else today
        held = sessions_between(opened, today)
        why = None
        if bid and r["target_price"] and bid >= r["target_price"]:
            why = f"alvo 3R ({r['target_price']:.2f}) atingido"
        elif held >= MAX_SESSIONS:
            why = f"{held} sessões em posição (máximo {MAX_SESSIONS})"
        if not why:
            continue
        try:
            client.close_position(int(pid), int(r["instrument_id"]))
        except Exception as exc:  # noqa: BLE001 — tenta outra vez na próxima verificação
            diag.log_check(store, "divergencia", r["ticker"], "fecho falhou", str(exc)[:200])
            continue
        entry = r["entry_fill"] or r["ref_price"]
        _upd(store, r["trade_id"], status="closed", exit_date=today, exit_price=bid or None, note=why)
        diag.log_check(store, "divergencia", r["ticker"], "SAIU", why)
        closed.append(r["ticker"])
        if notify:
            res = f" ({bid / entry - 1:+.1%} no ativo)" if bid and entry else ""
            notify(f"🏁 <b>{LABEL}</b> — {r['ticker']} ({STRATEGY}) fechada: {why}{res}.")
    return closed
