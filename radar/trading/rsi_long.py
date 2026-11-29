"""RSI semanal baixo → long em 2 pernas na conta eToro DEMO (decisões do utilizador, 2026-11-29).

DEMO / VIRTUAL — NÃO É DINHEIRO REAL. Só usa o cliente `EtoroDemo` (recusa qualquer caminho sem /demo/).

Objetivo do utilizador: muitas posições pequenas que apanhem movimentos muito grandes (semanas, meses, anos).

1. ARMAR (scan semanal, sexta 23:50 / sábado 10:00 Lisboa): ações líquidas com RSI(14) semanal < 24 numa semana
   completa ficam armadas durante ARM_WEEKS semanas (`rsi_armed`). Suspeitas de cisão (queda de um dia ≤ −35%)
   não são armadas.
2. ENTRADA (perna 1): o fecho de uma barra de 4h cruza para CIMA da média simples de 11 barras de 4h (MM11).
3. DOBRAR (perna 2, uma vez por setup, só com a perna 1 aberta): o fecho de uma barra de 8h cruza para CIMA da MM20
   de 8h → segunda posição do mesmo tamanho.
   Barras de 4h/8h feitas a partir de barras de 1 hora da Massive com pré e pós-mercado, ancoradas às 4:00 de NY
   (4h: 4–8, 8–12, 12–16, 16–20; 8h: 4–12, 12–20). Só barras COMPLETAS contam.
4. Cada perna: long CFD 2x (se a eToro não permitir 2x → 1x, CFD ou ação real; radar/trading/etoro_util.py), stop
   −10% do seu preço de entrada (stopLossRate na eToro), risco 0,5% do capital (margem 2,5% a 2x, 5% a 1x).
   Tickers que não existem na eToro não são armados nem tentados ("move on"). Sem limite de posições — só a caixa disponível (crédito da conta Demo) limita.
   Stop MÓVEL de 10% (trailing na eToro; decisão 2026-11-29). Break-even: com +10% desde a entrada da perna o stop
   passa a partir do preço de entrada e continua móvel (PATCH /api/v2/trading/demo/positions/{id}).
   Sem saída por tempo nem por RSI: as posições correm até ao stop (decisão: apanhar movimentos de meses/anos).
5. Verificações: dias úteis às 9:35, 12:05 e 15:30 de NY (ordens só com o mercado aberto); reconciliação de hora a
   hora; Telegram em cada abertura, rejeição e stop.
"""

from __future__ import annotations

import hashlib
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import polars as pl

from radar.core.logging import get_logger
from radar.paper.brokers import NYSE_HOLIDAYS, nyse_open
from radar.trading.etoro_util import margin_for, tradable

log = get_logger("trading.rsi_long")
NY = ZoneInfo("America/New_York")
LEVERAGE, STOP_PCT, RISK_PCT = 2, 0.10, 0.005
ARM_RSI, ARM_WEEKS = 24.0, 8
MA4, MA8, CROSS_LOOKBACK = 11, 20, 2      # cruzamento numa das 2 últimas barras completas (cobre o intervalo entre checks)
CASH_BUFFER = 0.02                        # deixar 2% do capital em caixa
BE_TRIGGER = 0.10                         # +10% no preço desde a entrada da perna → stop para o preço de entrada
LABEL = "eToro DEMO / VIRTUAL"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS rsi_armed (
    ticker VARCHAR, arm_week DATE, rsi_w DOUBLE, close DOUBLE, expires DATE, created_at TIMESTAMPTZ,
    PRIMARY KEY (ticker, arm_week)
);
CREATE TABLE IF NOT EXISTS rsi_trades (
    trade_id VARCHAR PRIMARY KEY,      -- hash(ticker, semana do sinal[, perna])
    ticker VARCHAR, signal_week DATE, rsi_w DOUBLE, signal_close DOUBLE, for_open DATE,
    status VARCHAR,                    -- submitted | open | stopped | closing | closed | rejected | skipped
    instrument_id BIGINT, amount DOUBLE, leverage INTEGER, ref_price DOUBLE, stop_price DOUBLE,
    entry_order_id VARCHAR, position_id VARCHAR, entry_fill DOUBLE, entry_date DATE,
    exit_order_id VARCHAR, exit_ref_price DOUBLE, exit_date DATE, pnl DOUBLE, ret DOUBLE,
    note VARCHAR, updated_at TIMESTAMPTZ
);
ALTER TABLE rsi_trades ADD COLUMN IF NOT EXISTS leg INTEGER;
ALTER TABLE rsi_trades ADD COLUMN IF NOT EXISTS setup_id VARCHAR;
ALTER TABLE rsi_trades ADD COLUMN IF NOT EXISTS trigger VARCHAR;
ALTER TABLE rsi_trades ADD COLUMN IF NOT EXISTS be_moved_at TIMESTAMPTZ;   -- stop passado para break-even
"""


def ensure(store) -> None:
    store.execute(SCHEMA_SQL)


def setup_id(ticker: str, arm_week: date) -> str:
    return hashlib.sha256(f"rsi_long|{ticker}|{arm_week}".encode()).hexdigest()[:16]


def leg_id(setup: str, leg: int) -> str:
    return f"{setup}-{leg}"


def _upd(store, tid: str, **kw) -> None:
    kw["updated_at"] = datetime.now(timezone.utc)
    sets = ", ".join(f"{k} = ?" for k in kw)
    store.execute(f"UPDATE rsi_trades SET {sets} WHERE trade_id = ?", [*kw.values(), tid])


# ------------------------------------------------------------------------------------------ 1. armar
def arm(store, weekly: pl.DataFrame, suspects: set[str]) -> list[dict]:
    """weekly: ticker, week_end, rsi_w, close (última semana completa e anteriores). Arma RSI < 24."""
    ensure(store)
    last = weekly["week_end"].max()
    c = weekly.filter((pl.col("week_end") == last) & (pl.col("rsi_w") < ARM_RSI) & ~pl.col("ticker").is_in(list(suspects)))
    rows = [{"ticker": r["ticker"], "arm_week": r["week_end"], "rsi_w": float(r["rsi_w"]), "close": float(r["close"]),
             "expires": r["week_end"] + timedelta(weeks=ARM_WEEKS), "created_at": datetime.now(timezone.utc)}
            for r in c.iter_rows(named=True)]
    if rows:
        store.upsert_df("rsi_armed", pl.DataFrame(rows))
    return rows


def armed_now(store, today: date) -> pl.DataFrame:
    """Setup mais recente de cada ticker ainda dentro do prazo."""
    ensure(store)
    a = store.query("SELECT * FROM rsi_armed WHERE expires >= ?", [today])
    if a.is_empty():
        return a
    return a.sort("arm_week").group_by("ticker").last()


# ------------------------------------------------------------------------------------------ 2. barras 4h / 8h
def resample(hourly: pl.DataFrame, hours: int) -> pl.DataFrame:
    """hourly: ts (America/New_York), open, high, low, close, volume — barras de 1 h com horário alargado.
    Barras de `hours` horas ancoradas às 4:00 NY dentro de cada dia (4h: 4/8/12/16; 8h: 4/12)."""
    h = hourly.with_columns(d=pl.col("ts").dt.date(), hr=pl.col("ts").dt.hour()).filter(
        (pl.col("hr") >= 4) & (pl.col("hr") < 20))
    h = h.with_columns(slot=((pl.col("hr") - 4) // hours))
    b = h.sort("ts").group_by("d", "slot", maintain_order=True).agg(
        pl.col("open").first(), pl.col("high").max(), pl.col("low").min(), pl.col("close").last(),
        pl.col("volume").sum())
    return b.with_columns(
        start=pl.col("d").cast(pl.Datetime("us")).dt.replace_time_zone(str(NY)) + pl.duration(hours=4)
        + pl.duration(hours=pl.col("slot") * hours)).with_columns(
        end=pl.col("start") + pl.duration(hours=hours)).sort("start").drop("slot")


def crossed_up(bars: pl.DataFrame, n: int, now: datetime, lookback: int = CROSS_LOOKBACK) -> tuple[bool, float | None]:
    """Fecho de uma das `lookback` últimas barras COMPLETAS (end ≤ now) cruzou para cima da SMA(n); e o último fecho
    completo continua acima. Devolve (sinal, último fecho)."""
    now_utc = now.astimezone(timezone.utc)
    b = bars.filter(pl.col("end").dt.convert_time_zone("UTC") <= now_utc).with_columns(ma=pl.col("close").rolling_mean(n))
    b = b.with_columns(above=pl.col("close") > pl.col("ma"))
    b = b.drop_nulls("ma")
    if b.height < lookback + 1:
        return False, None
    ab = b["above"].to_list()
    last = ab[-1]
    cross = any(ab[-i] and not ab[-i - 1] for i in range(1, lookback + 1))
    return bool(last and cross), float(b["close"][-1])


def fetch_hourly(massive, ticker: str, start: date, end: date) -> pl.DataFrame:
    rows, url = [], f"/v2/aggs/ticker/{ticker}/range/1/hour/{start}/{end}"
    params: dict | None = {"limit": 50000, "adjusted": "true", "sort": "asc"}
    while url:
        js = massive.get_json(url, params, ttl=0) or {}
        rows += js.get("results") or []
        url, params = js.get("next_url"), None
    if not rows:
        return pl.DataFrame(schema={"ts": pl.Datetime("ms", str(NY)), "open": pl.Float64, "high": pl.Float64,
                                    "low": pl.Float64, "close": pl.Float64, "volume": pl.Float64})
    return pl.DataFrame(rows).select(
        ts=pl.from_epoch(pl.col("t"), time_unit="ms").dt.replace_time_zone("UTC").dt.convert_time_zone(str(NY)),
        open=pl.col("o").cast(pl.Float64), high=pl.col("h").cast(pl.Float64), low=pl.col("l").cast(pl.Float64),
        close=pl.col("c").cast(pl.Float64), volume=pl.col("v").cast(pl.Float64))


# ------------------------------------------------------------------------------------------ 3. eToro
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


def account(client) -> tuple[float, float]:
    """(capital total, caixa disponível) da conta Demo."""
    p = client.portfolio()
    cash = float(p.get("credit") or 0)
    eq = cash + sum(float(x.get("amount") or 0) for x in p.get("positions") or []) + float(p.get("unrealizedPnL") or 0)
    return eq, cash


def _open_leg(store, client, *, ticker, setup, leg, arm_row, eq, cash, today, trigger, notify,
              lev: int = LEVERAGE, settle: str = "cfd") -> dict | None:
    tid = leg_id(setup, leg)
    if store.one("SELECT 1 FROM rsi_trades WHERE trade_id = ?", [tid]):
        return None
    amount = margin_for(eq, RISK_PCT, lev, STOP_PCT)                # perda no stop = 0,5% do capital
    if amount > cash - CASH_BUFFER * eq:
        log.info("rsi_long_no_cash", ticker=ticker, leg=leg, cash=cash)
        return {"skip": "cash"}
    iid = client.instrument_id(ticker)
    q = (client.rates([iid]).get(iid) or {}) if iid else {}
    px = q.get("ask") or q.get("lastExecution")
    if not iid or not px or str(q.get("date", ""))[:10] != today.isoformat():
        return None                                                   # sem cotação de hoje: tenta na próxima verificação
    px = float(px)
    stop = round(px * (1 - STOP_PCT), 4)
    res = client.open_position(iid, "long", amount, lev, stop, request_id=tid, settlement=settle, trailing=True) or {}
    oid = res.get("orderId")
    store.upsert_df("rsi_trades", pl.DataFrame([{
        "trade_id": tid, "setup_id": setup, "leg": leg, "trigger": trigger, "ticker": ticker,
        "signal_week": arm_row["arm_week"], "rsi_w": float(arm_row["rsi_w"]), "signal_close": float(arm_row["close"]),
        "for_open": today, "status": "submitted", "instrument_id": iid, "amount": amount, "leverage": lev,
        "ref_price": px, "stop_price": stop, "entry_order_id": str(oid) if oid else None, "entry_date": today,
        "updated_at": datetime.now(timezone.utc)}]))
    if notify:
        notify(f"🟢 <b>{LABEL}</b> — LONG {ticker} perna {leg} ({trigger}), {lev}x{' (ação real)' if settle == 'real' else ''}: "
               f"margem ${amount:,.0f} (exposição ${amount * lev:,.0f}) @ ~${px:.2f}, stop MÓVEL 10% (início ${stop:.2f}; perda máx. ≈ "
               f"${amount * lev * STOP_PCT:,.0f}). RSI semanal {arm_row['rsi_w']:.1f} (semana {arm_row['arm_week']}).")
    return {"ticker": ticker, "leg": leg, "amount": amount, "ref_price": px, "stop": stop, "order_id": oid}


def check(store, client, bars_fn, now: datetime | None = None, notify=None) -> list[dict]:
    """Uma verificação: entradas (MM11 4h) e reforços (MM20 8h) para os tickers armados.
    bars_fn(ticker) → barras de 1 hora (últimas semanas) para esse ticker."""
    now = now or datetime.now(timezone.utc)
    ensure(store)
    if not nyse_open(now):
        return []
    today = now.astimezone(NY).date()
    armed = armed_now(store, today)
    legs = store.query("SELECT setup_id, leg, status, ticker FROM rsi_trades")
    active = set(legs.filter(pl.col("status").is_in(["submitted", "open", "closing"]))["setup_id"].to_list())
    leg1_open = set(legs.filter((pl.col("leg") == 1) & pl.col("status").is_in(["submitted", "open"]))["setup_id"].to_list())
    done_legs = {(r[0], r[1]) for r in legs.select("setup_id", "leg").rows()}
    # setups de semanas antigas com a perna 1 ainda aberta continuam a poder dobrar
    if not legs.is_empty():
        old = store.query("SELECT t.ticker, t.signal_week AS arm_week, t.rsi_w, t.signal_close AS close FROM rsi_trades t "
                          "WHERE t.leg = 1 AND t.status IN ('submitted', 'open')")
        if not old.is_empty():
            armed = pl.concat([armed.select("ticker", "arm_week", "rsi_w", "close") if not armed.is_empty() else
                               old.clear(), old], how="vertical_relaxed").unique(["ticker", "arm_week"])
    if armed.is_empty():
        return []
    eq, cash = account(client)
    ways = tradable(client, sorted(set(armed["ticker"])))
    allowed = {t: w["long"] for t, w in ways.items() if "long" in w}
    out = []
    for a in armed.sort("rsi_w").iter_rows(named=True):
        t = a["ticker"]
        if t not in allowed:
            continue
        sid = setup_id(t, a["arm_week"])
        want1 = (sid, 1) not in done_legs and sid not in active
        want2 = sid in leg1_open and (sid, 2) not in done_legs
        if not (want1 or want2):
            continue
        hourly = bars_fn(t)
        if hourly is None or hourly.is_empty():
            continue
        if want1:
            sig, _ = crossed_up(resample(hourly, 4), MA4, now)
            if sig:
                r = _open_leg(store, client, ticker=t, setup=sid, leg=1, arm_row=a, eq=eq, cash=cash, today=today,
                              trigger="MM11 4h", notify=notify, lev=allowed[t][0], settle=allowed[t][1])
                if r and "skip" not in r:
                    cash -= r["amount"]
                    out.append(r)
        if want2:
            sig, _ = crossed_up(resample(hourly, 8), MA8, now)
            if sig:
                r = _open_leg(store, client, ticker=t, setup=sid, leg=2, arm_row=a, eq=eq, cash=cash, today=today,
                              trigger="MM20 8h", notify=notify, lev=allowed[t][0], settle=allowed[t][1])
                if r and "skip" not in r:
                    cash -= r["amount"]
                    out.append(r)
    return out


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
                notify(f"⚠️ <b>{LABEL}</b> — ordem LONG {r['ticker']} perna {r.get('leg') or 1} rejeitada: {note}")
    positions = {str(p.get("positionID")) for p in (client.portfolio().get("positions") or [])}
    for r in store.query("SELECT * FROM rsi_trades WHERE status IN ('open', 'closing')").iter_rows(named=True):
        if r["position_id"] and r["position_id"] not in positions:
            stopped = r["status"] == "open"
            px = r["stop_price"] if stopped else (r["exit_ref_price"] or r["stop_price"])
            ret = (px / r["entry_fill"] - 1) * (r.get("leverage") or LEVERAGE) if r["entry_fill"] else None
            _upd(store, r["trade_id"], status="stopped" if stopped else "closed", exit_date=date.today(),
                 exit_ref_price=px, ret=ret, pnl=(r["amount"] or 0) * ret if ret is not None else None)
            if notify:
                notify(f"{'🔴' if stopped else '⚪'} <b>{LABEL}</b> — {r['ticker']} perna {r.get('leg') or 1} "
                       f"{'stop executado' if stopped else 'fechada'} @ ~${px:.2f}"
                       + (f" ({ret:+.1%} sobre a margem)" if ret is not None else ""))


def breakeven(store, client, now: datetime | None = None, notify=None) -> list[str]:
    """Pernas abertas com preço ≥ entrada × 1,10 e stop ainda abaixo da entrada → stop para a entrada."""
    now = now or datetime.now(timezone.utc)
    ensure(store)
    if not nyse_open(now):
        return []
    legs = store.query("SELECT * FROM rsi_trades WHERE status = 'open' AND be_moved_at IS NULL "
                       "AND position_id IS NOT NULL AND entry_fill IS NOT NULL")
    if legs.is_empty():
        return []
    ids = sorted({int(i) for i in legs["instrument_id"].to_list() if i})
    q = client.rates(ids) if ids else {}
    out = []
    for r in legs.iter_rows(named=True):
        px = (q.get(r["instrument_id"]) or {}).get("bid") or (q.get(r["instrument_id"]) or {}).get("lastExecution")
        if not px or float(px) < r["entry_fill"] * (1 + BE_TRIGGER):
            continue
        be = round(float(r["entry_fill"]), 4)
        try:
            client.update_stop(r["position_id"], be, request_id=f"{r['trade_id']}-be", trailing=True)
        except Exception as exc:  # noqa: BLE001 — tenta outra vez na hora seguinte
            log.warning("rsi_long_be_failed", ticker=r["ticker"], error=str(exc)[:200])
            if notify:
                notify(f"⚠️ <b>{LABEL}</b> — não consegui mover o stop de {r['ticker']} para break-even: {str(exc)[:120]}")
            continue
        _upd(store, r["trade_id"], stop_price=be, be_moved_at=now, note="stop em break-even")
        out.append(r["ticker"])
        if notify:
            notify(f"🛡️ <b>{LABEL}</b> — {r['ticker']} perna {r.get('leg') or 1} subiu {float(px) / r['entry_fill'] - 1:+.1%} "
                   f"(${float(px):.2f}): stop movido para break-even ${be:.2f}.")
    return out


def next_session(d: date) -> date:
    n = d + timedelta(days=1)
    while n.weekday() >= 5 or n in NYSE_HOLIDAYS:
        n += timedelta(days=1)
    return n


CHECK_TIMES = [time(9, 35), time(12, 5), time(15, 30)]   # NY
